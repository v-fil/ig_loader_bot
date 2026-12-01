#!/usr/bin/env python
"""Inspect and refresh the Instagram session used by the IG strategies.

    .venv/bin/python tools/ig_session.py check     # is tmp/ig.session still alive?
    .venv/bin/python tools/ig_session.py import    # paste cookies from a logged-in browser
    .venv/bin/python tools/ig_session.py browser   # username/password (+2FA) in a real browser
    .venv/bin/python tools/ig_session.py login     # username/password (+2FA) via instaloader

`import` is the most reliable path: cookies lifted from a browser that is already
logged in just work. `browser` automates the same thing here via Playwright, which
Instagram treats far better than the plain-HTTP `login` - that one usually comes
back challenged, or with a session that is logged in for nothing.

The session file is a pickled cookie dict (that is all instaloader stores), so a
refresh is really just "put a fresh sessionid in there". A new session is always
validated against Instagram *before* it replaces the current file, and the old
file is kept as tmp/ig.session.bak.
"""
import argparse
import getpass
import os
import pickle
import shutil
import sys
from http.cookies import SimpleCookie

import instaloader
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from strategies.ig import IG_APP_ID, SESSION_FILE, whoami  # noqa: E402
from strategies.utils import USER_AGENT  # noqa: E402

HEADERS = {"User-Agent": USER_AGENT, "X-IG-App-ID": IG_APP_ID, "Accept": "*/*"}


def validate(cookies: dict, session: requests.Session | None = None) -> str | None:
    """Return the logged-in username for these cookies, or None if not logged in.

    Pass `session` to probe with the very session that produced the cookies
    (headers included) instead of a reconstructed one.
    """
    if session is None:
        session = requests.Session()
        session.cookies.update(cookies)
        session.headers.update(HEADERS)
    return whoami(session)


def load_cookies() -> dict | None:
    if not os.path.exists(SESSION_FILE):
        return None
    with open(SESSION_FILE, "rb") as f:
        return pickle.load(f)


def save_cookies(cookies: dict) -> None:
    """Write the session file (after a backup), matching instaloader's format."""
    os.makedirs(os.path.dirname(SESSION_FILE), exist_ok=True)
    if os.path.exists(SESSION_FILE):
        shutil.copy2(SESSION_FILE, SESSION_FILE + ".bak")
        print(f"backed up previous session to {SESSION_FILE}.bak")
    with open(SESSION_FILE, "wb") as f:
        pickle.dump(cookies, f)
    os.chmod(SESSION_FILE, 0o600)
    print(f"wrote {SESSION_FILE}")


def parse_cookie_blob(blob: str) -> dict:
    """Parse a pasted cookie header, a `k=v; k=v` string, or a bare sessionid."""
    blob = blob.strip().removeprefix("Cookie:").strip()
    if "=" not in blob:  # bare sessionid value
        return {"sessionid": blob}
    jar = SimpleCookie()
    jar.load(blob)
    return {k: v.value for k, v in jar.items()}


def cmd_check(_args) -> int:
    cookies = load_cookies()
    if cookies is None:
        print(f"no session file at {SESSION_FILE} - the bot runs anonymously and gets rate-limited")
        return 1
    print(f"{SESSION_FILE}: cookies {sorted(cookies)}")
    username = validate(cookies)
    if username:
        print(f"OK - authenticated as @{username}")
        return 0
    print("EXPIRED - refresh with `tools/ig_session.py import` or `login`")
    return 1


def cmd_import(args) -> int:
    if args.cookie:
        blob = args.cookie
    elif not sys.stdin.isatty():
        blob = sys.stdin.read()
    else:
        print(
            "In a browser logged into Instagram, open DevTools -> Application/Storage ->\n"
            "Cookies -> https://www.instagram.com, and copy at least `sessionid`,\n"
            "`ds_user_id` and `csrftoken`. Paste them as `sessionid=...; ds_user_id=...`\n"
            "(the Network tab's whole `cookie:` request header works too):"
        )
        blob = input("> ")

    cookies = parse_cookie_blob(blob)
    if not cookies.get("sessionid"):
        print("no sessionid found in the pasted value")
        return 1

    if not cookies.get("csrftoken"):
        # instaloader's load_session() indexes cookies['csrftoken'] unconditionally,
        # so the file must carry one; a fresh anonymous one is good enough for reads.
        print("no csrftoken pasted - fetching an anonymous one")
        resp = requests.get("https://www.instagram.com/", headers=HEADERS, timeout=30)
        cookies["csrftoken"] = resp.cookies.get("csrftoken", "missing")

    print(f"validating cookies {sorted(cookies)}...")
    username = validate(cookies)
    if not username:
        print("these cookies do not look logged in")
        if not args.force:
            print("nothing written - re-copy the cookies, or pass --force to save anyway")
            return 1
        print("--force given - saving unvalidated")
        username = "?"
    print(f"valid - authenticated as @{username}")
    save_cookies(cookies)
    return 0


