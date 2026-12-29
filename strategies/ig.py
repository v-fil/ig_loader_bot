import asyncio
import html
import logging
import re
import tempfile
from os import getcwd, getenv, path

import dukpy
from aiohttp import ClientSession, ClientTimeout
import instaloader
from playwright.async_api import Error
from playwright.async_api import TimeoutError as PWTimeoutError
from playwright.async_api import async_playwright
from yt_dlp import YoutubeDL
from yt_dlp.utils import YoutubeDLError

from strategies.base import AbstractStrategy, ResultType, Answer
from strategies.utils import Link, FileType, USER_AGENT

DEBUG = getenv("DEBUG", "").lower() in ("1", "true", "yes")

logger = logging.getLogger()

SESSION_FILE = path.join(getcwd(), 'tmp', 'ig.session')


def check_session() -> None:
    """Log the Instagram session status so auth problems are visible at startup.

    Without a valid session instaloader falls back to anonymous requests, which
    Instagram rate-limits hard (429/500) - the most common cause of failed IG
    downloads. This makes that state obvious in the logs instead of silent.
    """
    loader = instaloader.Instaloader(iphone_support=False)
    try:
        loader.load_session_from_file(username='stub', filename=SESSION_FILE)
    except FileNotFoundError:
        logger.warning(f"IG session: no file at {SESSION_FILE} - running anonymously, downloads will be rate-limited")
        return

    sessionid = loader.context._session.cookies.get('sessionid')
    if not sessionid:
        logger.warning("IG session: file present but sessionid is empty - running anonymously, downloads will be rate-limited")
        return

    try:
        username = whoami(loader.context._session)
    except Exception as e:  # network/parse errors shouldn't block startup
        logger.error(f"IG session: could not validate sessionid ({e}) - continuing")
        return

    if username:
        logger.info(f"IG session: authenticated as @{username}")
    else:
        logger.warning(
            "IG session: sessionid is invalid (expired or logged out) - refresh it with "
            "`python tools/ig_session.py import`"
        )


# Public Instagram web app id, required by the api/v1 endpoints.
IG_APP_ID = "936619743392459"


def whoami(session) -> str | None:
    """Username behind this requests session's cookies, or None if not logged in.

    Reads the logged-in marker off the web homepage, which is the one probe that
    still discriminates all three states with a plain browser User-Agent:

      authenticated -> 200 whose payload carries the viewer's "username"
      anonymous     -> 200 with no username in the payload
      expired       -> 302 to /accounts/login/ (and a redirect *loop* if followed,
                       hence allow_redirects=False)

    The alternatives all lie. instaloader's test_login() rides a pinned GraphQL
    doc_id that Instagram has retired, so it 401s on good sessions;
    api/v1/accounts/current_user/ is a mobile-app endpoint that answers a web
    session {"message": "useragent mismatch"}; and the web_form_data endpoint is
    simply gone (404, with a not-logged-in shell served to authed sessions too).
    """
    resp = session.get(
        "https://www.instagram.com/",
        headers={"User-Agent": USER_AGENT, "X-IG-App-ID": IG_APP_ID, "Accept": "*/*"},
        timeout=30,
        allow_redirects=False,
    )
    if resp.status_code != 200:
        return None
    match = re.search(r'"username":"([^"]{1,40})"', resp.text)
    return match.group(1) if match else None


def _best_image_url(node: dict) -> str | None:
    """Highest-resolution image URL from an api/v1 media node (candidates[0])."""
    candidates = (node.get("image_versions2") or {}).get("candidates") or []
    return candidates[0]["url"] if candidates else None


def _best_video_url(node: dict) -> str | None:
    """Highest-quality video URL from an api/v1 media node (video_versions[0])."""
    versions = node.get("video_versions") or []
    return versions[0]["url"] if versions else None


