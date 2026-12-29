# ig_loader_bot

Telegram bot that turns social-media links into the media itself: post a
message containing an Instagram / TikTok / X (Twitter) / Threads / Facebook link
and the bot replies with the video, photo, album or text.

## How it works

Any message matching a URL ([`main.py`](main.py), `UrlFilter`) is routed by
`get_provider_by_url` to a provider, and the `Registry`
([`strategies/base.py`](strategies/base.py)) runs that provider's strategies
in order until one produces a result:

| Provider | Strategies (in order) |
| --- | --- |
| Instagram (`/p/`, `/reel(s)/`, `/share/`) | fastdown.to (dukpy), downloadgram.org, indown.io, yt-dlp (anonymous), fastdown.to (Playwright), IG api/v1 media-info (authenticated; instaloader disabled) |
| TikTok (full and `vt.`/`vm.` short links) | ssstik.io, snaptik.pro (currently broken, kept as fallback) |
| X / Twitter | fxtwitter API, sssx.io, x-downloader.com (videos only) |
| Threads | embedded-JSON parser (unrolls the OP chain with text + images) |
| YouTube Shorts | yt-shorts-dl.com (aood.download backend) |
| Facebook (public videos, reels, `/share/`, `fb.watch`) | yt-dlp |

Delivery (`strategies/utils.py`): videos are uploaded by URL when they fit
Telegram's 50 MB bot limit, otherwise downloaded and, if needed, transcoded
with ffmpeg; albums are sent as media groups in chunks of 10; long texts are
split under Telegram's message limits.

### Commands

- `/single <link> <number>` — send only one item of a carousel, counting from 1:
  `/single https://www.instagram.com/p/<id>/ 3`. Works for every provider.
- `/ping` — replies `pong`.

## Requirements

- Python 3.11+
- `ffmpeg`/`ffprobe` — transcoding oversized videos
- Playwright Chromium for the Instagram fallback strategy:
  `playwright install chromium`

## Setup

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
```

- `BOT_TOKEN` (required) — Telegram bot token.
- `tmp/ig.session` — instaloader session file; without it Instagram requests
  are anonymous and get rate-limited hard. Manage it with
  `tools/ig_session.py` (see "Refreshing the Instagram session" below).
- `DEBUG=1` — skips New Relic/Sentry init and runs Playwright headed.
- `SENTRY_DSN`, `newrelic.ini` — optional, production telemetry
  (samples: `newrelic.ini.sample`, `ig_loader.sh.sample`).

Run with `python main.py` (see `ig_loader.sh.sample` for a launcher; in
production the bot runs as a systemd service).

### Refreshing the Instagram session

The `sessionid` expires every few months; when it does, IG downloads start
failing and the startup log says so. `tools/ig_session.py` handles it:

```bash
.venv/bin/python tools/ig_session.py check     # is the saved session still alive?
.venv/bin/python tools/ig_session.py import    # paste cookies from a logged-in browser
.venv/bin/python tools/ig_session.py browser   # log in via Playwright (see caveat)
.venv/bin/python tools/ig_session.py login     # instaloader username/password
```

`import` is the path that works. In a browser logged into the bot's account,
open DevTools → Application → Cookies → `https://www.instagram.com` and copy
`sessionid`, `ds_user_id` and `csrftoken`:

```bash
.venv/bin/python tools/ig_session.py import --cookie 'sessionid=...; ds_user_id=...; csrftoken=...'
```

The whole `cookie:` request header from the Network tab works too. Cookies are
validated against Instagram before anything is written, and the previous file is
kept as `tmp/ig.session.bak`. Don't log that browser session out afterwards —
Instagram invalidates the `sessionid` on logout, taking the bot's session with
it. Restart `ig_loader.service` after refreshing.

## Tests

```bash
.venv/bin/python -m pytest            # offline suite, no network
.venv/bin/python -m pytest -m live    # live smoke tests, run before a commit
```

Live tests hit the real external services and are excluded by default;
the instaloader ones are always skipped, to spare the bot's Instagram account.
HTTP fixtures are captured from the real services — see
[`tests/fixtures/README.md`](tests/fixtures/README.md) for re-capture
instructions when a scraped site changes.
