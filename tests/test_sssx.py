"""SssxStrategy with mocked HTTP."""
import pytest
from aioresponses import aioresponses

from strategies import x
from strategies.types import FileType, ResultType
from strategies.x import SssxStrategy

TWEET_URL = "https://x.com/someuser/status/123"
SITE = "https://sssx.io/"
LIMITED = {"status": 200, "body": "", "headers": {"HX-Trigger": "ssslimitexceed"}}


def section(heading: str, *paths: str) -> str:
    anchors = "".join(
        f'<a href="https://ssscdn.io/sssx/{p}" class="download_link">x</a>' for p in paths
    )
    return f'<h2 class="text-xl">\n  Download {heading}  </h2>{anchors}'


def result(*sections: str) -> dict:
    return {
        "status": 301,
        "body": "<html>" + "".join(sections),
        "headers": {"HX-Trigger": "ssssuccess", "Location": "/result_various?en"},
    }


@pytest.fixture
def mock_http():
    with aioresponses() as m:
        yield m


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch):
    monkeypatch.setattr(x, "SSSX_RETRY_DELAY", 0)


async def test_video_takes_first_quality_without_following_redirect(mock_http):
    mock_http.post(SITE, **result(section("video", "123/hd?st=a-_b&e=1", "123/sd?st=c&e=1")))

    answer = await SssxStrategy().run(f"{TWEET_URL}/video/1?s=12")

    assert answer.result_type == ResultType.video_url
    assert [link.url for link in answer.links] == ["https://ssscdn.io/sssx/123/hd?st=a-_b&e=1"]
    ((request,),) = mock_http.requests.values()
    assert request.kwargs["data"]["id"] == TWEET_URL
    assert request.kwargs["allow_redirects"] is False


async def test_photo(mock_http):
    mock_http.post(SITE, **result(section("image", "123/img?st=a&e=1")))

    answer = await SssxStrategy().run(TWEET_URL)

    assert answer.result_type == ResultType.image_url
    assert answer.links[0].filetype == FileType.img


async def test_album_keeps_order_and_takes_first_quality(mock_http):
    mock_http.post(SITE, **result(
        section("image #1", "123/one?st=a&e=1"),
        section("video #2", "123/hd?st=b&e=1", "123/sd?st=c&e=1"),
    ))

    answer = await SssxStrategy().run(TWEET_URL)

    assert answer.result_type == ResultType.items_list
    assert [(link.url, link.filetype) for link in answer.links] == [
        ("https://ssscdn.io/sssx/123/one?st=a&e=1", FileType.img),
        ("https://ssscdn.io/sssx/123/hd?st=b&e=1", FileType.video),
    ]


async def test_rate_limit_retries_then_succeeds(mock_http):
    mock_http.post(SITE, **LIMITED)
    mock_http.post(SITE, **result(section("video", "123/hd?st=a&e=1")))

    assert await SssxStrategy().run(TWEET_URL) is not None


async def test_rate_limit_gives_up(mock_http):
    mock_http.post(SITE, **LIMITED, repeat=True)

    assert await SssxStrategy().run(TWEET_URL) is None
    assert sum(map(len, mock_http.requests.values())) == x.SSSX_ATTEMPTS


@pytest.mark.parametrize("response", [
    result(section("video", "999/hd?st=a&e=1")),  # what sssx does for a missing tweet
    result(section("video", "1234/hd?st=a&e=1")),
    result(section("image #1", "123/one?st=a&e=1"), section("image #2")),
    result(section("audio", "123/one?st=a&e=1")),
    result(),
    {"status": 500},
    {"status": 200, "body": ""},
], ids=["other-tweet", "id-prefix", "incomplete-album", "unknown-kind", "no-media", "http-500", "no-trigger"])
async def test_unusable_response_returns_none(mock_http, response):
    mock_http.post(SITE, **response)

    assert await SssxStrategy().run(TWEET_URL) is None


async def test_non_status_url_returns_none():
    assert await SssxStrategy().run("https://x.com/someuser") is None