def _answer_from_media_info(item: dict, shortcode: str) -> Answer | None:
    """Build an Answer from an api/v1 media-info item.

    media_type: 1 = image, 2 = video, 8 = carousel. CDN URLs are passed through
    unchanged - they are signed and must reach the wire byte-for-byte.
    """
    media_type = item.get("media_type")
    if media_type == 8:  # carousel / sidecar
        result = Answer(result_type=ResultType.items_list)
        for i, child in enumerate(item.get("carousel_media") or []):
            if child.get("media_type") == 2:
                url = _best_video_url(child)
                if url:
                    result.links.append(Link(url, file_type=FileType.video, filename=f"{shortcode}_{i}.mp4"))
            else:
                url = _best_image_url(child)
                if url:
                    result.links.append(Link(url, file_type=FileType.img, filename=f"{shortcode}_{i}.jpg"))
        return result if result.links else None
    if media_type == 2:  # video / reel
        url = _best_video_url(item)
        if url:
            return Answer(
                links=[Link(url, file_type=FileType.video, filename=shortcode + ".mp4")],
                result_type=ResultType.video_url,
            )
        logger.info(f"ig media-info: video {shortcode} has no video_versions")
        return None
    if media_type == 1:  # single image
        url = _best_image_url(item)
        if url:
            return Answer(
                links=[Link(url, file_type=FileType.img, filename=shortcode + ".jpg")],
                result_type=ResultType.image_url,
            )
        return None
    logger.info(f"ig media-info: unhandled media_type {media_type!r} for {shortcode}")
    return None


def _fetch_media_info(session, media_id: int) -> dict | None:
    """GET the api/v1 media-info JSON for a media id, or None on a bad response."""
    resp = session.get(
        f"https://www.instagram.com/api/v1/media/{media_id}/info/",
        headers={
            "User-Agent": USER_AGENT,
            "X-IG-App-ID": IG_APP_ID,
            "Accept": "*/*",
            # Since ~2026-12 IG answers api/v1 calls lacking Sec-Fetch-Site:
            # same-origin with a 200 HTML app shell instead of JSON, even on
            # a valid session. Send the full fetch() triple a browser does.
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
        },
        timeout=30,
        allow_redirects=False,
    )
    if resp.status_code != 200:
        logger.error(f"ig media-info: HTTP {resp.status_code} for media {media_id}")
        return None
    content_type = resp.headers.get("Content-Type", "")
    if "json" not in content_type:
        logger.error(f"ig media-info: non-JSON response ({content_type!r}) for media {media_id}")
        return None
    return resp.json()


class IgMediaInfoStrategy(AbstractStrategy):
    """Fetch post media via Instagram's REST api/v1/media/{id}/info/ endpoint.

    This is the path IG's own web client uses to load a single post. The media id
    is derived from the shortcode locally, so unlike instaloader's GraphQL path it
    needs no rotating doc_id (the value instaloader pins keeps getting retired by
    Instagram). The request is authenticated with the saved session.
    """

    @staticmethod
    def _load_post(url: str) -> Answer | None:
        loader = instaloader.Instaloader(iphone_support=False)
        try:
            loader.load_session_from_file(username='stub', filename=SESSION_FILE)
        except FileNotFoundError:
            pass
        try:
            shortcode = extract_id(url).removeprefix("IG:")
            media_id = instaloader.Post.shortcode_to_mediaid(shortcode)
            data = _fetch_media_info(loader.context._session, media_id)
            if not data:
                return None
            items = data.get("items") or []
            if not items:
                logger.info(f"ig media-info: no items for {shortcode}")
                return None
            return _answer_from_media_info(items[0], shortcode)
        except Exception as e:
            logger.error(f"ig media-info failed ({type(e).__name__}: {e}) - falling through to next strategy")
            return None

    async def run(self, url: str) -> Answer | None:
        return await asyncio.to_thread(self._load_post, url)


