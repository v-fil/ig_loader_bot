import asyncio
import html
import json
import logging
import re
from os import getenv

from aiohttp import ClientSession

from strategies.base import AbstractStrategy
from strategies.utils import Answer, Link, USER_AGENT

DEBUG = getenv("DEBUG", "").lower() in ("1", "true", "yes")

logger = logging.getLogger()

SSSTIK_BASE = "https://ssstik.io"
# ssstik rate-limits by IP and signals it with an empty 200 body rather than a
# status code, so a couple of spaced retries are the difference between working
# and not. Attempts are cheap (~0.3 s each).
SSSTIK_ATTEMPTS = 3
SSSTIK_RETRY_DELAY = 2


def _ssstik_download_link(body: str) -> str | None:
    """Pull the no-watermark video href out of an ssstik result fragment.

    The fragment carries several `download_link` anchors: the HD one ships with
    an empty href (it needs further interaction), and there is an MP3 one we
    never want - so match on the classes rather than on document order.
    """
    for match in re.finditer(r"<a\s([^>]*)>", body):
        attrs = match.group(1)
        class_attr = re.search(r'class="([^"]*)"', attrs)
        href = re.search(r'href="([^"]*)"', attrs)
        if not class_attr or not href:
            continue
        classes = set(class_attr.group(1).split())
        if "download_link" not in classes or "music" in classes:
            continue
        url = html.unescape(href.group(1))
        if url.startswith("http"):
            return url
    return None


class SsstikSessionStrategy(AbstractStrategy):
    async def _attempt(self, text: str) -> Answer | None:
        # A fresh session per attempt: ssstik ties the result to the session
        # that fetched the token.
        async with ClientSession() as session:
            session.headers.update({"User-Agent": USER_AGENT})
            async with session.get(f"{SSSTIK_BASE}/en") as resp:
                page = await resp.text()

            token_match = re.search(r"s_tt\s*=\s*'([^']+)'", page)
            if not token_match:
                logger.error("ssstik: tt token not found on page")
                return None

            async with session.post(
                f"{SSSTIK_BASE}/abc?url=dl",
                data={"id": text, "locale": "en", "tt": token_match.group(1)},
                headers={
                    "Referer": f"{SSSTIK_BASE}/en",
                    "Origin": SSSTIK_BASE,
                    "HX-Request": "true",
                    "HX-Current-URL": f"{SSSTIK_BASE}/en",
                },
            ) as resp:
                body = await resp.text()

        if not body.strip():
            logger.info("ssstik: empty response body (rate-limited)")
            return None

        url = _ssstik_download_link(body)
        if not url:
            logger.error("ssstik: download link not found in response")
            return None
        return Answer([Link(url)])

    async def run(self, text: str) -> Answer | None:
        for attempt in range(1, SSSTIK_ATTEMPTS + 1):
            answer = await self._attempt(text)
            if answer:
                return answer
            if attempt < SSSTIK_ATTEMPTS:
                logger.info(f"ssstik: attempt {attempt} failed, retrying")
                await asyncio.sleep(SSSTIK_RETRY_DELAY)
        return None


class SnaptikSessionStrategy(AbstractStrategy):
    async def run(self, text: str) -> Answer | None:
        async with ClientSession() as session:
            session.headers.update({"User-Agent": USER_AGENT})
            async with session.get("https://snaptik.pro/") as resp:
                page = await resp.text()
            token_match = re.search(
                '<input type="hidden" name="token" value="(.*?)">', page
            )
            if not token_match:
                logger.error("snaptik: token not found on page")
                return None
            data = {"url": text, "token": token_match.group(1), "submit": "1"}
            async with session.post("https://snaptik.pro/action", data=data) as resp:
                try:
                    result = json.loads(await resp.text())
                except ValueError:
                    logger.error("snaptik: non-JSON response")
                    return None

            if result.get("error"):
                logger.error(f"snaptik: {result['error']}")
                return None

            link_match = re.search(
                '<div class="btn-container mb-1"><a href="(.*?)" target="_blank" rel="noreferrer">',
                result.get("html") or "",
            )
            if not link_match:
                logger.error("snaptik: download link not found in response")
                return None
            return Answer([Link(link_match.group(1))])


def extract_id(text: str) -> str:
    match = re.search(r"https://\S+?\.tiktok\.com/.*/video/(\d+)", text)
    if not match:
        match = re.search(r"https://\S+?\.tiktok\.com/(\S+?)/", text)
    if not match:
        raise ValueError(f"Could not extract TikTok ID from: {text}")
    return f"TIKTOK:{match.group(1)}"


async def preprocess_url(url: str) -> str:
    if re.match(r"https://v[a-z]\.tiktok\.com/", url):
        async with ClientSession() as session:
            async with session.get(url, allow_redirects=False) as result:
                location = result.headers.get('Location')
        if not location:
            logger.warning(f"No redirect Location header for TikTok URL: {url}")
        elif "tiktok.com/@/" in location:
            # The shortener redirects server-side clients to a degraded
            # fallback with an empty username (tiktok.com/@/video/<id>) which
            # snaptik rejects with a 404 page, while the short URL itself is
            # accepted there - so keep the short form.
            logger.info(f"Degraded redirect for TikTok URL {url}, keeping the short form")
        else:
            return location
    return url
