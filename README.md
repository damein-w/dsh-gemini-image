# dsh-gemini-image

**Generate and edit images inside DeepSeek Harness, using a free Gemini account
and your own browser — no API key required.**

A DSH bundle that turns the Gemini web app into two agent tools:
`generate_image` for new pictures and `edit_image` for changing one you
already have.

It drives a **separate, signed-in Chrome profile** over the Chrome DevTools
Protocol. The browser window is moved off-screen, never takes focus, and never
touches your everyday Chrome profile.

## What you get

| Tool | What it does |
|---|---|
| `generate_image` | New conversation → image from a prompt. Returns the image into the chat and saves a copy to `generated-images/` in the session working directory. |
| `edit_image` | Continues the previous Gemini conversation, so style, composition, and lighting stay consistent. Optionally attaches a local file first. |

Both tools return the raster as an attachment, so it appears in the
conversation exactly like an uploaded image.

## Requirements

- DSH `^0.3.0-rc.1` (the `engines.dsh` field in `package.json`)
- `python3` on `PATH` (standard library only, no pip packages)
- Google Chrome, Chromium, or Microsoft Edge
- A Google account that can generate images in Gemini

## Free accounts and the daily quota

You do **not** need an API key, a billing account, or a paid plan. A free
Google account works, and free accounts get a **daily quota of image
generations** on the Gemini web app.

Two things worth knowing before you start:

- **The number is not stable.** Google's own help pages and community
  measurements disagree, and the allowance is described as adjusting with
  demand — published figures have ranged from about 20 to 100 images a day
  per free account, and Google has moved toward metering image generation by
  compute rather than a flat count. Read any specific number as a snapshot,
  not a promise.
- **Editing spends the same quota as generating.** A change request in an
  existing conversation costs one image generation.
- **When you hit the limit**, the Gemini web app stops producing images.
  Both tools detect the app's refusal and fail with a quota message instead of
  waiting out the timeout. The allowance resets on Google's schedule; the
  Gemini app shows the reset time, and **Settings → Usage** shows where you
  stand.

Practical consequence: this tool is fine for everyday ad-hoc images, and a
paid plan or a different backend is a better fit for batch generation.

## Install

```bash
git clone https://github.com/damein-w/dsh-gemini-image.git
```

Then in DSH: **Plugins → Add plugin → local directory**, and pick the cloned
folder. Or install from the agent side with `plugin_manager`
`action: install_bundle` and the absolute directory as `target`.

Once installed, the plugin is listed in **Plugins** with its own title,
description, and icon. Turning the row off removes both tools immediately.

## First run: sign in once

The plugin owns a dedicated Chrome profile, separate from your daily browsing
profile, at:

```
~/.dsh/gemini-image/chrome-profile
```

Google requires a real sign-in there, and a fresh automated window is often
flagged with *"this browser or app may not be secure"*. The reliable sequence
is a manual first launch outside the plugin's control:

```bash
# 1. Launch the dedicated profile as an ordinary browser window
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --user-data-dir="$HOME/.dsh/gemini-image/chrome-profile" \
  https://gemini.google.com/app

# 2. Sign in to Google in that window, and open one image-generation chat
#    once so Google records the consent.

# 3. Close the window.

# 4. Check the plugin sees the session
python3 scripts/status.py
```

`{"reachable": false}` simply means nothing is running on the debug port yet;
the next generation starts it. `{"reachable": true, "signedIn": true}` means
you are ready.

> Passwords are never handled by this plugin. Sign-in happens in the Chrome
> window; the plugin only reads the resulting session from that profile.

## Configuration

The bundle row `tool-gemini-image` in `cordis.patch.yml` accepts:

| Field | Default | Meaning |
|---|---|---|
| `python` | `python3` | Interpreter command that runs the driver. |
| `chromePath` | auto-detect | Explicit Chrome/Chromium binary; the driver tries the usual macOS, Linux, and Windows locations. |
| `profileDir` | `~/.dsh/gemini-image/chrome-profile` | Dedicated Chrome profile for the Gemini session. |
| `port` | `9333` | DevTools port the background browser listens on. |
| `outputDir` | session working directory | Where generated PNGs are written. Default is `<cwd>/generated-images`. |
| `timeoutMs` | `420000` | Hard cap for one generation. |

