# CLAUDE.md

Telegram bot (aiogram, Python 3.11+) that downloads media from Instagram /
TikTok / X / Threads / Facebook links posted in chats. See README.md for the overview.

## Commands

```bash
.venv/bin/python -m pytest                 # offline tests (default; no network)
.venv/bin/python -m pytest -m live         # live smoke tests vs real services
.venv/bin/python tests/fixtures/capture.py [name [url]]   # refresh HTTP fixtures
BOT_TOKEN=... DEBUG=1 python main.py       # run locally (DEBUG skips newrelic/sentry)
```

## Deployment

Runs on this host as the systemd service `ig_loader.service`. The user
restarts it after deploys — do not restart it yourself unless asked.

## Architecture

- `main.py` — Dispatcher; every URL-bearing message fans out to
  `registry.run(provider, message, url)` under a 120 s timeout. `/single <url>
  <n>` does the same with `item_number=n`; its handler must stay registered
  above the URL one, which would match the message too.
- `strategies/__init__.py` — the registry: per-provider strategy list,
  `extract_id`, optional `preprocess_url` (awaited before strategies run).
- `strategies/base.py` — `Registry.run` tries strategies in order until one
  returns an `Answer`; `ResultType` decides delivery (`video_url` →
  `upload_video`, `image_url` → `answer_with_photo`, `items_list` →
  `answer_with_album`, `url`/`text` → direct). A falsy strategy result moves
  to the next strategy.
- `strategies/utils.py` — upload pipeline: HEAD size check → Telegram URL
  upload → download fallback → ffmpeg transcode when over the 50 MB bot limit.
- `strategies/yt.py`: `YtShortsDlStrategy` (yt-shorts-dl.com → aood.download
  JSON API: auth → init → convert → poll progress). It scrapes the base64-
  reversed `api_key` off the homepage each run since it may rotate; errors come
  back as `error > 0` in 200 bodies (sometimes as the string "0" — compare
  numerically, see `_failed`); the download URL answers `HEAD` with 405.
  `PytubeYtStrategy` is kept but not registered.

## Critical gotchas

- **Facebook (`strategies/fb.py`) uses yt-dlp, anonymously.** Keep the format
  at `hd/sd`: those are the progressive files with audio; the higher-resolution
  DASH formats are separate streams and would arrive silent. When Facebook
  breaks, update first: `uv pip install --python .venv/bin/python -U yt-dlp`
  (the venv has no pip). fdown.net was rejected because its form is
  captcha-gated (2026-12-15).
- **Signed CDN URLs must hit the wire byte-for-byte.** Always fetch with
  `yarl.URL(url, encoded=True)`; yarl's default requoting decodes `%2F`/`%21`/
  `%2C` in query values and breaks IG's URL signatures. `aioresponses`
  normalizes URLs and CANNOT catch regressions here — the regression tests in
  `tests/test_upload_video.py` use a real localhost server instead.
- **TikTok short links:** the shortener 302s server-side clients (any
  User-Agent) to a degraded `tiktok.com/@/video/<id>` URL that the downloaders
  reject. `tiktok.preprocess_url` must keep the short form in that case
  (ssstik accepts the short form fine).
- **ssstik's `tikcdn.io` links filter on User-Agent**: with aiohttp's default
  UA they return an empty `204`, with a browser UA the real bytes. Telegram's
  own fetcher hits this too and reports "file must be non-empty", so
  `upload_video` catches `TelegramBadRequest` and falls back to downloading;
  every download session in `utils.py` must send `USER_AGENT`. `HEAD` also
  answers 204 with no `Content-Length`, so `_remote_size` returns `None` for
  these and the URL-upload attempt always happens (and always fails) first.
- **ssstik signals rate-limiting with an empty 200 body**, not a status code,
  and it throttles aggressively per IP — back-to-back requests routinely come
  back blank. `SsstikSessionStrategy` retries 3× with a 2 s gap for this;
  don't "simplify" that away. Each attempt needs a fresh session, since the
  result is tied to the session that fetched the `s_tt` token.
