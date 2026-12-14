#!/usr/bin/env python3
"""Gemini web image generation and editing over Chrome DevTools Protocol.

Drives a *separate, background* Chrome profile that is invisible to the user's
daily browser. Two modes:

  new       start a fresh conversation and generate an image
  follow    continue the last used conversation and edit its latest image
  upload    attach a local image to the current conversation before editing
  conv      print the remembered conversation id

Every run prints one JSON object on stdout so the host plugin can consume it
without scraping prose. Exit code 0 means success.
"""

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cdp import CDP  # noqa: E402

DEFAULT_PORT = 9333
GEMINI_APP = "https://gemini.google.com/app"
PROFILE_DIR = os.path.join(os.path.expanduser("~"), ".dsh", "gemini-image", "chrome-profile")
LAST_CONV_NAME = "last-conversation"
MIN_IMAGE_SIDE = 1000
# blob: images only ever come from the model; lh3/user content images are the
# user's own uploads and taint a canvas, so they must never be picked.
IMAGE_FILTER = "i=>i.naturalWidth>1000&&!/avatar|profile|logo/i.test(i.src||'')&&(i.src||'').startsWith('blob:')"


# ---------------------------------------------------------------- disk state

def _plugin_root():
    """Package root: scripts/ lives directly inside it."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _state_dir():
    """Remembered-conversation file directory, first writable candidate wins.

    A sandboxed host may allow the workspace or temp area but not the user's
    home, so never assume the DSH home is writable; fall back in order.
    """
    candidates = [
        os.environ.get("GEMINI_IMAGE_STATE_DIR"),
        os.environ.get("GEMINI_IMAGE_PROFILE"),
        os.path.join(os.environ.get("DSH_HOME") or os.path.join(os.path.expanduser("~"), ".dsh"),
                     "plugin-gemini-image"),
        os.path.join(os.path.expanduser("~"), ".dsh", "plugin-gemini-image"),
        tempfile.gettempdir(),
    ]
    for path in candidates:
        if not path:
            continue
        try:
            os.makedirs(path, exist_ok=True)
            probe = os.path.join(path, ".write-probe")
            with open(probe, "w") as f:
                f.write("ok")
            os.remove(probe)
            return path
        except OSError:
            continue
    return tempfile.gettempdir()


def _read_conv():
    try:
        with open(os.path.join(_state_dir(), LAST_CONV_NAME)) as f:
            return f.read().strip() or None
    except OSError:
        return None


def _write_conv(conv_id):
    """Best effort: a missing conversation id only costs continuity on the next edit."""
    try:
        with open(os.path.join(_state_dir(), LAST_CONV_NAME), "w") as f:
            f.write(conv_id)
        return True
    except OSError:
        return False


def _log_path():
    return os.path.join(_state_dir(), "chrome.log")


# ------------------------------------------------------------- chrome launch

def _chrome_binary(configured):
    candidates = [configured] if configured else []
    candidates += [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    ]
    if os.name == "nt":
        candidates += [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    raise SystemExit("no Chrome/Chromium binary found; set chromePath in the plugin config")


def _port_alive(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=3) as r:
            return json.loads(r.read())
    except Exception:
        return None


def _launch_chrome(port, chrome_path, profile_dir, url):
    """Start an off-screen, isolated Chrome; never touches the user's profile."""
    binary = _chrome_binary(chrome_path)
    os.makedirs(os.path.dirname(_log_path()), exist_ok=True)
    args = [
        binary,
        f"--user-data-dir={profile_dir}",
        f"--remote-debugging-port={port}",
        "--no-first-run",
        "--no-default-browser-check",
        "--window-size=1280,900",
        "--window-position=-2400,-2400",
        url,
    ]
    log = open(_log_path(), "wb")
    kwargs = {"stdout": log, "stderr": log, "stdin": subprocess.DEVNULL}
    if os.name != "nt":
        kwargs["start_new_session"] = True
    subprocess.Popen(args, **kwargs)
    for _ in range(40):
        time.sleep(0.5)
        if _port_alive(port):
            return
    raise SystemExit(f"chrome did not open the debug port {port}; see {_log_path()}")


