import re

from aiogram.filters import Filter
from aiogram.types import Message

# Matches a URL: a scheme/host prefix, then the body, then a final character that
# may not be trailing punctuation (so "(see https://x/y)" does not swallow the ")").
#
# Every quantifier here must stay UNAMBIGUOUS. The previous version repeated an
# alternation that itself contained `+` (`(?:[^\s()<>]+|\(...\)+)+`), so a string
# the regex ultimately could not match - "https://" followed by a run of
# punctuation - backtracked exponentially, ~4x per extra character. A ~40 char
# run never finishes: it pinned the event loop at 100% CPU and the bot stopped
# handling any updates at all. Here each branch starts with a distinct character
# ("(" only ever enters the paren branch), so there is exactly one way to match
# and backtracking stays linear.
url_regex = (r"(?i)\b((?:https?://|www\d{0,3}[.]|[a-z0-9.\-]+[.][a-z]{2,4}/)"
             r"(?:[^\s()<>]|\([^\s()<>]*\))*"
             r"(?:\([^\s()<>]*\)|[^\s`!()\[\]{};:'\".,<>?«»“”‘’]))")


def find_urls(text: str) -> list[str]:
    """Every URL in `text`, in order."""
    return re.findall(url_regex, text)


class UrlFilter(Filter):
    async def __call__(self, message: Message) -> bool:
        return bool(message.text and find_urls(message.text))
