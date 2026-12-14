from types import SimpleNamespace

from telegram import InlineKeyboardButton

import utils


class FakeQuery:
    def __init__(self, error: str | None = None):
        self.edits = []
        self.error = error
        self.message = SimpleNamespace(chat_id=123)

    async def edit_message_text(self, text, reply_markup=None):
        if self.error:
            raise Exception(self.error)
        self.edits.append((text, reply_markup))


class FakeBot:
    def __init__(self):
        self.messages = []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.messages.append((chat_id, text, reply_markup))


class FakeContext:
    def __init__(self):
        self.bot = FakeBot()


def test_kb_builds_inline_keyboard():
    markup = utils.kb([InlineKeyboardButton("A", callback_data="a")])

    assert markup.inline_keyboard[0][0].callback_data == "a"


def test_hp_prefixes_home_path():
    assert utils.hp("Услуги", "Текст") == "🏠 → Услуги\n\nТекст"


def test_split_text_keeps_short_text_whole():
    assert utils.split_text("короткий текст", limit=100) == ["короткий текст"]


def test_split_text_prefers_paragraph_break():
    parts = utils.split_text("aaaa\n\nbbbb\n\ncccc", limit=10)

    assert parts[0] == "aaaa"
    assert parts[1] == "bbbb\n\ncccc"


def test_split_text_hard_splits_without_breaks():
    parts = utils.split_text("a" * 25, limit=10)

    assert parts == ["a" * 10, "a" * 10, "a" * 5]


def test_safe_edit_ignores_not_modified():
    query = FakeQuery(error="Message is not modified")

    asyncio_run(utils.safe_edit(query, FakeContext(), "текст"))

    assert query.edits == []


def test_safe_edit_ignores_rate_limit():
    query = FakeQuery(error="Too Many Requests: retry after 5")

    asyncio_run(utils.safe_edit(query, FakeContext(), "текст"))

    assert query.edits == []


def test_safe_edit_sends_long_text_in_parts():
    query = FakeQuery()
    context = FakeContext()
    text = "a" * 5000

    asyncio_run(utils.safe_edit(query, context, text, reply_markup="markup"))

    assert len(query.edits) == 1
    assert len(context.bot.messages) >= 2
    assert context.bot.messages[-1][2] == "markup"


def asyncio_run(coro):
    import asyncio

    return asyncio.run(coro)
