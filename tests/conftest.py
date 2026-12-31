"""Shared test helpers: a fake model connection, so chats get replies without the network."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from typing import ClassVar, Literal

import pytest

from rpapp.connections import SESSION, Connection, Message, ModelError, ModelInfo, Reply, register


class FakeModel:
    """What the fake connection does; tests change it through the `fake_model` fixture."""

    def __init__(self) -> None:
        self.replies: list[Reply] = []        # given in order; then a default reply
        self.error = ''                       # if set, generate() fails with it
        self.gate: asyncio.Event | None = None  # if set, generate() waits for it (to test "Replying…")
        self.calls: list[list[Message]] = []  # the messages of each chat request
        self.continued: list[bool] = []       # for each: asked to continue the last message (prefill)
        self.memory_answers: list[str | Reply] = []  # memory calls answer these in order, then '{}' (nothing new)
        self.memory_calls: list[list[Message]] = []
        self.memory_params: list = []         # (for each: its GenerationParams, the answer's schema with them)
        self.memory_continued: list = []      # (for each: its continue_last, 'prefill' with a prefill)
        self.memory_gate: asyncio.Event | None = None
        self.memory_error = ''                # if set, memory calls fail with it
        self.memory_error_status: int | None = None
        self.memory_error_sent: tuple = ()     # (sent, upstream) with the memory error, as far as it went
        self.sessions: list[str] = []         # connections.SESSION at each call, memory calls too
        self.reformat_calls: list[list[Message]] = []
        self.reformatted: dict[str, str] = {}  # reformat calls answer these, by the text sent (else it, unchanged)
        self.reformat_error = ''              # if set, reformat calls fail with it
        self.summary_calls: list[list[Message]] = []  # summaries (compaction.py): they answer these in order,
        self.summary_continued: list[bool] = []  # (for each: asked to go on from its last message, a prefill)
        self.summary_params: list = []        # (for each: its GenerationParams)
        self.summaries: list[str | Reply] = []  # then "Summary 1", "Summary 2"... (by call); a Reply: as it is
        self.summary_error = ''               # if set, summary calls fail with it
        self.summary_gate: asyncio.Event | None = None

    async def generate(self, messages: Sequence[Message]) -> Reply:
        self.sessions.append(SESSION.get())
        if messages[0].content.startswith('You reformat roleplay texts.'):  # a reformat call (reformat.py)
            self.reformat_calls.append(list(messages))
            if self.reformat_error:
                raise ModelError(self.reformat_error)
            return Reply(text=self.reformatted.get(messages[-1].content, messages[-1].content))
        if is_summary(messages):  # a summary (compaction.py)
            self.summary_calls.append(list(messages))
            if self.summary_gate is not None:
                await self.summary_gate.wait()
            if self.summary_error:
                raise ModelError(self.summary_error)
            answer = self.summaries.pop(0) if self.summaries else f'Summary {len(self.summary_calls)}'
            return answer if isinstance(answer, Reply) else Reply(text=answer)
        if is_memory(messages):  # a memory call (memory.py)
            self.memory_calls.append(list(messages))
            if self.memory_gate is not None:
                await self.memory_gate.wait()
            if self.memory_error:
                error = ModelError(self.memory_error, self.memory_error_status)
                if self.memory_error_sent:
                    error.sent, error.upstream = self.memory_error_sent
                raise error
            answer = self.memory_answers.pop(0) if self.memory_answers else '{}'
            return answer if isinstance(answer, Reply) else Reply(text=answer)
        self.calls.append(list(messages))
        if self.gate is not None:
            await self.gate.wait()
        if self.error:
            raise ModelError(self.error)
        return self.replies.pop(0) if self.replies else Reply(text='*Seraphina smiles.* Rest now.')


FAKE = FakeModel()


def is_memory(messages) -> bool:
    """A memory request (memory.memory_request)."""
    return messages[0].content.startswith('You keep the memory of a long roleplay')


def is_summary(messages) -> bool:
    """A summary's request (compaction.summary_messages), whatever its instructions."""
    return any(m.role == 'user' and 'The exchange to summarize:' in m.content for m in messages)


