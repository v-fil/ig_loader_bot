"""/single <url> <number>: argument parsing, handler routing and item selection."""
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot
from aiogram.types import Chat, Message, Update, User

import main
import strategies.base as base
from strategies.base import AbstractStrategy, Registry, RegistryItem
from strategies.types import FileType, Provider, ResultType
from strategies.utils import Answer, Link

URL = "https://www.instagram.com/p/ABC/?img_index=1"
IMG = Link("https://cdn.example/1.jpg", FileType.img, "1.jpg")
VIDEO = Link("https://cdn.example/2.mp4", FileType.video, "2.mp4")


@pytest.mark.parametrize(
    "args, expected",
    [
        (f"{URL} 3", (URL, 3)),
        (f"  {URL}\n12 ", (URL, 12)),
        (None, None),
        (URL, None),
        ("3", None),
        (f"{URL} 0", None),
        (f"{URL} -1", None),
        (f"{URL} two", None),
        (f"{URL} 1 2", None),
        ("https://example.com/x 1", None),
    ],
)
def test_parse_single_args(args, expected):
    assert main.parse_single_args(args) == expected


async def feed(monkeypatch, text: str) -> tuple[AsyncMock, AsyncMock]:
    """Send `text` through the real dispatcher; returns (registry.run, bot call) mocks."""
    run, call = AsyncMock(), AsyncMock()
    monkeypatch.setattr(main.registry, "run", run)
    monkeypatch.setattr(Bot, "__call__", call)
    message = Message(
        message_id=7,
        date=datetime.now(),
        chat=Chat(id=1, type="private"),
        from_user=User(id=1, is_bot=False, first_name="u"),
        text=text,
    )
    await main.dp.feed_update(Bot("1:token"), Update(update_id=1, message=message))
    return run, call


async def test_command_loads_only_the_requested_item(monkeypatch):
    run, _ = await feed(monkeypatch, f"/single {URL} 2")
    run.assert_awaited_once()
    assert run.await_args.kwargs["url"] == URL
    assert run.await_args.kwargs["item_number"] == 2


async def test_plain_link_still_loads_everything(monkeypatch):
    run, _ = await feed(monkeypatch, URL)
    run.assert_awaited_once()
    assert run.await_args.kwargs["item_number"] is None


async def test_bad_arguments_reply_with_usage(monkeypatch):
    run, call = await feed(monkeypatch, f"/single {URL}")
    run.assert_not_awaited()
    assert call.await_args.args[0].text == main.SINGLE_USAGE


class Stub(AbstractStrategy):
    def __init__(self, answer):
        self.answer = answer
        self.calls = 0

    async def run(self, url):
        self.calls += 1
        return self.answer


@pytest.fixture
def helpers(monkeypatch):
    mocks = {}
    for name in ("upload_video", "answer_with_url", "answer_with_photo", "answer_with_album", "answer_with_text"):
        mocks[name] = AsyncMock(return_value=True)
        monkeypatch.setattr(base, name, mocks[name])
    return mocks


async def run_registry(item_number: int, *answers: Answer | None) -> tuple[AsyncMock, list[Stub]]:
    stubs = [Stub(a) for a in answers]
    registry = Registry({Provider.instagram: RegistryItem(strategies=stubs, extract_id=lambda url: "id")})
    message = AsyncMock()
    await registry.run(Provider.instagram, message, URL, item_number=item_number)
    return message, stubs


def album() -> Answer:
    return Answer([IMG, VIDEO], result_type=ResultType.items_list, text="caption")


async def test_picks_image(helpers):
    message, _ = await run_registry(1, album())
    helpers["answer_with_photo"].assert_awaited_once_with(IMG.url, message, IMG.filename)
    helpers["answer_with_album"].assert_not_awaited()


async def test_picks_video(helpers):
    message, _ = await run_registry(2, album())
    helpers["upload_video"].assert_awaited_once_with(VIDEO.url, message)
    helpers["answer_with_album"].assert_not_awaited()


async def test_failed_upload_picks_the_same_item_from_the_next_strategy(helpers):
    helpers["answer_with_photo"].side_effect = [False, True]
    await run_registry(1, album(), album())
    assert [c.args[0] for c in helpers["answer_with_photo"].await_args_list] == [IMG.url, IMG.url]


async def test_item_one_of_a_single_media_post(helpers):
    # TikTok and others return a Link without a file type
    message, _ = await run_registry(1, Answer([Link("https://cdn.example/v")]))
    helpers["upload_video"].assert_awaited_once_with("https://cdn.example/v", message)


@pytest.mark.parametrize(
    "answer, count", [(album(), 2), (Answer(result_type=ResultType.text, text="only text"), 0)]
)
async def test_number_out_of_range_is_reported(helpers, answer, count):
    message, stubs = await run_registry(3, answer, album())
    message.answer.assert_awaited_once()
    assert message.answer.await_args.args[0].endswith(f": {count}.")
    assert stubs[1].calls == 0
    for mock in helpers.values():
        mock.assert_not_awaited()
