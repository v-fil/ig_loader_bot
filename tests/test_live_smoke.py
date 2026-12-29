"""Phase 5: live smoke tests — these hit the real external services.

Excluded from default runs by the `live` marker (pyproject addopts:
-m "not live"). Run manually before a commit:

    .venv/bin/python -m pytest -m live -v

Nothing here may use tmp/ig.session: the account behind it is at risk of a ban.
The instaloader tests are skipped for that reason.

Ported from /tmp/run_strategy.py (2026-06-12 session); unlike that harness,
links are fetched once with URL(link, encoded=True) to match production.
"""
import asyncio

import pytest
from aiohttp import ClientSession
from yarl import URL

from strategies import fb, ig, threads, tiktok
from strategies import x as x_mod
from strategies.base import get_provider_by_url
from strategies.types import FileType, ResultType
from strategies.utils import USER_AGENT, Answer

pytestmark = pytest.mark.live

STRATEGY_TIMEOUT = 120

# User-approved URLs (2026-06-12) — do not replace without asking the user.
IG_PHOTO = "https://www.instagram.com/p/Cf4_rZ8jz5z/"  # NASA Webb's First Deep Field
IG_CAROUSEL = "https://www.instagram.com/p/DXCYrJCDEcy/"  # NASA carousel
IG_REEL = "https://www.instagram.com/reels/DPsO-jwjMJm/"
X_POST = "https://twitter.com/TheEllenShow/status/440322224407314432"
X_VIDEO = "https://x.com/nasa/status/2132163081526493577"  # user-supplied 2026-12-20
X_PHOTO = "https://x.com/nasa/status/2133232115403628798"  # user-supplied 2026-12-20
X_ALBUM = "https://x.com/nasa/status/2130037478379663637"  # user-supplied 2026-12-20, 7 photos
THREADS_POST = "https://www.threads.com/@zuck/post/DPCXhCwkqEe"
TIKTOK_SHORT = "https://vt.tiktok.com/ZSffquwF2/"
TIKTOK_FULL = "https://www.tiktok.com/@zachking/video/6768504823336815877"  # also in capture.py
FB_REEL = "https://www.facebook.com/reel/3005126343155904"  # user-supplied 2026-12-15

# Always skipped: they send requests from the bot's Instagram account, which has
# had a ban warning and got "feedback_required" from this very test on
# 2026-12-29, while InstaloaderStrategy is not even registered.
uses_ig_account = pytest.mark.skip(reason="would use the bot's Instagram account; strategy is disabled")

MEDIA_CONTENT_TYPES = ("image/", "video/", "application/octet-stream")


async def assert_links_fetchable(answer: Answer) -> None:
    """GET the first KB of every link exactly as production would (encoded=True)."""
    assert answer.links
    for link in answer.links:
        async with ClientSession(headers={"User-Agent": USER_AGENT}) as session:
            async with session.get(URL(link.url, encoded=True)) as resp:
                assert resp.status == 200, f"{link.url[:120]}: HTTP {resp.status}"
                ctype = resp.headers.get("Content-Type", "")
                assert ctype.startswith(MEDIA_CONTENT_TYPES), (
                    f"{link.url[:120]}: content type {ctype!r}"
                )
                await resp.content.read(1024)


# --- Instagram: fastdl ---


async def test_ig_photo_fastdl():
    assert get_provider_by_url(IG_PHOTO) == "instagram"
    async with asyncio.timeout(STRATEGY_TIMEOUT):
        answer = await ig.FastDLSessionStrategy().run(IG_PHOTO)

    assert answer is not None
    assert answer.result_type == ResultType.image_url
    assert len(answer.links) == 1
    assert answer.links[0].filetype == FileType.img
    await assert_links_fetchable(answer)


async def test_ig_carousel_fastdl():
    assert get_provider_by_url(IG_CAROUSEL) == "instagram"
    async with asyncio.timeout(STRATEGY_TIMEOUT):
        answer = await ig.FastDLSessionStrategy().run(IG_CAROUSEL)

    assert answer is not None
    assert answer.result_type == ResultType.items_list
    assert len(answer.links) > 1
    await assert_links_fetchable(answer)


async def test_ig_reel_fastdl():
    # the /reels/ form: regression for the routing fix of 2026-06-12
    assert get_provider_by_url(IG_REEL) == "instagram"
    async with asyncio.timeout(STRATEGY_TIMEOUT):
        answer = await ig.FastDLSessionStrategy().run(IG_REEL)

    assert answer is not None
    assert answer.result_type == ResultType.video_url
    assert len(answer.links) == 1
    assert answer.links[0].filetype == FileType.video
    await assert_links_fetchable(answer)


# --- Instagram: fallbacks that need no account ---


@pytest.mark.parametrize("strategy", [ig.DownloadgramStrategy, ig.IndownStrategy, ig.IgYtDlpStrategy])
@pytest.mark.parametrize("url, result_type, count", [
    (IG_PHOTO, ResultType.image_url, 1),
    (IG_CAROUSEL, ResultType.items_list, 4),
    (IG_REEL, ResultType.video_url, 1),
])
async def test_ig_fallbacks(strategy, url, result_type, count):
    async with asyncio.timeout(STRATEGY_TIMEOUT):
        answer = await strategy().run(url)

    assert answer is not None
    assert answer.result_type == result_type
    assert len(answer.links) == count
    await assert_links_fetchable(answer)


