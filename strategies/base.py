import logging
import re
from abc import ABC, abstractmethod
from typing import Optional

from aiogram import types

from strategies.utils import (
    answer_with_url, answer_with_photo, upload_video, Answer, answer_with_album, answer_with_text, UploadError
)

from .types import FileType, FilterUrlRegex, ResultType, Provider

logger = logging.getLogger()


def get_provider_by_url(url: str) -> str:
    for provider, member in FilterUrlRegex.__members__.items():
        if re.match(member.value, url):
            return provider


def pick_item(answer: Answer, number: int) -> Answer | None:
    """Narrow an answer to its `number`-th item (from 1), or None if there is no such item."""
    if number > len(answer.links):
        return None
    if answer.result_type != ResultType.items_list:
        return answer
    link = answer.links[number - 1]
    result_type = ResultType.video_url if link.filetype == FileType.video else ResultType.image_url
    return Answer([link], result_type=result_type)


class AbstractStrategy(ABC):
    @abstractmethod
    async def run(self, url: str) -> Answer | None:
        pass


class RegistryItem:
    strategies: list[AbstractStrategy]
    extract_id: callable
    preprocess_url: Optional[callable]

    def __init__(
        self, strategies: list[AbstractStrategy], extract_id: callable, preprocess_url: Optional[callable] = None
    ) -> None:
        assert strategies is not None
        assert extract_id

        self.strategies = strategies
        self.extract_id = extract_id
        self.preprocess_url = preprocess_url


class Registry:
    items: dict[Provider, RegistryItem]

    def __init__(self, items: dict[Provider, RegistryItem]):
        self.items = items

    async def run(
        self, provider: Provider, message: types.Message, url: str, item_number: int | None = None
    ) -> None:
        registry_item = self.items[provider]

        try:
            _id = registry_item.extract_id(url)
        except (AttributeError, ValueError):
            logger.info(f"[{provider}] got url '{url}', could not extract id")
            _id = url

        if registry_item.preprocess_url:
            logger.info(f"[{provider}][{_id}] preprocessing url '{url}'")
            url = await registry_item.preprocess_url(url)
            logger.info(f"[{provider}][{_id}] preprocessed url '{url}'")

        result = None
        for strategy in registry_item.strategies:
            logger.info(f"[{_id}] Running with {strategy.__class__.__name__}")
            try:
                result = await strategy.run(url)
            except Exception as e:
                # A strategy raising must not abort the whole chain - the
                # remaining strategies are fallbacks that exist for exactly this.
                logger.error(f"[{_id}] {strategy.__class__.__name__} raised {type(e).__name__}: {e}")
                result = None
            if result:
                logger.info(f"[{_id}] got result url: {result.links}")
                if item_number is not None:
                    count = len(result.links)
                    result = pick_item(result, item_number)
                    if not result:
                        # Don't try the other strategies: they would find the
                        # same post, at the cost of their rate limits.
                        logger.info(f"[{_id}] no item {item_number}, the post has {count}")
                        await message.answer(
                            f"There is no item {item_number}: media items in this post: {count}.",
                            reply_to_message_id=message.message_id,
                        )
                        return
                if result.result_type == ResultType.video_url:
                    try:
                        logger.info(f"[{_id}] trying to upload result")
                        uploaded = await upload_video(result.links[0].url, message)
                        if uploaded:
                            logger.info(f"[{_id}] successfully uploaded result, exiting")
                            return
                        continue
                    except Exception as e:
                        logger.error(f'[{_id}] {str(e)}')
                        await answer_with_url(result.links[0].url, message)
                        return

                elif result.result_type == ResultType.image_url:
                    logger.info(f"[{_id}] trying to upload photo")
                    link = result.links[0]
                    if await answer_with_photo(link.url, message, link.filename):
                        logger.info(f"[{_id}] successfully uploaded photo, exiting")
                        return
                    continue

                elif result.result_type == ResultType.url:
                    logger.info(f"[{_id}] trying to upload result")
                    await answer_with_url(result.links[0].url, message)
                    return

                elif result.result_type == ResultType.text:
                    logger.info(f"[{_id}] sending text answer")
                    await answer_with_text(result, message)
                    return

                elif result.result_type == ResultType.items_list:
                    logger.info(f"[{_id}] trying to upload album")
                    try:
                        await answer_with_album(result, message)
                    except UploadError:
                        continue
                    return

        if result:
            await answer_with_url(result.links[0].url, message)
        logger.info(f"[{_id}] No strategies left, exiting")