# ------------------------------------------------------------- page driving

def _connect(port):
    info = _port_alive(port)
    if not info:
        return None, None, None
    c = CDP(info["webSocketDebuggerUrl"], timeout=180)
    targets = [t for t in c.call("Target.getTargets")["targetInfos"] if t["type"] == "page"]
    gemini = [t for t in targets if "gemini.google.com" in t.get("url", "")]
    if gemini:
        tid = gemini[0]["targetId"]
    elif targets:
        tid = targets[0]["targetId"]
    else:
        tid = c.call("Target.createTarget", {"url": GEMINI_APP, "background": True})["targetId"]
    return c, tid, c.attach(tid)


def _wait_ready(c, sid, want_composer=True):
    for _ in range(40):
        time.sleep(1.5)
        try:
            if c.evaluate(sid, "document.readyState") == "complete":
                if not want_composer:
                    return True
                if c.evaluate(sid, "!!document.querySelector('div[role=\"textbox\"]')"):
                    return True
        except Exception:
            pass
    return False


def _image_count(c, sid):
    return json.loads(c.evaluate(sid, f"""
    (()=>{{const im=[...document.querySelectorAll('img')].filter({IMAGE_FILTER});
    return JSON.stringify({{n:im.length}});}})()"""))["n"]


def _send(c, sid, text):
    filled = c.evaluate(sid, """
    (()=>{const ed=document.querySelector('div[role="textbox"][aria-label*="\u8f93\u5165\u63d0\u793a"]')
      ||document.querySelector('rich-textarea div[role="textbox"]')
      ||document.querySelector('div[role="textbox"]');
    if(!ed)return 'no-editor';ed.focus();
    const s=window.getSelection(),r=document.createRange();
    r.selectNodeContents(ed);s.removeAllRanges();s.addRange(r);
    document.execCommand('insertText',false,%s);
    ed.dispatchEvent(new InputEvent('input',{bubbles:true}));
    return 'typed';})()""" % json.dumps(text))
    if filled != "typed":
        return f"fill-failed:{filled}"
    time.sleep(1.5)
    return c.evaluate(sid, """
    (()=>{const b=[...document.querySelectorAll('button')]
      .find(x=>/\\u53d1\\u9001|send/i.test(x.getAttribute('aria-label')||''));
    if(!b)return 'no-send';if(b.disabled)return 'disabled';b.click();return 'sent';})()""")


def _poll_image(c, sid, before, timeout_s):
    """Wait until at least one *new* blaze image appears, then return its size.

    Counting alone is not enough: the page may still be rendering a
    placeholder when the count grows. The caller re-reads and re-verifies.
    """
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        time.sleep(4)
        r = c.evaluate(sid, f"""
        (()=>{{const im=[...document.querySelectorAll('img')].filter({IMAGE_FILTER});
        const big=im.filter(i=>i.naturalWidth>1000&&i.naturalHeight>600);
        const sizes=big.map(i=>[i.naturalWidth,i.naturalHeight]);
        return JSON.stringify({{n:im.length,big:sizes}});}})()""")
        d = json.loads(r)
        if d["n"] > before and d["big"]:
            return d
    return None


def _grab(c, sid, before, outpath, poll):
    """Export a newly added model image through a canvas into a PNG file.

    Picks by element index rather than by "largest": the old turn's image may
    be larger than the fresh one, and returning the first image after the
    count grew is how a stale frame gets delivered. Retries until the export
    succeeds and is not byte-identical to an existing sibling file.
    """
    deadline = time.time() + poll
    while time.time() < deadline:
        data = c.evaluate(sid, f"""
        (async()=>{{const im=[...document.querySelectorAll('img')].filter({IMAGE_FILTER});
        const fresh=im.slice({before}).filter(i=>i.naturalWidth>1000&&i.naturalHeight>600);
        const img=fresh[fresh.length-1];
        if(!img)return 'NO';
        await img.decode().catch(()=>{{}});
        if(!img.complete||!img.naturalWidth)return 'NOTREADY';
        const cv=document.createElement('canvas');
        cv.width=img.naturalWidth;cv.height=img.naturalHeight;
        cv.getContext('2d').drawImage(img,0,0);
        return cv.toDataURL('image/png');}})()""", await_promise=True)
        if (data or "").startswith("data:image"):
            payload = base64.b64decode(data.split(",", 1)[1])
            if payload and _is_new_payload(payload, outpath):
                os.makedirs(os.path.dirname(os.path.abspath(outpath)), exist_ok=True)
                with open(outpath, "wb") as f:
                    f.write(payload)
                return len(payload)
        time.sleep(4)
    return 0