BROWSER_COOKIES = ("sessionid", "ds_user_id", "csrftoken", "mid", "ig_did")


def cmd_browser(args) -> int:
    """Log in inside a real Chromium and lift the resulting cookies."""
    from playwright.sync_api import TimeoutError as PWTimeout
    from playwright.sync_api import sync_playwright

    username = args.username or os.environ.get("IG_USERNAME") or input("Instagram username: ")
    password = os.environ.get("IG_PASSWORD") or getpass.getpass("Password: ")
    shots = os.path.join(os.getcwd(), "tmp")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not args.headful)
        context = browser.new_context(user_agent=USER_AGENT, viewport={"width": 1280, "height": 900})
        page = context.new_page()
        try:
            page.goto("https://www.instagram.com/accounts/login/", wait_until="domcontentloaded")
            # Cookie banner, when the region gets one, blocks the form underneath.
            for label in ("Allow all cookies", "Decline optional cookies", "Only allow essential cookies"):
                try:
                    page.get_by_role("button", name=label).click(timeout=3000)
                    break
                except PWTimeout:
                    continue

            page.fill("input[name='username']", username)
            page.fill("input[name='password']", password)
            page.click("button[type='submit']")

            # Either 2FA, or we land logged in, or Instagram shows an error.
            try:
                page.wait_for_selector("input[name='verificationCode']", timeout=15000)
                code = input("2FA code: ")
                page.fill("input[name='verificationCode']", code)
                page.click("button[type='submit']")
            except PWTimeout:
                pass

            try:
                page.wait_for_function(
                    "() => document.cookie.includes('ds_user_id') && document.cookie.includes('sessionid')",
                    timeout=30000,
                )
            except PWTimeout:
                shot = os.path.join(shots, "ig_login_failed.png")
                page.screenshot(path=shot)
                body = page.inner_text("body")[:400]
                print(f"no session cookie after login - screenshot at {shot}")
                print(f"page said: {body}")
                return 1

            cookies = {
                c["name"]: c["value"]
                for c in context.cookies()
                if "instagram.com" in c["domain"] and c["name"] in BROWSER_COOKIES
            }
        finally:
            browser.close()

    if not cookies.get("sessionid"):
        print("browser finished without a sessionid cookie")
        return 1
    print(f"got cookies {sorted(cookies)} - validating...")
    who = validate(cookies)
    if not who:
        print("cookies do not validate")
        if not args.force:
            print("nothing written - pass --force to save anyway")
            return 1
        who = username
    print(f"valid - authenticated as @{who}")
    save_cookies(cookies)
    return 0


def cmd_login(args) -> int:
    username = args.username or input("Instagram username: ")
    password = getpass.getpass("Password: ")
    loader = instaloader.Instaloader(iphone_support=False)
    try:
        loader.login(username, password)
    except instaloader.TwoFactorAuthRequiredException:
        code = input("2FA code: ")
        loader.two_factor_login(code)
    except Exception as e:
        print(f"login failed ({type(e).__name__}: {e})")
        print("Instagram often challenges scripted logins - use `import` instead.")
        return 1

    session = loader.context._session
    cookies = requests.utils.dict_from_cookiejar(session.cookies)
    who = validate(cookies, session=session) or validate(cookies)
    if not who:
        print(f"instaloader reported a login (cookies {sorted(cookies)}) but they do not validate.")
        if not args.force:
            print("Instagram commonly hands scripted logins a limited/challenged session.")
            print("Use `import` with browser cookies, or pass --force to save these anyway.")
            return 1
        print("--force given - saving unvalidated")
        who = username
    print(f"valid - authenticated as @{who}")
    save_cookies(cookies)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="report whether the saved session is still valid").set_defaults(func=cmd_check)
    p_import = sub.add_parser("import", help="build a session from browser cookies")
    p_import.add_argument("--cookie", help="cookie string; omit to be prompted or to read stdin")
    p_import.add_argument("--force", action="store_true", help="save even if validation says not logged in")
    p_import.set_defaults(func=cmd_import)
    p_browser = sub.add_parser("browser", help="log in inside a real browser (Playwright)")
    p_browser.add_argument("-u", "--username")
    p_browser.add_argument("--headful", action="store_true", help="show the browser (needs a display)")
    p_browser.add_argument("--force", action="store_true", help="save even if validation says not logged in")
    p_browser.set_defaults(func=cmd_browser)
    p_login = sub.add_parser("login", help="log in with username/password (often challenged)")
    p_login.add_argument("-u", "--username")
    p_login.add_argument("--force", action="store_true", help="save even if validation says not logged in")
    p_login.set_defaults(func=cmd_login)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