class InstaloaderStrategy(AbstractStrategy):
    @staticmethod
    def _load_post(url: str) -> Answer | None:
        loader = instaloader.Instaloader(iphone_support=False)
        try:
            loader.load_session_from_file(username='stub', filename=SESSION_FILE)
        except FileNotFoundError:
            pass
        try:
            post = instaloader.Post.from_shortcode(loader.context, extract_id(url).removeprefix("IG:"))
            if post.is_video:
                video_url = post.video_url
                if video_url:
                    video_url_parts = video_url.split("/v/")
                    if len(video_url_parts) > 1:
                        video_url = 'https://scontent.cdninstagram.com/v/' + video_url_parts[1]
                    return Answer(
                        links=[Link(video_url, file_type=FileType.video, filename=post.shortcode + '.mp4')],
                        result_type=ResultType.video_url,
                    )
                logger.info(f"instaloader: video post {post.shortcode} has no video_url")
            elif post.typename == 'GraphSidecar':
                result = Answer(result_type=ResultType.items_list)
                for i, node in enumerate(post.get_sidecar_nodes()):
                    if node.is_video:
                        link = Link(node.video_url, file_type=FileType.video, filename=f"{post.shortcode}_{i}.mp4")
                    else:
                        link = Link(node.display_url, file_type=FileType.img, filename=f"{post.shortcode}_{i}.jpg")
                    result.links.append(link)
                return result
            elif post.typename == 'GraphImage':
                # Single photo: sent via sendPhoto (a one-item media group is
                # not allowed by Telegram).
                return Answer(
                    links=[Link(post.url, file_type=FileType.img, filename=post.shortcode + '.jpg')],
                    result_type=ResultType.image_url,
                )
            else:
                logger.info(f"instaloader: unhandled post type '{post.typename}' for {post.shortcode}")
        except instaloader.InstaloaderException as e:
            logger.error(f"InstaloaderException: {e}")
        except Exception as e:
            # instaloader pins Instagram GraphQL doc_ids; when Instagram rotates
            # them the response comes back as {"data": null} and instaloader's
            # internals raise a raw TypeError/KeyError (not an InstaloaderException)
            # before its own guard runs. Swallow any such failure so the registry
            # falls through to the FastDL strategies instead of crashing the request.
            logger.error(f"instaloader failed ({type(e).__name__}: {e}) - falling through to next strategy")

    async def run(self, url: str) -> Answer | None:
        return await asyncio.to_thread(self._load_post, url)