def _is_new_payload(payload, outpath):
    """Reject an export identical to an image already sitting beside it."""
    probe = hashlib.sha256(payload).hexdigest()
    folder = os.path.dirname(os.path.abspath(outpath)) or "."
    try:
        for name in os.listdir(folder):
            if not name.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                continue
            full = os.path.join(folder, name)
            if os.path.abspath(full) == os.path.abspath(outpath):
                continue
            try:
                with open(full, "rb") as f:
                    if hashlib.sha256(f.read()).hexdigest() == probe:
                        return False
            except OSError:
                continue
    except OSError:
        return True
    return True


def _upload(c, sid, path):
    """Attach a local file without opening the system file dialog.

    Gemini creates the ``input[type=file]`` element on demand, so a
    MutationObserver captures it and ``DOM.setFileInputFiles`` fills it.
    """
    c.evaluate(sid, """
    (()=>{window.__capturedInputs=[];
      const mo=new MutationObserver(ms=>{for(const m of ms)for(const n of m.addedNodes){
        if(n.nodeType!==1)continue;
        const ins=n.matches&&n.matches('input[type=file]')?[n]:[...(n.querySelectorAll?n.querySelectorAll('input[type=file]'):[])];
        ins.forEach(i=>{window.__capturedInputs.push(i);window.__CHOSEN_INPUT__=i;});}});
      mo.observe(document.body,{childList:true,subtree:true});return 'ok';})()""")
    c.evaluate(sid, """
    (()=>{const b=[...document.querySelectorAll('button')]
      .find(x=>/\\u4e0a\\u4f20\\u548c\\u5de5\\u5177|upload/i.test(x.getAttribute('aria-label')||''));
    if(b)b.click();return 'ok';})()""")
    time.sleep(1.5)
    c.evaluate(sid, """
    (()=>{const it=[...document.querySelectorAll('button,[role="menuitem"],gem-menu-item')]
      .find(x=>/\\u4e0a\\u4f20\\u6587\\u4ef6|upload file/i.test(x.getAttribute('aria-label')||x.innerText||''));
    if(it)it.click();return 'ok';})()""")
    time.sleep(1.5)
    obj = c.call("Runtime.evaluate", {"expression": "window.__CHOSEN_INPUT__", "returnByValue": False},
                 session_id=sid)
    oid = obj["result"].get("objectId")
    if not oid:
        return False
    c.call("DOM.setFileInputFiles", {"files": [os.path.abspath(path)], "objectId": oid}, session_id=sid)
    time.sleep(5)
    return True


# ----------------------------------------------------------------- commands

def cmd_conv(_args):
    return {"ok": True, "conversationId": _read_conv()}


