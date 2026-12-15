"""IgMediaInfoStrategy: the api/v1/media/{id}/info/ REST path.

_answer_from_media_info is pure (media-info item dict -> Answer) and tested
directly; _load_post is tested with _fetch_media_info patched so no network or
real session is touched. The JSON shapes mirror what Instagram actually returns
(media_type 1=image, 2=video, 8=carousel; highest-res item first).
"""
import logging

import pytest

from strategies import ig
from strategies.ig import IgMediaInfoStrategy, _answer_from_media_info
from strategies.types import FileType, ResultType

POST_URL = "https://www.instagram.com/p/C0dE/"
SHORTCODE = "C0dE"


def img_node(*urls):
    # candidates are ordered highest-resolution first; only [0] is used
    return {"media_type": 1, "image_versions2": {"candidates": [{"url": u} for u in urls]}}


def video_node(*urls):
    return {
        "media_type": 2,
        "video_versions": [{"url": u} for u in urls],
        "image_versions2": {"candidates": [{"url": "https://cdn.example/thumb.jpg"}]},
    }


def test_single_image():
    answer = _answer_from_media_info(
        img_node("https://cdn.example/full.jpg", "https://cdn.example/small.jpg"), SHORTCODE
    )
    assert answer.result_type == ResultType.image_url
    assert answer.links[0].url == "https://cdn.example/full.jpg"  # candidates[0]
    assert answer.links[0].filetype == FileType.img
    assert answer.links[0].filename == "C0dE.jpg"


def test_video():
    answer = _answer_from_media_info(
        video_node("https://cdn.example/hi.mp4", "https://cdn.example/lo.mp4"), SHORTCODE
    )
    assert answer.result_type == ResultType.video_url
    assert answer.links[0].url == "https://cdn.example/hi.mp4"  # video_versions[0]
    assert answer.links[0].filetype == FileType.video
    assert answer.links[0].filename == "C0dE.mp4"


def test_carousel_mixed():
    item = {
        "media_type": 8,
        "carousel_media": [
            img_node("https://cdn.example/a.jpg"),
            video_node("https://cdn.example/b.mp4"),
        ],
    }
    answer = _answer_from_media_info(item, SHORTCODE)
    assert answer.result_type == ResultType.items_list
    assert [(l.url, l.filetype, l.filename) for l in answer.links] == [
        ("https://cdn.example/a.jpg", FileType.img, "C0dE_0.jpg"),
        ("https://cdn.example/b.mp4", FileType.video, "C0dE_1.mp4"),
    ]


def test_video_without_versions_returns_none(caplog):
    with caplog.at_level(logging.INFO):
        assert _answer_from_media_info({"media_type": 2, "video_versions": []}, SHORTCODE) is None
    assert "has no video_versions" in caplog.text


def test_unhandled_media_type_returns_none(caplog):
    with caplog.at_level(logging.INFO):
        assert _answer_from_media_info({"media_type": 99}, SHORTCODE) is None
    assert "unhandled media_type" in caplog.text


def test_empty_carousel_returns_none():
    assert _answer_from_media_info({"media_type": 8, "carousel_media": []}, SHORTCODE) is None


@pytest.fixture
def no_session(monkeypatch, tmp_path):
    # point SESSION_FILE at a missing file so no real session is loaded
    monkeypatch.setattr("strategies.ig.SESSION_FILE", str(tmp_path / "missing.session"))


async def test_load_post_success(no_session, monkeypatch):
    monkeypatch.setattr(ig, "_fetch_media_info",
                        lambda session, media_id: {"items": [img_node("https://cdn.example/p.jpg")]})

    answer = await IgMediaInfoStrategy().run(POST_URL)

    assert answer.result_type == ResultType.image_url
    assert answer.links[0].url == "https://cdn.example/p.jpg"


async def test_load_post_bad_response_returns_none(no_session, monkeypatch):
    monkeypatch.setattr(ig, "_fetch_media_info", lambda session, media_id: None)
    assert await IgMediaInfoStrategy().run(POST_URL) is None


async def test_load_post_no_items_returns_none(no_session, monkeypatch, caplog):
    monkeypatch.setattr(ig, "_fetch_media_info", lambda session, media_id: {"items": []})
    with caplog.at_level(logging.INFO):
        assert await IgMediaInfoStrategy().run(POST_URL) is None
    assert "no items" in caplog.text


async def test_load_post_swallows_exceptions(no_session, monkeypatch, caplog):
    def boom(session, media_id):
        raise RuntimeError("network down")

    monkeypatch.setattr(ig, "_fetch_media_info", boom)
    with caplog.at_level(logging.ERROR):
        assert await IgMediaInfoStrategy().run(POST_URL) is None
    assert "ig media-info failed (RuntimeError" in caplog.text


class _FakeResp:
    def __init__(self, status, content_type, payload=None):
        self.status_code = status
        self.headers = {"Content-Type": content_type}
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self._payload


class _FakeSession:
    def __init__(self, resp):
        self.resp = resp
        self.headers = None

    def get(self, url, headers=None, **kwargs):
        self.headers = headers
        return self.resp


def test_fetch_media_info_sends_sec_fetch_headers():
    # Without Sec-Fetch-Site: same-origin IG serves the HTML app shell instead
    # of JSON (seen 2026-12-11), so the header must go out on every request.
    session = _FakeSession(_FakeResp(200, "application/json; charset=utf-8", {"items": []}))
    assert ig._fetch_media_info(session, 123) == {"items": []}
    assert session.headers["Sec-Fetch-Site"] == "same-origin"


def test_fetch_media_info_html_shell_returns_none(caplog):
    session = _FakeSession(_FakeResp(200, 'text/html; charset="utf-8"'))
    with caplog.at_level(logging.ERROR):
        assert ig._fetch_media_info(session, 123) is None
    assert "non-JSON response" in caplog.text
