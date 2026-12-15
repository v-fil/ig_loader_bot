import asyncio
import logging
import re
from urllib.parse import parse_qs, urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout
from yt_dlp import YoutubeDL
from yt_dlp.utils import YoutubeDLError

from strategies.base import AbstractStrategy
from strategies.types import FileType, ResultType
from strategies.utils import USER_AGENT, Answer, Link

logger = logging.getLogger()

YDL_OPTS = {
    # "hd"/"sd" are Facebook's progressive files: one direct URL carrying both
    # video and audio. Everything else yt-dlp lists is DASH, where the two are
    # separate streams - sending one of those would give a silent video.
    'format': 'hd/sd',
    'quiet': True,
    'no_warnings': True,
    'noprogress': True,
    'noplaylist': True,
    'cachedir': False,
    'socket_timeout': 20,
    'logger': logger,
}

ID_RE = re.compile(
    r"https://(?:"
    r"(?:(?:www|m|web)\.)?facebook\.com/(?:"
    r"reel/(\d+)"
    r"|(?:watch(?:/live)?/?|video\.php)\?(?:[^\s#]*&)?v=(\d+)"
    r"|[^/\s?#]+/videos/(?:[^/\s?#]+/)?(\d+)"
    r"|share/(?:[vr]/)?([\w-]{2,})"
    r")"
    r"|fb\.watch/([\w-]+)"
    r")"
)


class YtDlpStrategy(AbstractStrategy):
    @staticmethod
    def _load(url: str) -> Answer | None:
        try:
            with YoutubeDL(YDL_OPTS) as ydl:
                info = ydl.extract_info(url, download=False)
        except YoutubeDLError as e:
            # Private/login-only posts, posts without a video, and videos with
            # no progressive format all end up here.
            logger.error(f"yt-dlp failed for {url}: {e}")
            return None

        if not info:
            return None
        # A post with several videos comes back as a playlist.
        entries = info['entries'] if 'entries' in info else [info]
        links = [
            Link(entry['url'], FileType.video, f"fb_{entry.get('id')}.mp4")
            for entry in entries
            if entry and entry.get('url')
        ]
        if not links:
            logger.info(f"yt-dlp returned no video links for {url}")
            return None
        if len(links) == 1:
            return Answer(links, result_type=ResultType.video_url)
        return Answer(links, result_type=ResultType.items_list)

    async def run(self, url: str) -> Answer | None:
        return await asyncio.to_thread(self._load, url)


def extract_id(text: str) -> str:
    match = ID_RE.search(text)
    if not match:
        raise ValueError(f"Could not extract Facebook ID from: {text}")
    return f"FB:{next(group for group in match.groups() if group)}"


async def preprocess_url(url: str) -> str:
    """Resolve /share/ and fb.watch links, which yt-dlp has no extractor for."""
    parts = urlsplit(url)
    if parts.hostname != 'fb.watch' and not parts.path.startswith('/share/'):
        return url
    try:
        async with ClientSession(
            timeout=ClientTimeout(total=20), headers={'User-Agent': USER_AGENT}
        ) as session:
            async with session.get(url) as resp:
                resolved = str(resp.url)
    except (ClientError, TimeoutError) as e:
        # Registry.run does not guard preprocess_url, so never raise from here.
        logger.error(f"could not resolve Facebook link {url}: {e}")
        return url

    # Facebook may bounce anonymous clients to /login/?next=<the real URL>.
    target = urlsplit(resolved)
    if target.path.startswith('/login'):
        return parse_qs(target.query).get('next', [url])[0]
    return resolved
