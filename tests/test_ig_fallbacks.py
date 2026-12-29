"""Instagram fallbacks that need no account: downloadgram, indown, yt-dlp (no network)."""
import pytest
from aioresponses import aioresponses
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from strategies import ig, registry
from strategies.types import FileType, Provider, ResultType

CODE = "Cabc123xyz-"
POST_URL = f"https://www.instagram.com/p/{CODE}/"
SHARED_URL = f"https://www.instagram.com/reel/{CODE}/?img_index=5&igsh=x"

VIDEO, IMG = FileType.video, FileType.img


def summary(answer):
    return [(link.url, link.filetype) for link in answer.links]


# --- downloadgram: markup as served 2026-12-29, tokens shortened ---

DG_API = "https://api.downloadgram.org/media"


def dg_url(token):
    return f"https://cdn.downloadgram.org/?token={token}"


def dg_image(token):
    return (f'<img src="{dg_url("preview")}" loading="lazy"> <br><a download = "" rel = "noopener noreferrer" '
            f'href = "{dg_url(token)}" target = "_blank"> DOWNLOAD </a> <br>')


def dg_video(token):
    return (f'<video class="control-video" controls="controls" muted="" poster="{dg_url("poster")}">'
            f'<source src="{dg_url("preview")}" type="video/mp4"> </video><br>'
            f'<a download="" target="_blank" rel="noopener noreferrer" href="{dg_url(token)}">DOWNLOAD</a><br>')


def dg_body(*items):
    markup = f'<div class="row">{"".join(items)}</div>'.replace(" ", r"\x20").replace('"', r"\x22")
    return f"document['getElementById']('downloadhere')['innerHTML']='{markup}',downloadMore();"


@pytest.mark.parametrize("items, result_type, expected", [
    ([dg_image("a")], ResultType.image_url, [(dg_url("a"), IMG)]),
    ([dg_video("a")], ResultType.video_url, [(dg_url("a"), VIDEO)]),
    ([dg_video("a"), dg_image("b"), dg_video("c")], ResultType.items_list,
     [(dg_url("a"), VIDEO), (dg_url("b"), IMG), (dg_url("c"), VIDEO)]),
])
async def test_downloadgram(items, result_type, expected):
    with aioresponses() as m:
        m.post(DG_API, body=dg_body(*items))
        answer = await ig.DownloadgramStrategy().run(SHARED_URL)
        sent = next(iter(m.requests.values()))[0].kwargs["data"]

    assert sent["url"] == POST_URL  # tracking params dropped
    assert answer.result_type == result_type
    assert summary(answer) == expected


@pytest.mark.parametrize("response", [
    {"status": 429, "body": "<!doctype html>"},
    {"status": 404, "body": '{"error":"Not Found"}'},
    {"status": 200, "body": dg_body()},
])
async def test_downloadgram_failure_returns_none(response):
    with aioresponses() as m:
        m.post(DG_API, **response)
        assert await ig.DownloadgramStrategy().run(POST_URL) is None


# --- indown: markup as served 2026-12-29, URLs and icons shortened ---

INDOWN_PAGE = ('<form><input type="hidden" name="referer" value="https://indown.io/en6" id="referer" />'
               '<input type="hidden" name="_token" value="TOKEN" autocomplete="off"></form>')


def cdn_url(name):
    return f"https://scontent-iad3-1.cdninstagram.com/v/{name}?efg=a%3D%3D&oh=1&oe=2"


def indown_item(name, video=False):
    href = cdn_url(name).replace("&", "&amp;")
    preview = (f'<div>\n<video controls poster="https://d3.indown.io/fetch?url=p">'
               f'<source src="{href}" type="video/mp4" /></video></div>' if video else
               '<div class="image-link">\n<img src="https://d3.indown.io/fetch?url=p" /></div>')
    return (f'<div class="col-md-4 text-center">{preview}<div class="btn-group-vertical">'
            f'<a href="{href}" rel="noopener" class="mb-2">\n<button class="btn">Download Server 1</button></a>'
            f'<a href="https://d4.indown.io/fetch?url=x">\n<button class="btn">Download Server 2</button></a></div></div>')


def indown_body(*items):
    return (f'{INDOWN_PAGE}<div id="result"><div class="row">{"".join(items)}</div></div>'
            '<a href="https://example.com/ad"><button>Install</button></a>')


async def run_indown(result, page=INDOWN_PAGE):
    with aioresponses() as m:
        m.get("https://indown.io/en", body=page)
        m.post("https://indown.io/download", **result)
        answer = await ig.IndownStrategy().run(SHARED_URL)
        posts = [calls[0].kwargs["data"] for (method, _), calls in m.requests.items() if method == "POST"]
    return answer, posts


