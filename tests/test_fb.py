"""Facebook via yt-dlp: result mapping and format choice (no network)."""
import pytest
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError, YoutubeDLError

from strategies import fb
from strategies.types import FileType, ResultType

URL = "https://www.facebook.com/reel/123"

# Shape of what yt-dlp returned for a real reel on 2026-12-15: progressive
# files have no codec info, DASH streams are video-only / audio-only.
HD = {"format_id": "hd", "url": "https://cdn.example/hd.mp4", "ext": "mp4", "quality": -2}
SD = {"format_id": "sd", "url": "https://cdn.example/sd.mp4", "ext": "mp4", "quality": -3}
DASH_VIDEO = {"format_id": "1v", "url": "https://cdn.example/v.mp4", "ext": "mp4",
              "vcodec": "av01", "acodec": "none", "height": 1920, "width": 1080}
DASH_AUDIO = {"format_id": "1a", "url": "https://cdn.example/a.m4a", "ext": "m4a",
              "vcodec": "none", "acodec": "mp4a.40.5"}


@pytest.fixture
def extracts(monkeypatch):
    """Make yt-dlp's extraction return the given info (or raise it)."""
    def install(result):
        def extract_info(self, url, download=True):
            assert download is False
            if isinstance(result, Exception):
                raise result
            return result
        monkeypatch.setattr(YoutubeDL, "extract_info", extract_info)
    return install


async def test_single_video(extracts):
    extracts({"id": "123", "url": HD["url"]})
    answer = await fb.YtDlpStrategy().run(URL)

    assert answer.result_type == ResultType.video_url
    assert [(link.url, link.filetype) for link in answer.links] == [(HD["url"], FileType.video)]


async def test_several_videos_become_album(extracts):
    extracts({"_type": "playlist", "entries": [
        {"id": "1", "url": HD["url"]}, None, {"id": "2", "url": SD["url"]},
    ]})
    answer = await fb.YtDlpStrategy().run(URL)

    assert answer.result_type == ResultType.items_list
    assert [link.filename for link in answer.links] == ["fb_1.mp4", "fb_2.mp4"]


@pytest.mark.parametrize("result", [
    DownloadError("login required"),
    None,
    {"id": "123"},
    {"_type": "playlist", "entries": []},
])
async def test_no_result_returns_none(extracts, result):
    extracts(result)
    assert await fb.YtDlpStrategy().run(URL) is None


def select(formats):
    """Run yt-dlp's real format selection with our options."""
    with YoutubeDL(fb.YDL_OPTS) as ydl:
        return ydl.process_ie_result(
            {"id": "123", "title": "t", "extractor": "facebook", "webpage_url": URL,
             "formats": [dict(f) for f in formats]},
            download=False,
        )["url"]


def test_prefers_hd_progressive_over_dash():
    assert select([DASH_AUDIO, SD, HD, DASH_VIDEO]) == HD["url"]


def test_falls_back_to_sd():
    assert select([DASH_AUDIO, SD, DASH_VIDEO]) == SD["url"]


def test_never_picks_silent_dash_stream():
    with pytest.raises(YoutubeDLError, match="Requested format is not available"):
        select([DASH_AUDIO, DASH_VIDEO])
