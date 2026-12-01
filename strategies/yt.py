import asyncio
import base64
import logging
from os import path, getcwd
import re
import time
from urllib.error import HTTPError

from aiohttp import ClientSession, ClientTimeout
from pytubefix import YouTube
from yarl import URL

from strategies.base import AbstractStrategy
from strategies.utils import Answer, Link, USER_AGENT

logger = logging.getLogger()

YTSD_SITE = "https://yt-shorts-dl.com"
YTSD_API = "https://www1.aood.download/api/v1"
# Same pattern the site's own JS uses to pull the 11-char video id.
YT_VIDEO_ID = re.compile(r"(?:youtu\.be/|youtube\.com/(?:embed/|live/|shorts/)|[?&]v=)([a-zA-Z0-9_-]{11})")
# The page embeds its key as decodeKey('<base64, reversed>'); scraped per run
# because it may rotate.
YTSD_KEY = re.compile(r"decodeKey\('([^']+)'\)")
YTSD_POLL_INTERVAL = 3
YTSD_POLL_DEADLINE = 90  # registry gives the whole run 120 s


def _failed(body: dict | None, field: str = "error") -> bool:
    # Mirrors the site's JS `r.error > 0`: the field comes back as both 0 and
    # "0", so plain truthiness would treat a string "0" as an error.
    if not body:
        return True
    try:
        return int(body.get(field) or 0) > 0
    except (TypeError, ValueError):
        return True


class YtShortsDlStrategy(AbstractStrategy):
    """yt-shorts-dl.com, a thin front end for the aood.download converter.

    Flow (all JSON GETs): auth?api_key -> bearer key; init -> convertURL;
    convertURL&v=&f=mp4 -> {redirect, redirectURL} or {progressURL, downloadURL};
    poll progressURL until progress == 3. Errors arrive as `error > 0` in a 200
    body, not as HTTP statuses. The download URL is signed (%2F/%2B in `sig`),
    so it must be requested with encoded=True - upload_video already does.
    """

    @staticmethod
    async def _json(session: ClientSession, url: str, **kwargs) -> dict | None:
        async with session.get(URL(url, encoded=True), **kwargs) as resp:
            if resp.status != 200:
                logger.error(f"yt-shorts-dl: HTTP {resp.status} for {url.split('?')[0]}")
                return None
            return await resp.json(content_type=None)

    async def run(self, url: str) -> Answer | None:
        match = YT_VIDEO_ID.search(url)
        if not match:
            return None
        video_id = match.group(1)
        ts = lambda: int(time.time() * 1000)

        headers = {"User-Agent": USER_AGENT, "Origin": YTSD_SITE, "Referer": f"{YTSD_SITE}/"}
        async with ClientSession(headers=headers, timeout=ClientTimeout(total=30)) as session:
            async with session.get(f"{YTSD_SITE}/") as resp:
                page = await resp.text()
            key_match = YTSD_KEY.search(page)
            if not key_match:
                logger.error("yt-shorts-dl: api key not found on page")
                return None
            api_key = base64.b64decode(key_match.group(1)[::-1]).decode()

            auth = await self._json(session, f"{YTSD_API}/auth?api_key={api_key}&_={ts()}")
            if _failed(auth, "err") or not auth.get("key"):
                logger.error(f"yt-shorts-dl: auth failed: {auth}")
                return None

            init = await self._json(
                session, f"{YTSD_API}/init?_={ts()}",
                headers={"Authorization": f"Bearer {auth['key']}"},
            )
            if _failed(init) or not init.get("convertURL"):
                logger.error(f"yt-shorts-dl: init failed: {init}")
                return None

            convert_url = init["convertURL"]
            for _ in range(3):  # bounded redirect hops
                convert_url = convert_url.split("&v=")[0]
                result = await self._json(session, f"{convert_url}&v={video_id}&f=mp4&_={ts()}")
                if _failed(result):
                    logger.error(f"yt-shorts-dl: convert failed: {result}")
                    return None
                if str(result.get("redirect")) == "1":
                    convert_url = result["redirectURL"]
                    continue
                break
            else:
                logger.error("yt-shorts-dl: too many convert redirects")
                return None

            download_url = result.get("downloadURL")
            progress_url = result.get("progressURL")
            if not download_url:
                logger.error(f"yt-shorts-dl: no downloadURL in {result}")
                return None

            deadline = time.monotonic() + YTSD_POLL_DEADLINE
            while progress_url:
                progress = await self._json(session, f"{progress_url}&_={ts()}")
                if _failed(progress):
                    logger.error(f"yt-shorts-dl: progress failed: {progress}")
                    return None
                if int(progress.get("progress") or 0) >= 3:
                    break
                if time.monotonic() > deadline:
                    logger.error("yt-shorts-dl: conversion did not finish in time")
                    return None
                await asyncio.sleep(YTSD_POLL_INTERVAL)

        return Answer([Link(download_url, filename=f"{video_id}.mp4")])


class PytubeYtStrategy(AbstractStrategy):
    async def run(self, url: str) -> Answer | None:
        try:
            short_url = re.findall(r"(https://[w.]*youtube\.com/shorts/\S*)", url)
            if not short_url:
                return
            yt = YouTube(
                short_url[0],
                use_oauth=True,
                allow_oauth_cache=True,
                token_file=path.join(getcwd(), 'tmp', 'tokens.json'),
            )
            _url = (
                yt.streams.filter(progressive=True, file_extension="mp4")
                .order_by("resolution")
                .desc()
                .first()
                .url
            )
            if _url:
                return Answer([Link(_url)])
        except (HTTPError, TypeError) as e:
            logging.error(e)
            return None


def extract_id(text: str) -> str:
    match = re.search(r"youtube\.com/shorts/([\w-]+)", text)
    if not match:
        raise ValueError(f"Could not extract YouTube ID from: {text}")
    return f"YTShorts:{match.group(1)}"
