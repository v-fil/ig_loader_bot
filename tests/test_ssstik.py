"""SsstikSessionStrategy with mocked HTTP.

Like the snaptik suite, every failure shape must return None without raising.
The retry loop gets its own coverage: ssstik signals rate-limiting with an
empty 200 body, so a retry that recovers is the normal happy path under load.
"""
import pytest
from aioresponses import aioresponses

from strategies import tiktok
from strategies.tiktok import SsstikSessionStrategy, _ssstik_download_link
from strategies.types import ResultType
from tests.conftest import load_fixture

LANDING = "https://ssstik.io/en"
ACTION = "https://ssstik.io/abc?url=dl"
TIKTOK_URL = "https://www.tiktok.com/@zachking/video/6768504823336815877"


@pytest.fixture
def mock_http():
    with aioresponses() as m:
        yield m


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch):
    monkeypatch.setattr(tiktok, "SSSTIK_RETRY_DELAY", 0)


async def test_happy_path(mock_http):
    mock_http.get(LANDING, body=load_fixture("ssstik_page.html"))
    mock_http.post(ACTION, body=load_fixture("ssstik_action.html"))

    answer = await SsstikSessionStrategy().run(TIKTOK_URL)

    assert answer.result_type == ResultType.video_url
    assert len(answer.links) == 1
    assert answer.links[0].url.startswith("https://tikcdn.io/ssstik/")


async def test_page_without_token_returns_none(mock_http):
    mock_http.get(LANDING, body="<html><body>no s_tt here</body></html>", repeat=True)

    assert await SsstikSessionStrategy().run(TIKTOK_URL) is None


async def test_empty_body_retries_then_succeeds(mock_http):
    """An empty 200 is ssstik's rate-limit signal; the next attempt recovers."""
    mock_http.get(LANDING, body=load_fixture("ssstik_page.html"), repeat=True)
    mock_http.post(ACTION, body="")
    mock_http.post(ACTION, body=load_fixture("ssstik_action.html"))

    answer = await SsstikSessionStrategy().run(TIKTOK_URL)

    assert answer is not None
    assert answer.links[0].url.startswith("https://tikcdn.io/ssstik/")


async def test_empty_body_every_attempt_returns_none(mock_http):
    mock_http.get(LANDING, body=load_fixture("ssstik_page.html"), repeat=True)
    mock_http.post(ACTION, body="", repeat=True)

    assert await SsstikSessionStrategy().run(TIKTOK_URL) is None


async def test_gives_up_after_configured_attempts(mock_http):
    mock_http.get(LANDING, body=load_fixture("ssstik_page.html"), repeat=True)
    mock_http.post(ACTION, body="", repeat=True)

    await SsstikSessionStrategy().run(TIKTOK_URL)

    posts = [k for k in mock_http.requests if k[0] == "POST"]
    assert sum(len(mock_http.requests[k]) for k in posts) == tiktok.SSSTIK_ATTEMPTS


@pytest.mark.parametrize(
    "body",
    [
        "<div>no anchors at all</div>",
        '<a class="download_link music" href="https://tikcdn.io/ssstik/m/abc">MP3</a>',
        '<a class="download_link without_watermark_hd" href="">HD</a>',
        '<a class="download_link" href="#">placeholder</a>',
    ],
    ids=["no-anchor", "music-only", "hd-empty-href", "non-http-href"],
)
async def test_response_without_usable_link_returns_none(mock_http, body):
    mock_http.get(LANDING, body=load_fixture("ssstik_page.html"), repeat=True)
    mock_http.post(ACTION, body=body, repeat=True)

    assert await SsstikSessionStrategy().run(TIKTOK_URL) is None


def test_link_parser_skips_hd_and_music_and_unescapes():
    """The real fragment orders HD (empty href) before the usable link."""
    body = (
        '<a class="download_link without_watermark_hd quality-best" href="">HD</a>'
        '<a class="download_link without_watermark" '
        'href="https://tikcdn.io/ssstik/123?st=abc&amp;e=456">Without watermark</a>'
        '<a class="download_link music" href="https://tikcdn.io/ssstik/m/xyz">MP3</a>'
    )

    assert _ssstik_download_link(body) == "https://tikcdn.io/ssstik/123?st=abc&e=456"


def test_link_parser_reads_real_fixture():
    url = _ssstik_download_link(load_fixture("ssstik_action.html"))

    assert url.startswith("https://tikcdn.io/ssstik/")
    assert "/ssstik/m/" not in url  # not the MP3 link