Override them in your profile patch, for example:

```yaml
- id: tool-gemini-image
  name: '@local/dsh-gemini-image'
  config:
    python: /opt/homebrew/bin/python3
    port: 9334
```

## Using the driver directly

Everything the tools do is available from a shell, which makes it easy to
script or debug:

```bash
python3 scripts/status.py                                   # health + sign-in check
python3 scripts/gemini_image.py new "a red fox in snow" fox.png
python3 scripts/gemini_image.py follow "make it dusk" fox-dusk.png
python3 scripts/gemini_image.py follow "watercolor style" x.png --upload /path/photo.jpg
python3 scripts/gemini_image.py conv                        # remembered conversation id
```

Each command prints exactly one JSON object on stdout and exits non-zero on
failure.

## The bundled skill

`skill/gemini-image/SKILL.md` ships with the plugin: it is the operational
playbook an agent should follow (continue the same conversation when editing,
verify the image really changed, deliver it inline). Copy or symlink it into a
skill directory the agent reads, for example:

```bash
mkdir -p ~/.dsh/skills
cp -r skill/gemini-image ~/.dsh/skills/
```

## How it works

```
DSH tool call
  └─ index.js                              validates args, knows file locations
      └─ spawn python3 scripts/gemini_image.py
          ├─ scripts/cdp.py                stdlib websocket + CDP client
          ├─ drives gemini.google.com      type → send → wait for a new blob: image
          └─ canvas → PNG                  written to generated-images/
      └─ ctx.attachments.saveImages()      image appears in the conversation
```

State lives in `~/.dsh/plugin-gemini-image/` (remembered conversation id and
the Chrome log). Set `GEMINI_IMAGE_STATE_DIR` to relocate it.

## Known limitations

- **Web UI churn.** The driver relies on the Gemini web DOM (button labels,
  composer, image elements). A redesign can break it until the selectors are
  updated.
- **One profile, one session.** Concurrent generations against the same
  profile fight over a single page; run them one at a time.
- **Account quota.** Every generation spends the signed-in account's quota, and
  Google's terms apply to automated use of the web app.
- **Blob-only capture.** Only images rendered as `blob:` URLs are exported;
  canvas-tainted uploads are deliberately ignored.
- **No headless mode.** Gemini's anti-automation checks reject headless Chrome,
  which is why the window exists but is parked off-screen.

## Privacy

The plugin sends your prompt text to `gemini.google.com` through the
signed-in profile and nothing else. It does not read your daily browser
profile, cookies, or files outside the dedicated profile, the output
directory, and the state directory.

## Disclaimer and acceptable use

This is an **unofficial** wrapper. It is not affiliated with, endorsed by, or
supported by Google, and it does not use any private API — it drives the
ordinary Gemini web page in a browser you control.

Please read before using it on an account you care about:

- **Terms of service — read this one.** Google's Terms of Service forbid
  "using automated means to access content from any of our services in
  violation of the machine-readable instructions on our web pages (for example,
  `robots.txt` files that disallow crawling, training, or other activities)".
  `https://gemini.google.com/robots.txt` contains `Disallow: /app/`, and that is
  exactly the path this plugin drives. In plain reading, using this plugin
  conflicts with those terms. Enforcement against individual, low-volume,
  signed-in use is unlikely, but the documents are not ambiguous and the risk
  is yours to accept.
- **Account risk.** This is the risk that actually materialises. Automated
  browsers trip anti-abuse checks: CAPTCHAs, silent rate limits, and in the
  worst case account suspension. Use an account you are comfortable risking; a
  throwaway Google account is the sane choice.
- **A cleaner alternative.** If the compliance question matters to you, the
  official Gemini API has a free tier and does not involve any of this — no
  browser, no DOM, no `robots.txt`. This project exists because the web app
  offers more generous image quota than the free API tier, not because the API
  is impossible to use.
- **Fragility.** The driver depends on the site's DOM and button labels. A
  redesign will break it without warning; nothing here is guaranteed to keep
  working.
- **No warranty.** Provided under MIT, as-is, with no support commitment.

Do not use this to generate content that violates Google's policies, to
scrape or bulk-generate, or to circumvent rate limits or quotas.

## License

MIT. See [LICENSE](LICENSE).