def cmd_new(args):
    c, tid, sid = _connect(args.port)
    launched = False
    if c is None:
        _launch_chrome(args.port, args.chrome_path, args.profile_dir, GEMINI_APP)
        c, tid, sid = _connect(args.port)
        launched = True
        if c is None:
            return {"ok": False, "error": "could not attach to the background browser"}
    c.call("Page.enable", {}, session_id=sid)
    try:
        c.call("Page.navigate", {"url": GEMINI_APP}, session_id=sid)
        if not _wait_ready(c, sid):
            return {"ok": False, "error": "Gemini page did not become ready; the profile is probably signed out",
                    "launched": launched}
        time.sleep(2)
        before = _image_count(c, sid)
        sent = _send(c, sid, args.prompt)
        if sent != "sent":
            return {"ok": False, "error": f"prompt not submitted: {sent}", "launched": launched}
        got = _poll_image(c, sid, before, args.timeout)
        if not got:
            return {"ok": False, "error": "no new image appeared", "launched": launched}
        size = _grab(c, sid, before, args.out, args.timeout)
        if size <= 0:
            return {"ok": False, "error": "image could not be exported", "launched": launched}
        final_url = c.evaluate(sid, "location.href") or ""
        conv = final_url.split("/app/")[1].split("?")[0] if "/app/" in final_url else None
        if conv:
            _write_conv(conv)
        return {"ok": True, "path": os.path.abspath(args.out), "bytes": size,
                "width": max(w for w, _ in got["big"]), "height": max(h for _, h in got["big"]),
                "conversationId": conv, "launched": launched}
    finally:
        c.close()


def cmd_follow(args):
    c, tid, sid = _connect(args.port)
    if c is None:
        return {"ok": False, "error": f"the background browser is not running on port {args.port}; "
                                      f"generate one image first"}
    conv = args.conv or _read_conv()
    if not conv:
        c.close()
        return {"ok": False, "error": "no remembered conversation; generate a new image first"}
    c.call("Page.enable", {}, session_id=sid)
    try:
        c.call("Page.navigate", {"url": f"{GEMINI_APP}/{conv}"}, session_id=sid)
        if not _wait_ready(c, sid):
            return {"ok": False, "error": "Gemini page did not become ready"}
        time.sleep(2)
        uploaded = False
        if args.upload:
            uploaded = _upload(c, sid, args.upload)
        before = _image_count(c, sid)
        sent = _send(c, sid, args.prompt)
        if sent != "sent":
            return {"ok": False, "error": f"prompt not submitted: {sent}", "conversationId": conv}
        got = _poll_image(c, sid, before, args.timeout)
        if not got:
            return {"ok": False, "error": "no new image appeared", "conversationId": conv}
        size = _grab(c, sid, before, args.out, args.timeout)
        if size <= 0:
            return {"ok": False, "error": "image could not be exported", "conversationId": conv}
        final_url = c.evaluate(sid, "location.href") or ""
        new_conv = final_url.split("/app/")[1].split("?")[0] if "/app/" in final_url else conv
        _write_conv(new_conv)
        return {"ok": True, "path": os.path.abspath(args.out), "bytes": size,
                "width": max(w for w, _ in got["big"]), "height": max(h for _, h in got["big"]),
                "conversationId": new_conv, "uploaded": uploaded}
    finally:
        c.close()


def main(argv=None):
    p = argparse.ArgumentParser(description="Gemini web image generation over CDP")
    p.add_argument("--port", type=int, default=int(os.environ.get("GEMINI_IMAGE_PORT", DEFAULT_PORT)))
    p.add_argument("--chrome-path", default=os.environ.get("GEMINI_IMAGE_CHROME", ""))
    p.add_argument("--profile-dir", default=os.environ.get("GEMINI_IMAGE_PROFILE", PROFILE_DIR))
    p.add_argument("--timeout", type=int, default=int(os.environ.get("GEMINI_IMAGE_TIMEOUT", "300")))
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("conv", help="print the remembered conversation id")

    p_new = sub.add_parser("new", help="new conversation, generate an image")
    p_new.add_argument("prompt")
    p_new.add_argument("out")
    p_new.set_defaults(func=cmd_new)

    p_edit = sub.add_parser("follow", help="continue the remembered conversation")
    p_edit.add_argument("prompt")
    p_edit.add_argument("out")
    p_edit.add_argument("--conv", default=None)
    p_edit.add_argument("--upload", default=None, help="attach this local image before sending")
    p_edit.set_defaults(func=cmd_follow)

    args = p.parse_args(argv)
    if args.command == "conv":
        print(json.dumps(cmd_conv(args)))
        return 0
    try:
        result = args.func(args)
    except SystemExit as exc:
        result = {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - one JSON line is the whole contract
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