# --- Instagram: instaloader (off, see uses_ig_account) ---


@uses_ig_account
async def test_ig_photo_instaloader():
    async with asyncio.timeout(STRATEGY_TIMEOUT):
        answer = await ig.InstaloaderStrategy().run(IG_PHOTO)

    assert answer is not None
    assert answer.result_type == ResultType.image_url
    assert len(answer.links) == 1
    await assert_links_fetchable(answer)


@uses_ig_account
async def test_ig_carousel_instaloader():
    async with asyncio.timeout(STRATEGY_TIMEOUT):
        answer = await ig.InstaloaderStrategy().run(IG_CAROUSEL)

    assert answer is not None
    assert answer.result_type == ResultType.items_list
    assert len(answer.links) > 1
    await assert_links_fetchable(answer)


@uses_ig_account
async def test_ig_reel_instaloader():
    async with asyncio.timeout(STRATEGY_TIMEOUT):
        answer = await ig.InstaloaderStrategy().run(IG_REEL)

    assert answer is not None
    assert answer.result_type == ResultType.video_url
    assert len(answer.links) == 1
    await assert_links_fetchable(answer)


# --- X / Twitter ---


async def test_x_photo_fxtwitter():
    assert get_provider_by_url(X_POST) == "twitter"
    async with asyncio.timeout(STRATEGY_TIMEOUT):
        answer = await x_mod.FxTwitterStrategy().run(X_POST)

    assert answer is not None
    assert answer.result_type == ResultType.items_list
    assert [link.filetype for link in answer.links] == [FileType.img]
    await assert_links_fetchable(answer)


@pytest.mark.parametrize("url, result_type, count", [
    (X_VIDEO, ResultType.video_url, 1),
    (X_PHOTO, ResultType.image_url, 1),
    (X_ALBUM, ResultType.items_list, 7),
])
async def test_x_sssx(url, result_type, count):
    async with asyncio.timeout(STRATEGY_TIMEOUT):
        answer = await x_mod.SssxStrategy().run(url)

    assert answer is not None
    assert answer.result_type == result_type
    assert len(answer.links) == count
    await assert_links_fetchable(answer)


# --- Threads ---


async def test_threads_post():
    assert get_provider_by_url(THREADS_POST) == "threads"
    # threads.com occasionally serves a JS-only shell to the first request;
    # one retry is enough in practice (observed 2026-06-12)
    answer = None
    for _ in range(2):
        async with asyncio.timeout(STRATEGY_TIMEOUT):
            answer = await threads.ThreadsStrategy().run(THREADS_POST)
        if answer is not None:
            break

    assert answer is not None
    assert answer.result_type == ResultType.items_list
    assert answer.text
    assert all(link.filetype == FileType.img for link in answer.links)
    await assert_links_fetchable(answer)


# --- Facebook ---


async def test_facebook_reel():
    assert get_provider_by_url(FB_REEL) == "facebook"
    async with asyncio.timeout(STRATEGY_TIMEOUT):
        answer = await fb.YtDlpStrategy().run(await fb.preprocess_url(FB_REEL))

    assert answer is not None
    assert answer.result_type == ResultType.video_url
    assert len(answer.links) == 1
    await assert_links_fetchable(answer)


# --- TikTok ---


async def test_tiktok_short_link_ssstik():
    assert get_provider_by_url(TIKTOK_SHORT) == "tiktok"
    resolved = await tiktok.preprocess_url(TIKTOK_SHORT)
    # TikTok's shortener serves server-side clients a degraded fallback
    # Location with an empty username, which the downloaders reject —
    # preprocess_url must never pass that form along (regression, 2026-06-12)
    assert "tiktok.com/@/" not in resolved

    async with asyncio.timeout(STRATEGY_TIMEOUT):
        answer = await tiktok.SsstikSessionStrategy().run(resolved)

    assert answer is not None
    assert answer.result_type == ResultType.video_url
    assert len(answer.links) == 1
    await assert_links_fetchable(answer)


async def test_tiktok_full_link_ssstik():
    assert get_provider_by_url(TIKTOK_FULL) == "tiktok"

    async with asyncio.timeout(STRATEGY_TIMEOUT):
        answer = await tiktok.SsstikSessionStrategy().run(TIKTOK_FULL)

    assert answer is not None
    assert answer.result_type == ResultType.video_url
    await assert_links_fetchable(answer)


@pytest.mark.xfail(
    reason="snaptik.pro rejects every URL as of 2026-08-03; kept as a fallback "
           "in the registry in case it recovers",
    strict=False,
)
async def test_tiktok_snaptik_fallback():
    async with asyncio.timeout(STRATEGY_TIMEOUT):
        answer = await tiktok.SnaptikSessionStrategy().run(TIKTOK_FULL)

    assert answer is not None
    await assert_links_fetchable(answer)