- **sssx.io returns someone else's media for a tweet it cannot find**, and calls
  it a success. `SssxStrategy` only accepts links containing the requested tweet
  id; don't relax that. Its result page is the body of a `301` (don't follow
  it), and `HX-Trigger: ssslimitexceed` on an empty 200 means rate-limited.
- **snaptik.pro has been dead since ~2026-08-03**: `/action` answers every URL
  with "There was a problem with the URL you submitted", including the
  known-good fixture URL. Not a URL-format or header issue (token, cookies and
  client JS all still line up). It stays in the registry as a fallback behind
  ssstik; its live test is `xfail`.
- **`IgMediaInfoStrategy` stays last, and only it may use `tmp/ig.session`**:
  the account has had a ban warning. Everything before it is anonymous.
  `indown.io` matters most there: it also returns region- and age-restricted
  posts that fastdown.to and logged-out Instagram refuse, but allows only 20
  downloads per hour per IP (a 200 page saying "Too many requests"; live tests
  count too). `downloadgram.org` answers bursts with 429. `IgYtDlpStrategy` needs `process=False`, because
  yt-dlp otherwise sorts dimensionless images by URL and "largest" is random.
- **IG `/reels/` vs `/reel/`:** both forms must route and extract
  (`FilterUrlRegex.instagram`, `ig.extract_id`).
- **The fastdl fixture self-expires:** its JS payload only emits output while
  `+new Date()` is below an embedded timestamp; `tests/test_fastdl.py` shims
  `Date` to the capture date. Details in `tests/fixtures/README.md`.
- **On a Threads page, `thread_items` are related posts by strangers** (since
  ~2026-12). The requested post is the `media` object with the URL's code; its
  author's thread is in `self_thread` / `containing_thread` of the `media`
  objects with the same id. `_unroll` must return nothing rather than guess.
  Without the full `BROWSER_HEADERS` the page is a JS-only shell.
- `tmp/ig.session` is the instaloader session (gitignored, never commit).
  Without it IG runs anonymously and gets rate-limited (429/500). Refresh it
  with `tools/ig_session.py import` (browser cookies); README has the steps.
- **Every obvious "am I logged in?" probe is broken except the homepage.**
  `ig.whoami` reads the viewer's `"username"` off `https://www.instagram.com/`
  because: instaloader's `test_login()` rides a pinned GraphQL doc_id Instagram
  retired (401s on good sessions), `api/v1/accounts/current_user/` is a
  mobile-app endpoint that answers a web session `{"message": "useragent
  mismatch"}`, and `api/v1/web/accounts/edit/web_form_data/` is gone (404 with a
  `not-logged-in` shell, even when authenticated). All probes need
  `allow_redirects=False` — an expired sessionid puts `/` into an endless
  redirect loop with `/accounts/login/` instead of answering.
- **IG `api/v1` calls need `Sec-Fetch-Site: same-origin`** (since ~2026-12):
  without it Instagram answers 200 with the HTML app shell instead of JSON,
  even on a valid session. `_fetch_media_info` sends the full `Sec-Fetch-*`
  triple and rejects non-JSON responses.
- **Scripted username/password login doesn't work** for this account: plain
  instaloader `login` returns without raising but yields cookies that are not
  logged in, and the Playwright `browser` flow times out waiting for
  `input[name='username']` (Instagram serves headless Chromium a different
  page). Both are kept in `tools/ig_session.py`; `import` is the working path.

## Test conventions

- Live tests carry the `live` marker and are excluded by default
  (`addopts = -m "not live"` in pyproject.toml). Run them manually before a
  commit; never enable them in CI (flaky externals). They must not use
  `tmp/ig.session`; the instaloader ones are skipped for that reason.
- **Never invent social-media URLs** for tests or fixtures — always ask the
  user for real ones. The URLs in `tests/test_live_smoke.py` and
  `tests/fixtures/capture.py` are user-approved. The world_record_egg post
  (`/p/BsOGulcndj-`) was deliberately retired — do not reintroduce it.
- Fixtures are sanitized at capture (Meta session tokens redacted); keep
  `capture.py` doing that for new fixtures.
