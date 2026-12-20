import asyncio
import html
import logging
import re
import time
from urllib.parse import quote

from aiohttp import ClientSession, ClientTimeout

from strategies.base import AbstractStrategy
from strategies.types import FileType, ResultType
from strategies.utils import USER_AGENT, Answer, Link

logger = logging.getLogger()

TWEET_URL_RE = re.compile(r"https?://(?:x|twitter)\.com/([^/\s]+)/status/(\d+)")

XDL_SITE = "https://x-downloader.com"
XDL_API = "https://api.x-downloader.com"
XDL_POLL_INTERVAL = 2  # same as the site's own JS
XDL_POLL_DEADLINE = 60  # registry gives the whole run, upload included, 120 s

SSSX_SITE = "https://sssx.io"
# One success per ~10 s per IP; the retries have to outlast that window.
SSSX_ATTEMPTS = 5
SSSX_RETRY_DELAY = 3


class FxTwitterStrategy(AbstractStrategy):
    api_base = "https://api.fxtwitter.com"

    async def run(self, url: str) -> Answer | None:
        match = TWEET_URL_RE.search(url)
        if not match:
            return None
        screen_name, status_id = match.group(1), match.group(2)

        async with ClientSession() as session:
            async with session.get(f"{self.api_base}/{screen_name}/status/{status_id}") as resp:
                if resp.status != 200:
                    logger.error(f"fxtwitter returned status {resp.status} for {status_id}")
                    return None
                try:
                    data = await resp.json(content_type=None)
                except Exception as e:
                    logger.error(f"fxtwitter returned non-JSON: {e}")
                    return None

        media = (data.get("tweet") or {}).get("media") or {}
        items = media.get("all") or []
        if not items:
            return None

        links: list[Link] = []
        for idx, item in enumerate(items):
            media_url = item.get("url")
            if not media_url:
                continue
            kind = item.get("type")
            if kind in ("video", "gif"):
                links.append(Link(media_url, FileType.video, f"x_{status_id}_{idx}.mp4"))
            elif kind == "photo":
                links.append(Link(media_url, FileType.img, f"x_{status_id}_{idx}.jpg"))

        if not links:
            return None
        if len(links) == 1 and links[0].filetype == FileType.video:
            return Answer([Link(links[0].url)])
        return Answer(links, result_type=ResultType.items_list)


class XDownloaderStrategy(AbstractStrategy):
    """x-downloader.com, a yt-dlp front end. Videos only.

    POST /request {url, type} creates a job; GET /download/<_id> is polled until
    `status` is "finished" or "error" (both arrive as HTTP 200). A photo or text
    tweet ends in "error" with "No video could be found in this tweet".
    """

    @staticmethod
    async def _json(session: ClientSession, method: str, path: str, **kwargs) -> dict | None:
        async with session.request(method, f"{XDL_API}/{path}", **kwargs) as resp:
            if resp.status != 200:
                logger.error(f"x-downloader: HTTP {resp.status} for /{path}")
                return None
            return await resp.json(content_type=None)

    async def run(self, url: str) -> Answer | None:
        match = TWEET_URL_RE.search(url)
        if not match:
            return None

        headers = {"User-Agent": USER_AGENT, "Origin": XDL_SITE, "Referer": f"{XDL_SITE}/"}
        async with ClientSession(headers=headers, timeout=ClientTimeout(total=30)) as session:
            job = await self._json(
                session, "POST", "request", json={"url": match.group(0), "type": ".mp4"}
            )
            deadline = time.monotonic() + XDL_POLL_DEADLINE
            while job and job.get("status") not in ("finished", "error"):
                if not job.get("_id"):
                    logger.error(f"x-downloader: no job id in {job}")
                    return None
                if time.monotonic() > deadline:
                    logger.error("x-downloader: job did not finish in time")
                    return None
                await asyncio.sleep(XDL_POLL_INTERVAL)
                job = await self._json(session, "GET", f"download/{job['_id']}")

        if not job:
            return None
        if job["status"] == "error":
            logger.error(f"x-downloader: {str(job.get('error')).strip()}")
            return None

        # `formats`, when present, is listed best quality first.
        best = (job.get("formats") or [job])[0]
        host, filename = best.get("host"), best.get("filename")
        if not host or not filename:
            logger.error(f"x-downloader: no file in {job}")
            return None
        # Links are fetched with encoded=True, so escape the name here.
        return Answer([Link(f"https://{host}/{quote(filename, safe='/%')}")])


class SssxStrategy(AbstractStrategy):
    """sssx.io, a sibling of ssstik. Videos, photos and albums.

    The result page is the body of a 301, so redirects must not be followed.
    The outcome is in the HX-Trigger header: "ssssuccess", or "ssslimitexceed"
    with an empty 200 body when rate-limited. The form's tt/ts tokens are not
    checked by the server.
    """

    @staticmethod
    def _parse(body: str, status_id: str) -> Answer | None:
        # Every media item is a "Download video" / "Download image #2" heading
        # followed by its links, best quality first.
        parts = re.split(r"<h2[^>]*>\s*Download\s+(\w+)[^<]*</h2>", body)
        links: list[Link] = []
        for idx, (kind, section) in enumerate(zip(parts[1::2], parts[2::2])):
            # For a tweet it cannot find sssx reports success with the media of
            # some unrelated tweet, so only accept links with the requested id.
            link = re.search(rf'href="(https://ssscdn\.io/sssx/{status_id}/[^"]+)"', section)
            if kind not in ("video", "image") or not link:
                # Sending the rest would pass for a complete answer.
                logger.error(f"sssx: no usable link for {kind} #{idx + 1} of {status_id}")
                return None
            file_type, ext = (FileType.video, "mp4") if kind == "video" else (FileType.img, "jpg")
            links.append(Link(html.unescape(link.group(1)), file_type, f"x_{status_id}_{idx}.{ext}"))

        if not links:
            logger.error(f"sssx: no media in the result for {status_id}")
            return None
        if len(links) > 1:
            return Answer(links, result_type=ResultType.items_list)
        if links[0].filetype == FileType.img:
            return Answer(links, result_type=ResultType.image_url)
        return Answer(links)

    async def run(self, url: str) -> Answer | None:
        match = TWEET_URL_RE.search(url)
        if not match:
            return None

        headers = {
            "User-Agent": USER_AGENT,
            "Origin": SSSX_SITE,
            "Referer": f"{SSSX_SITE}/",
            "HX-Request": "true",
        }
        data = {"id": match.group(0), "locale": "en", "source": "form"}
        async with ClientSession(headers=headers, timeout=ClientTimeout(total=30)) as session:
            for attempt in range(1, SSSX_ATTEMPTS + 1):
                async with session.post(f"{SSSX_SITE}/", data=data, allow_redirects=False) as resp:
                    trigger = resp.headers.get("HX-Trigger")
                    if trigger == "ssssuccess":
                        return self._parse(await resp.text(), match.group(2))
                    if trigger != "ssslimitexceed":
                        logger.error(f"sssx: HTTP {resp.status}, HX-Trigger {trigger}")
                        return None
                if attempt < SSSX_ATTEMPTS:
                    logger.info(f"sssx: attempt {attempt} rate-limited, retrying")
                    await asyncio.sleep(SSSX_RETRY_DELAY)
        logger.error("sssx: still rate-limited, giving up")
        return None


def extract_id(text: str) -> str:
    match = TWEET_URL_RE.search(text)
    if not match:
        raise ValueError(f"Could not extract X/Twitter ID from: {text}")
    return f"X:{match.group(2)}"