class FastDLSessionStrategy(AbstractStrategy):
    async def run(self, url: str) -> Answer | None:
        async with ClientSession() as session:
            # try to get correct headers
            async with session.get(
                'https://fastdown.to/en',
                headers={
                    'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,'
                              'image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
                    'accept-language': 'uk',
                    'priority': 'u=0, i',
                    'sec-ch-ua': '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
                    'sec-ch-ua-mobile': '?0',
                    'sec-ch-ua-platform': '"Windows"',
                    'sec-fetch-dest': 'document',
                    'sec-fetch-mode': 'navigate',
                    'sec-fetch-site': 'none',
                    'sec-fetch-user': '?1',
                    'upgrade-insecure-requests': '1',
                    'User-Agent': USER_AGENT,
                }
            ) as get_resp:
                if get_resp.status != 200:
                    return None

            async with session.post(
                'https://fastdown.to/api/ajaxSearch',
                data={
                    'q': url,
                    't': 'media',
                    'v': 'v2',
                    'lang': 'en',
                    'cftoken': ''
                }
            ) as resp:
                if resp.status != 200:
                    logger.error(await resp.text())
                    return None

                try:
                    data = await resp.json(content_type=None)
                except ValueError:
                    logger.error(f'fastdl: non-JSON response: {(await resp.text())[:500]}')
                    return None

            if not isinstance(data, dict) or 'data' not in data:
                logger.error(f'url loaded with incomplete result: {data}')
                return None

            code = data['data']
            # fastdown answers in two formats: an obfuscated JS payload that
            # writes the result HTML into the page, or (seen 2026-12-02, with
            # "v": "v1") the result HTML itself. Only the former needs dukpy.
            if code.lstrip().startswith('<'):
                links = self._parse_links(code)
            else:
                links = self._parse_links(await self._eval_payload(code))

            if not links:
                logger.error('fastdl: no download links found in result')
                return None

            if len(links) == 1:
                rt = ResultType.video_url if links[0].filetype == FileType.video else ResultType.image_url
                return Answer(links, result_type=rt)
            return Answer(links, result_type=ResultType.items_list)

    @staticmethod
    async def _eval_payload(code: str) -> str:
        preamble = (
            'var location = {hostname: "fastdown.to", href: "https://fastdown.to/en"};'
            'var __captured = {};'
            'function FakeEl() { this.innerHTML = ""; this.style = {}; this.children = []; this.appendChild = function(){}; this.setAttribute = function(){}; }'
            'var document = {location: location,'
            '  getElementById: function(id) { if(!__captured[id]) __captured[id] = new FakeEl(); return __captured[id]; },'
            '  querySelector: function() { return new FakeEl(); },'
            '  createElement: function() { return new FakeEl(); }'
            '};'
            'var window = {location: location, document: document};'
        )
        epilogue = 'var __vals = []; for(var k in __captured) __vals.push(__captured[k].innerHTML); __vals.join("|||");'
        # NOTE: this executes JS returned by fastdown.to. Duktape has no fs/network
        # bindings and document/window are stubbed above, so a malicious response
        # is contained by the interpreter sandbox.
        decoded = await asyncio.to_thread(dukpy.evaljs, f'{preamble} (function() {{ {code} }})(); {epilogue}')
        return str(decoded).replace('\\', '')

    @staticmethod
    def _parse_links(result: str) -> list[Link]:
        # Carousel items are <li>s; a single video may come without any <li>.
        # Images carry their URL in <option value="URL"> (largest first), videos
        # in <a title="Download Video" href="URL"> next to a "Download Thumbnail"
        # link. Resolve every item separately: a carousel can mix both forms.
        links = []
        for item in re.split(r'<li>', result):
            dl_url = re.search(r'<option value="(https://dl\.snapcdn\.app/[^"]*)"', item)
            if dl_url:
                ft = FileType.video if 'icon-dlvideo' in item else FileType.img
                links.append(Link(dl_url.group(1), file_type=ft))
                continue
            for tag in re.findall(r'<a\s[^>]*>', item):
                dl_url = re.search(r'href="(https://dl\.snapcdn\.app/[^"]*)"', tag)
                if dl_url and 'title="Download Video"' in tag:
                    links.append(Link(dl_url.group(1), file_type=FileType.video))
                    break
        return links


class FastDLPlaywrightStrategy(AbstractStrategy):
    MODAL = "#closeModalBtn"
    RESULT = "#search-result > ul > li > div > div:nth-child(3) > a"

    async def run(self, url: str) -> Answer | None:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=not DEBUG)
            page = await browser.new_page()
            try:
                await page.goto("https://fastdown.to/")
                await page.get_by_role("textbox").fill(url)

                await asyncio.sleep(0.5)
                await page.get_by_role("button").click()
                try:
                    # An ad modal sometimes covers the page and has to be closed
                    # first, but usually the results just appear: wait for
                    # whichever comes first. ":visible" keeps a hidden element
                    # of one kind from blocking the wait for the other.
                    await page.wait_for_selector(f"{self.MODAL}:visible, {self.RESULT}:visible")
                    modal = await page.query_selector(f"{self.MODAL}:visible")
                    if modal:
                        try:
                            await modal.click(timeout=5000)
                        except Error as e:
                            logger.info(f"{self.__class__.__name__} could not close the modal: {e}")

                    await page.wait_for_selector(self.RESULT)
                    # one <li> per carousel item, each with its own download button
                    result_buttons = await page.query_selector_all(self.RESULT)
                    links = []
                    for button in result_buttons:
                        _url = await button.get_attribute("href")
                        if not _url:
                            continue
                        title = (await button.get_attribute("title")) or ""
                        ft = FileType.video if "video" in title.lower() else FileType.img
                        links.append(Link(_url, file_type=ft))
                    if not links:
                        logger.info(f"{self.__class__.__name__} found no download links")
                        return
                    if len(links) > 1:
                        return Answer(links, result_type=ResultType.items_list)
                    if links[0].filetype == FileType.video:
                        return Answer(links)
                    return Answer(links, result_type=ResultType.image_url)
                except PWTimeoutError:
                    await page.screenshot(path=path.join(tempfile.gettempdir(), "result_not_found.png"))
                    logger.info(
                        f"{self.__class__.__name__} failed to find search result"
                    )
                    return

            except (AttributeError, Error) as e:
                try:
                    await page.screenshot(path=path.join(tempfile.gettempdir(), "scr.png"))
                except Error:
                    pass
                logger.error(str(e))


