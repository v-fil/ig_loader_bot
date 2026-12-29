"""Phase 1: Threads pure parsing functions with synthetic data."""
import json

import pytest

from strategies.threads import _format_text, _parse_post, _parse_threads_url, _unroll


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://www.threads.net/t/Abc-123", ("Abc-123", None)),
        ("https://threads.com/t/Abc-123/", ("Abc-123", None)),
        ("https://www.threads.com/@my.user-name/post/Xyz_9", ("Xyz_9", "my.user-name")),
        ("  https://www.threads.net/@u/post/C1/  ", ("C1", "u")),
    ],
)
def test_parse_threads_url(url, expected):
    assert _parse_threads_url(url) == expected


def test_parse_threads_url_invalid():
    with pytest.raises(ValueError):
        _parse_threads_url("https://www.threads.net/@user")


# --- synthetic post builders -------------------------------------------------

def make_post(user="op", code="CODE", pk="1", taken_at=100, text="hi",
              images=None, carousel=None):
    post = {
        "pk": pk,
        "id": f"{pk}_{user}",
        "code": code,
        "taken_at": taken_at,
        "user": {"username": user},
        "caption": {"text": text} if text is not None else None,
    }
    if carousel is not None:
        post["carousel_media"] = [
            {"image_versions2": {"candidates": [{"url": u}, {"url": u + "_small"}]}}
            for u in carousel
        ]
    elif images is not None:
        post["image_versions2"] = {"candidates": [{"url": u} for u in images]}
    return post


def make_html(target, before=(), after=(), related=()):
    """A post page: every query result is its own script block, like on threads.com."""
    def ref(key, posts):
        edges = [{"node": p} for p in posts]
        return {"media": {"id": target["id"], "text_post_app_info": {key: {"posts": {"edges": edges}}}}}

    blobs = [
        {"relatedPosts": {"threads": [{"thread_items": [{"post": p}]} for p in related]}},
        ref("containing_thread", before),
        ref("self_thread", after),
        {"media": target},
    ]
    return "<html><body>" + "".join(
        f'<script type="application/json" data-content-len="1" data-sjs>'
        f"{json.dumps({'require': [{'data': b}]})}</script>"
        for b in blobs
    ) + "</body></html>"


# --- _parse_post --------------------------------------------------------------

def test_parse_post_single_image_takes_first_candidate():
    parsed = _parse_post(make_post(images=["full.jpg", "thumb.jpg"]))
    assert parsed["image_urls"] == ["full.jpg"]


def test_parse_post_carousel_takes_first_candidate_of_each():
    parsed = _parse_post(make_post(carousel=["a.jpg", "b.jpg", "c.jpg"]))
    assert parsed["image_urls"] == ["a.jpg", "b.jpg", "c.jpg"]


def test_parse_post_no_media_and_no_caption():
    parsed = _parse_post(make_post(text=None))
    assert parsed["text"] is None
    assert parsed["image_urls"] == []


def test_parse_post_empty_candidates():
    parsed = _parse_post(make_post(images=[]))
    assert parsed["image_urls"] == []


def test_parse_post_pk_falls_back_to_id():
    item = make_post()
    item["pk"] = None
    item["id"] = "fallback-id"
    assert _parse_post(item)["pk"] == "fallback-id"


@pytest.mark.parametrize("item", [None, "string", 42])
def test_parse_post_garbage_returns_none(item):
    assert _parse_post(item) is None


# --- _unroll ------------------------------------------------------------------

def codes(html, url_code):
    return [p["code"] for p in _unroll(html, url_code=url_code)]


def test_unroll_collects_the_authors_thread_around_the_post():
    a, b, c, d = (make_post(code=f"C{i}", pk=str(i), taken_at=i * 100) for i in range(1, 5))
    html = make_html(b, before=[a], after=[d, c, c])
    assert codes(html, "C2") == ["C1", "C2", "C3", "C4"]


def test_unroll_reply_excludes_the_post_it_answers():
    root = make_post(user="op", code="ROOT", pk="1", taken_at=100)
    other = make_post(user="rando", code="R1", pk="2", taken_at=200)
    reply = make_post(user="op", code="REPLY", pk="3", taken_at=300)
    assert codes(make_html(reply, before=[root, other]), "REPLY") == ["REPLY"]


def test_unroll_never_returns_related_posts():
    # Regression: they are the page's only thread_items since ~2026-12, and a
    # URL without a username used to unroll to the first of them.
    target = make_post(user="alice", code="TARGET")
    stranger = make_post(user="bob", code="B1", pk="9")
    html = make_html(target, related=[stranger])
    assert codes(html, "TARGET") == ["TARGET"]
    assert codes(html, "UNKNOWN") == []


def test_unroll_empty_page():
    assert _unroll("<html><body>no data</body></html>", "X") == []


# --- _format_text ---------------------------------------------------------------

def test_format_text_single_post():
    posts = [{"username": "alice", "text": "hello world"}]
    url = "https://www.threads.net/t/C1"
    assert _format_text(posts, url) == (
        f"🧵 @alice on Threads — 1 post\n\nhello world\n\n{url}"
    )


def test_format_text_multi_post_numbers_parts_and_marks_empty():
    posts = [
        {"username": "alice", "text": "first"},
        {"username": "alice", "text": None},
    ]
    url = "https://www.threads.net/t/C1"
    text = _format_text(posts, url)
    assert text.startswith("🧵 @alice on Threads — 2 posts\n\n")
    assert "1/2\nfirst" in text
    assert "2/2\n(no text)" in text
    assert "\n\n———\n\n" in text
    assert text.endswith(f"\n\n{url}")
