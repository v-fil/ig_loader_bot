import asyncio
import logging
import re
import sys
from os import getcwd, getenv
from os.path import join

from aiogram import Bot, Dispatcher
from aiogram.types import Message
from aiogram.filters.command import Command, CommandObject
import newrelic.agent
import sentry_sdk

from filters import UrlFilter, find_urls
from strategies import Provider, get_provider_by_url, registry
from strategies.ig import check_session

logger = logging.getLogger(__name__)

TOKEN = getenv("BOT_TOKEN")
DEBUG = getenv("DEBUG", "").lower() in ("1", "true", "yes")
SENTRY_DSN = getenv("SENTRY_DSN")


dp = Dispatcher()


SINGLE_USAGE = (
    'Usage: /single <link> <number>\n'
    'Sends only that item of a carousel, counting from 1.'
)


def parse_single_args(args: str | None) -> tuple[str, int] | None:
    """(url, item number) from the /single arguments, or None if they are malformed."""
    match args.split() if args else []:
        case [url, number] if get_provider_by_url(url) and number.isdecimal() and int(number) > 0:
            return url, int(number)
    return None


# Must stay above `handler`: aiogram runs the first match, and a /single message
# contains a URL, so UrlFilter would take it and send the whole carousel.
@dp.message(Command('single'))
@newrelic.agent.background_task()
async def single(message: Message, command: CommandObject) -> None:
    parsed = parse_single_args(command.args)
    if not parsed:
        await message.answer(SINGLE_USAGE, reply_to_message_id=message.message_id)
        return
    url, number = parsed
    await load_urls(message, [url], item_number=number)


@dp.message(UrlFilter())
@newrelic.agent.background_task()
async def handler(message: Message) -> None:
    await load_urls(message, find_urls(message.text))


async def load_urls(message: Message, urls: list[str], item_number: int | None = None) -> None:
    if message.reply_to_message:
        message = message.reply_to_message

    coroutines = []
    for url in urls:
        if provider_name := get_provider_by_url(url):
            coroutines.append(
                registry.run(
                    provider=getattr(Provider, provider_name),
                    message=message,
                    url=url,
                    item_number=item_number,
                )
            )
    if not coroutines:
        return
    try:
        # 2 minutes should be enough even for IG on raspberry
        async with asyncio.timeout(120):
            await asyncio.gather(*coroutines)
    except TimeoutError:
        logger.error(f"Timeout (120s) processing URLs: {urls}")


@dp.message(Command('ping'))
async def ping(message: Message) -> None:
    await message.answer('pong', reply_to_message_id=message.message_id)


NAGGING_TEXT = '@ig_reveal_bot робити щось будеш?'
NAGGING_REPLY = 'Та роблю, роблю, чекай'


@dp.message(lambda message: (message.text or '').strip().casefold() == NAGGING_TEXT.casefold())
async def nagging(message: Message) -> None:
    await message.answer(NAGGING_REPLY, reply_to_message_id=message.message_id)


async def main() -> None:
    bot = Bot(TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stdout)
    logger.info(f'Launching with DEBUG mode: {"on" if DEBUG else "off"}')

    if not TOKEN:
        sys.exit("BOT_TOKEN environment variable is required")

    if not DEBUG:
        newrelic.agent.initialize(join(getcwd(), 'newrelic.ini'), environment='production')
        sentry_sdk.init(
            dsn=SENTRY_DSN,
            # Set traces_sample_rate to 1.0 to capture 100%
            # of transactions for tracing.
            traces_sample_rate=1.0,
            _experiments={
                # Set continuous_profiling_auto_start to True
                # to automatically start the profiler when
                # possible.
                "continuous_profiling_auto_start": True,
            },
        )

    check_session()

    logger.info('Initialization complete.')

    asyncio.run(main())