def _answer_from_links(links: list[Link]) -> Answer | None:
    if not links:
        return None
    if len(links) > 1:
        return Answer(links, result_type=ResultType.items_list)
    if links[0].filetype == FileType.video:
        return Answer(links, result_type=ResultType.video_url)
    return Answer(links, result_type=ResultType.image_url)


def _post_url(url: str) -> tuple[str, str]:
    """(shortcode, canonical post URL) - /p/ serves reels too, tracking params dropped."""
    shortcode = extract_id(url).removeprefix("IG:").split("?")[0]
    return shortcode, f"https://www.instagram.com/p/{shortcode}/"


# Several strategies have to fit in main.py's 120 s budget for the whole chain.
SITE_TIMEOUT = ClientTimeout(total=25)


class DownloadgramStrategy(AbstractStrategy):
    """downloadgram.org: one plain POST, no token or captcha."""

    async def run(self, url: str) -> Answer | None:
        shortcode, post_url = _post_url(url)
        async with ClientSession(timeout=SITE_TIMEOUT, headers={'User-Agent': USER_AGENT}) as session:
            async with session.post(
                'https://api.downloadgram.org/media',
                data={'url': post_url, 'v': '3', 'lang': 'en'},
                headers={'Origin': 'https://downloadgram.org', 'Referer': 'https://downloadgram.org/'},
            ) as resp:
                body = await resp.text()
                if resp.status != 200:
                    logger.error(f'downloadgram: HTTP {resp.status}: {body[:300]}')
                    return None

        answer = _answer_from_links(self._parse_links(body, shortcode))
        if not answer:
            logger.error(f'downloadgram: no download links in result: {body[:300]}')
        return answer

    @staticmethod
    def _parse_links(body: str, shortcode: str) -> list[Link]:
        # The answer is JS assigning the result HTML as a string literal, with
        # spaces and quotes written as \x20 / \x22. Each item is an <img> or a
        # <video> preview followed by its DOWNLOAD link.
        markup = re.sub(r'\\x([0-9a-fA-F]{2})', lambda m: chr(int(m.group(1), 16)), body)
        links = []
        for item in re.split(r'(?=<(?:img|video)\s)', markup)[1:]:
            href = re.search(r'<a\s[^>]*href\s*=\s*"(https://cdn\.downloadgram\.org/[^"]+)"', item)
            if not href:
                continue
            is_video = item.startswith('<video')
            links.append(Link(
                html.unescape(href.group(1)),
                file_type=FileType.video if is_video else FileType.img,
                filename=f"{shortcode}_{len(links)}.{'mp4' if is_video else 'jpg'}",
            ))
        return links


