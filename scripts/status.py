#!/usr/bin/env python3
"""Report whether the background Gemini browser is reachable and signed in.

Prints one JSON object: ``{ok, reachable, signedIn, port, profileDir}``.
Used by the host plugin as a cheap preflight before spending a generation.
"""

import json
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cdp import CDP  # noqa: E402

PORT = int(os.environ.get("GEMINI_IMAGE_PORT", "9333"))
PROFILE_DIR = os.environ.get("GEMINI_IMAGE_PROFILE",
                             os.path.join(os.path.expanduser("~"), ".dsh", "gemini-image", "chrome-profile"))


def main():
    result = {"ok": True, "reachable": False, "signedIn": False, "port": PORT, "profileDir": PROFILE_DIR}
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=3) as r:
            info = json.loads(r.read())
        result["reachable"] = True
        result["browser"] = info.get("Browser")
    except Exception:
        print(json.dumps(result))
        return 0

    c = CDP(info["webSocketDebuggerUrl"], timeout=20)
    try:
        pages = [t for t in c.call("Target.getTargets")["targetInfos"] if t["type"] == "page"]
        page = next((t for t in pages if "gemini.google.com" in t.get("url", "")), None)
        if page is None:
            page = {"targetId": c.call("Target.createTarget",
                                       {"url": "https://gemini.google.com/app", "background": True})["targetId"]}
        sid = c.attach(page["targetId"])
        if page.get("url", "").startswith("about:"):
            c.call("Page.navigate", {"url": "https://gemini.google.com/app"}, session_id=sid)
        for _ in range(20):
            time.sleep(1.5)
            if c.evaluate(sid, "document.readyState") == "complete":
                break
        result["signedIn"] = bool(c.evaluate(
            sid, "!!document.querySelector('div[role=\"textbox\"]')"))
        result["url"] = c.evaluate(sid, "location.href")
    finally:
        c.close()
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