@register
class FakeConnection(Connection):
    kind: Literal['fake'] = 'fake'
    display_name: ClassVar[str] = 'Fake model'
    thinks: bool = False  # (as a local model let think: thinks_first())

    def thinks_first(self) -> bool:
        return self.thinks

    def reasoning_on(self, *, background: bool = False) -> bool:
        return self.thinks

    async def stream(self, messages, params=None, *, client=None) -> AsyncIterator[str]:
        yield (await FAKE.generate(messages)).text

    async def list_models(self, *, client=None) -> list[ModelInfo]:
        return []

    async def generate(self, messages, params=None, *, client=None, continue_last=False) -> Reply:
        if is_summary(messages):
            FAKE.summary_continued.append(continue_last)
            FAKE.summary_params.append(params)
        elif is_memory(messages):
            FAKE.memory_params.append(params)
            FAKE.memory_continued.append(continue_last)
        else:
            FAKE.continued.append(continue_last)
        return await FAKE.generate(messages)


@pytest.fixture
def memory_reads_everything(monkeypatch):
    """As if the prompt were about to drop every message, so that the memory reads them all after each reply (it
    reads those the prompt will drop soon: a test's big context keeps them all in). Not the last reply, while it
    can still change, nor a chat that has only its greeting (opened: nothing to read yet)."""
    from rpapp import memory
    from rpapp.replies import Replies

    def to_remember(self, conversation):
        messages = conversation.messages
        until = len(messages) - 1 if conversation.can_change_reply else len(messages)
        everything = len(messages) if len(messages) > 1 else 0
        return memory.to_read(messages, self.conversations.memories.get(conversation.id), wanted=everything,
                              limit=everything, until=until)
    monkeypatch.setattr(Replies, 'to_remember', to_remember)


@pytest.fixture
def fake_model() -> FakeModel:
    FAKE.__init__()
    yield FAKE
    for gate in (FAKE.gate, FAKE.memory_gate, FAKE.summary_gate):
        if gate is not None:
            gate.set()  # let a waiting reply finish


@pytest.fixture(autouse=True)
def never_public(monkeypatch):
    """No test ever publishes to a public relay: card sharing's PUBLIC_PUBLISHING (True in the releases) is off
    for them all, so that a public relay's deliveries are only "held". Those that try the public path give
    their Sharing its own (public_publishing=True), with relays on 127.0.0.1."""
    try:
        from rpapp.publishing import service, sharing
    except ImportError:  # (without card sharing's libraries: nothing publishes)
        return
    monkeypatch.setattr(service, 'PUBLIC_PUBLISHING', False)
    monkeypatch.setattr(sharing, 'PUBLIC_PUBLISHING', False)


@pytest.fixture(autouse=True)
def no_model_list_on_open(monkeypatch):
    """An OpenRouter connection's settings look its model up in OpenRouter's model list (opened, and as it's typed):
    not in tests (no network). Those that test it turn it back on, with list_models() their own."""
    from rpapp.ui import connection_editors
    monkeypatch.setattr(connection_editors, 'CHECK_MODEL_LIST', False)


@pytest.fixture(autouse=True)
def stop_right_away(monkeypatch):
    """A press on Stop right after a reply starts doesn't count in the app (chat_page.SEND_GUARD: a second press by
    mistake): in tests, it does, as they press at once. Those that test it set it back."""
    from rpapp.ui import chat_page
    monkeypatch.setattr(chat_page, 'SEND_GUARD', 0.0)


@pytest.fixture(autouse=True)
def nicegui_stopped():
    """A test failing inside user_simulation leaves NiceGUI started (its shutdown doesn't run): every later test
    building the app would fail too, with "Unable to register another startup handler. NiceGUI has already been
    started". Stopped after each test, a failure stays one failure."""
    yield
    import nicegui
    from nicegui.app.app import State
    if nicegui.app.is_started:
        try:
            asyncio.run(nicegui.app.stop())  # (its shutdown handlers: the app's background jobs, llama.cpp's servers)
        except Exception:
            pass
        if nicegui.app.is_started:
            nicegui.app._state = State.STOPPED