class IndownStrategy(AbstractStrategy):
    """indown.io: a Laravel form, so the POST needs the page's cookies and _token."""

    async def run(self, url: str) -> Answer | None:
        shortcode, post_url = _post_url(url)
        async with ClientSession(timeout=SITE_TIMEOUT, headers={'User-Agent': USER_AGENT}) as session:
            async with session.get('https://indown.io/en') as resp:
                page = await resp.text()
            token = re.search(r'name="_token" value="([^"]+)"', page)
            referer = re.search(r'name="referer" value="([^"]+)"', page)
            if not token or not referer:
                logger.error(f'indown: no form token on the page (HTTP {resp.status})')
                return None

            async with session.post(
                'https://indown.io/download',
                data={'referer': referer.group(1), 'locale': 'en', '_token': token.group(1), 'link': post_url},
                headers={'Origin': 'https://indown.io', 'Referer': referer.group(1)},
            ) as resp:
                body = await resp.text()
                if resp.status != 200:
                    logger.error(f'indown: HTTP {resp.status}')
                    return None

        answer = _answer_from_links(self._parse_links(body, shortcode))
        if not answer:
            if 'Too many requests' in body:
                logger.error('indown: rate-limited (20 downloads per hour)')
            else:
                logger.error('indown: no download links in result')
        return answer

    @staticmethod
    def _parse_links(body: str, shortcode: str) -> list[Link]:
        # Every item is an image-link <div> or a <video>, then two buttons:
        # "Server 1" is Instagram's own CDN URL, "Server 2" the same file through
        # indown's proxy. Take the first button of each item.
        _, _, result = body.partition('id="result"')
        links = []
        for item in re.split(r'(?=<video\s|<div class="image-link")', result)[1:]:
            href = re.search(r'<a\s+href="(https://[^"]+)"[^>]*>\s*<button', item)
            if not href:
                continue
            is_video = item.startswith('<video')
            links.append(Link(
                html.unescape(href.group(1)),
                file_type=FileType.video if is_video else FileType.img,
                filename=f"{shortcode}_{len(links)}.{'mp4' if is_video else 'jpg'}",
            ))
        return links


class IgYtDlpStrategy(AbstractStrategy):
    """Instagram's logged-out web API via yt-dlp.

    Deliberately anonymous: never give it tmp/ig.session, the point is to spare
    that account. It does use this host's IP, which Instagram rate-limits.
    """

    YDL_OPTS = {
        'quiet': True,
        'no_warnings': True,
        'noprogress': True,
        'cachedir': False,
        'socket_timeout': 20,
        # Photos have no formats; without this they raise instead of returning
        # their image URLs.
        'ignore_no_formats_error': True,
        'logger': logger,
    }

    @classmethod
    def _load(cls, url: str) -> Answer | None:
        shortcode, post_url = _post_url(url)
        try:
            with YoutubeDL(cls.YDL_OPTS) as ydl:
                # process=False keeps Instagram's own order. Processing sorts
                # images by URL when they come without dimensions, which would
                # make "the largest" a random pick.
                info = ydl.extract_info(post_url, download=False, process=False)
        except YoutubeDLError as e:
            logger.error(f"yt-dlp failed for {post_url}: {e}")
            return None
        if not info:
            return None

        entries = list(info['entries']) if 'entries' in info else [info]
        links = []
        for i, entry in enumerate(entries):
            formats = entry.get('formats') or []
            if formats:
                # Progressive files carry sound; "dash-*" ones are video-only
                # or audio-only and would arrive silent.
                media = next((f for f in formats if not str(f.get('format_id')).startswith('dash')), None)
                file_type, ext = FileType.video, 'mp4'
            else:
                media = (entry.get('thumbnails') or [None])[-1]  # largest is last
                file_type, ext = FileType.img, 'jpg'
            if not media:
                # Let the next strategy try rather than send an incomplete album.
                logger.error(f"yt-dlp: item {i} of {shortcode} has no usable media")
                return None
            links.append(Link(media['url'], file_type=file_type, filename=f"{shortcode}_{i}.{ext}"))
        return _answer_from_links(links)

    async def run(self, url: str) -> Answer | None:
        return await asyncio.to_thread(self._load, url)


def extract_id(text: str) -> str:
    match = re.search(r"https://[w.]*instagram\.com/(reels?|share|p)/([^/]*)/*", text)
    if not match:
        raise ValueError(f"Could not extract Instagram ID from: {text}")
    return f"IG:{match.group(2)}"


async def preprocess_url(url: str) -> str:
    if '/share/' in url:
        async with ClientSession() as session:
            async with session.get(url) as result:
                return str(result.url)
    return url
