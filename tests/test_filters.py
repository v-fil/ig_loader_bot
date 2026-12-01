"""Phase 1: filters.url_regex and UrlFilter."""
import time
from types import SimpleNamespace

import pytest

from filters import UrlFilter, find_urls


def test_no_urls():
    assert find_urls("just some words, no links here.") == []


def test_single_url():
    assert find_urls("go to https://example.com/watch?v=1 now") == [
        "https://example.com/watch?v=1"
    ]


def test_multiple_urls():
    text = "first https://a.example/one then https://b.example/two ok"
    assert find_urls(text) == ["https://a.example/one", "https://b.example/two"]


def test_url_in_parens():
    assert find_urls("(see: https://example.com/path)") == ["https://example.com/path"]


def test_bare_domain_without_scheme():
    assert find_urls("see example.com/page ok") == ["example.com/page"]
    assert find_urls("see www.example.com ok") == ["www.example.com"]


async def test_url_filter_matches():
    assert await UrlFilter()(SimpleNamespace(text="https://example.com/x")) is True


async def test_url_filter_no_url():
    assert await UrlFilter()(SimpleNamespace(text="no links")) is False


async def test_url_filter_text_is_none():
    # e.g. photo/sticker messages have text=None
    assert await UrlFilter()(SimpleNamespace(text=None)) is False


def test_url_in_parens_is_kept_whole():
    # A URL whose own parens are balanced keeps them; the closing paren of an
    # enclosing "(see: ...)" is still left out (covered by test_url_in_parens).
    assert find_urls("see https://en.wikipedia.org/wiki/Foo_(bar) end") == [
        "https://en.wikipedia.org/wiki/Foo_(bar)"
    ]


@pytest.mark.parametrize(
    "text",
    [
        "https://" + "." * 60,
        "www." + ".,;:!?" * 60,
        "example.com/" + "'\"" * 60,
        "https://example.com/" + "(" * 60,
    ],
)
def test_pathological_input_is_linear(text):
    """Regression: url_regex used to backtrack exponentially and wedge the bot.

    A prefix the regex matches followed by a run of characters it can never
    finish on (trailing punctuation, unbalanced parens) used to cost ~4x per
    extra character - a ~40 char run never returned, pinning the event loop at
    100% CPU so no update was handled at all. UrlFilter runs this on every
    message, so anyone could stop the bot with one of these.
    """
    start = time.monotonic()
    find_urls(text)
    assert time.monotonic() - start < 1.0
