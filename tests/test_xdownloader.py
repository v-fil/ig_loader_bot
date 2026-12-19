"""XDownloaderStrategy with mocked HTTP."""
import pytest
from aioresponses import aioresponses

from strategies import x
from strategies.types import ResultType
from strategies.x import XDownloaderStrategy

TWEET_URL = "https://x.com/someuser/status/123"
REQUEST_URL = "https://api.x-downloader.com/request"
STATE_URL = "https://api.x-downloader.com/download/abc"


def job(status: str, **extra) -> dict:
    return {"_id": "abc", "status": status, "host": "dl.x-downloader.com", "filename": "v.mp4", **extra}


@pytest.fixture
def mock_http():
    with aioresponses() as m:
        yield m


@pytest.fixture(autouse=True)
def no_poll_delay(monkeypatch):
    monkeypatch.setattr(x, "XDL_POLL_INTERVAL", 0)


async def test_polls_until_finished(mock_http):
    mock_http.post(REQUEST_URL, payload=job("starting"))
    mock_http.get(STATE_URL, payload=job("downloading"))
    mock_http.get(STATE_URL, payload=job("finished"))

    answer = await XDownloaderStrategy().run(f"{TWEET_URL}/video/1?s=20")

    assert answer.result_type == ResultType.video_url
    assert [link.url for link in answer.links] == ["https://dl.x-downloader.com/v.mp4"]
    (request,) = next(calls for (method, _), calls in mock_http.requests.items() if method == "POST")
    assert request.kwargs["json"] == {"url": TWEET_URL, "type": ".mp4"}


async def test_already_finished_uses_first_format_and_escapes_name(mock_http):
    mock_http.post(REQUEST_URL, payload=job("finished", formats=[
        {"label": "1080p", "host": "dl2.x-downloader.com", "filename": "a b.mp4"},
        {"label": "360p", "host": "dl2.x-downloader.com", "filename": "low.mp4"},
    ]))

    answer = await XDownloaderStrategy().run(TWEET_URL)

    assert answer.links[0].url == "https://dl2.x-downloader.com/a%20b.mp4"


async def test_job_error_returns_none(mock_http):
    mock_http.post(REQUEST_URL, payload=job("starting"))
    mock_http.get(STATE_URL, payload=job("error", error="No video could be found in this tweet"))

    assert await XDownloaderStrategy().run(TWEET_URL) is None


async def test_deadline_returns_none(mock_http, monkeypatch):
    monkeypatch.setattr(x, "XDL_POLL_DEADLINE", -1)
    mock_http.post(REQUEST_URL, payload=job("starting"))

    assert await XDownloaderStrategy().run(TWEET_URL) is None


@pytest.mark.parametrize("response", [
    {"status": 500},
    {"payload": {"status": "starting"}},
    {"payload": {"_id": "abc", "status": "finished"}},
])
async def test_bad_response_returns_none(mock_http, response):
    mock_http.post(REQUEST_URL, **response)

    assert await XDownloaderStrategy().run(TWEET_URL) is None


async def test_non_status_url_returns_none():
    assert await XDownloaderStrategy().run("https://x.com/someuser") is None