@pytest.mark.parametrize("items, result_type, expected", [
    ([indown_item("a")], ResultType.image_url, [(cdn_url("a"), IMG)]),
    ([indown_item("a", video=True)], ResultType.video_url, [(cdn_url("a"), VIDEO)]),
    ([indown_item("a"), indown_item("b", video=True), indown_item("c")], ResultType.items_list,
     [(cdn_url("a"), IMG), (cdn_url("b"), VIDEO), (cdn_url("c"), IMG)]),
])
async def test_indown(items, result_type, expected):
    answer, posts = await run_indown({"body": indown_body(*items)})

    assert posts == [{"referer": "https://indown.io/en6", "locale": "en", "_token": "TOKEN", "link": POST_URL}]
    assert answer.result_type == result_type
    assert summary(answer) == expected


@pytest.mark.parametrize("result", [
    {"status": 500, "body": ""},
    {"status": 200, "body": INDOWN_PAGE},  # how a private or unknown post comes back
])
async def test_indown_failure_returns_none(result):
    answer, _ = await run_indown(result)
    assert answer is None


async def test_indown_rate_limit_is_logged(caplog):
    answer, _ = await run_indown({"body": f"{INDOWN_PAGE}<h5>Too many requests</h5>"})
    assert answer is None
    assert "rate-limited" in caplog.text


async def test_indown_without_form_token_does_not_post():
    answer, posts = await run_indown({"body": ""}, page="<html>maintenance</html>")
    assert answer is None
    assert posts == []


# --- yt-dlp ---

VIDEO_ENTRY = {
    "id": "v",
    "formats": [
        {"format_id": "dash-1a", "url": "https://cdn.example/audio"},
        {"format_id": "1", "url": "https://cdn.example/best.mp4"},
        {"format_id": "2", "url": "https://cdn.example/other.mp4"},
        {"format_id": "dash-1v", "url": "https://cdn.example/silent"},
    ],
    "thumbnails": [{"url": "https://cdn.example/cover.jpg"}],
}
IMAGE_ENTRY = {
    "id": "i",
    "formats": [],
    "thumbnails": [{"url": "https://cdn.example/z-small.jpg"}, {"url": "https://cdn.example/a-large.jpg"}],
}
DASH_ONLY_ENTRY = {**VIDEO_ENTRY, "formats": [VIDEO_ENTRY["formats"][0], VIDEO_ENTRY["formats"][3]]}


@pytest.fixture
def extracts(monkeypatch):
    def install(result):
        def extract_info(self, url, download=True, process=True):
            assert (url, download, process) == (POST_URL, False, False)
            if isinstance(result, Exception):
                raise result
            return result
        monkeypatch.setattr(YoutubeDL, "extract_info", extract_info)
    return install


@pytest.mark.parametrize("info, result_type, expected", [
    (VIDEO_ENTRY, ResultType.video_url, [("https://cdn.example/best.mp4", VIDEO)]),
    (IMAGE_ENTRY, ResultType.image_url, [("https://cdn.example/a-large.jpg", IMG)]),
    ({"_type": "playlist", "entries": [IMAGE_ENTRY, VIDEO_ENTRY]}, ResultType.items_list,
     [("https://cdn.example/a-large.jpg", IMG), ("https://cdn.example/best.mp4", VIDEO)]),
])
async def test_ytdlp(extracts, info, result_type, expected):
    extracts(info)
    answer = await ig.IgYtDlpStrategy().run(SHARED_URL)
    assert answer.result_type == result_type
    assert summary(answer) == expected


@pytest.mark.parametrize("info", [
    DownloadError("login required"),
    None,
    {"_type": "playlist", "entries": []},
    {"_type": "playlist", "entries": [IMAGE_ENTRY, DASH_ONLY_ENTRY]},  # never an incomplete album
])
async def test_ytdlp_failure_returns_none(extracts, info):
    extracts(info)
    assert await ig.IgYtDlpStrategy().run(POST_URL) is None


def test_ytdlp_never_gets_the_account():
    assert not {"cookiefile", "cookiesfrombrowser", "username", "usenetrc"} & set(ig.IgYtDlpStrategy.YDL_OPTS)


def test_account_strategy_is_last():
    strategies = registry.items[Provider.instagram].strategies
    assert [type(s) for s in strategies].index(ig.IgMediaInfoStrategy) == len(strategies) - 1
