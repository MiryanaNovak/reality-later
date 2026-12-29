"""Getting the AI's reply to your messages.

When you send a message, the chat page asks Replies to start one. It runs in
the background, one at a time per conversation, so it carries on if you leave
the page or your phone drops the connection: the reply is saved to the
conversation either way, and the chat page shows it when you're back.

    1. build the prompt (prompts.py) and save it under the id of the message replied to
    2. send it to the chat's connection: its own, its character's, or Settings' (chat_setup.py)
    3. add the reply to the conversation, and save its details (model, tokens, cost,
       thinking) in data/conversations/replies/<conversation id>/<reply id>.json

Another version of the last reply works the same way, from the same point in
the chat: the new text is added to the reply's versions (see conversations.py)
and its details to the same file, one entry per version.

Extending the last reply makes a version too: the version shown, plus what the
model adds to it (see extended()). The connection says how it's asked for: a
hidden instruction, or prefill (see prompts.py). Its prompt is saved with its
details, since it isn't the one sent after your message.

The prompt's prefill (presets.py), when it has one, is the start of the model's
message, sent last: the model's answer is only what it adds. That's the reply,
or the prefill and then what it adds, as written, if the prompt keeps it. Not
sent to extend a reply by prefill: the reply is the start of the message then.

Continuing the scene: the AI writes its next message without one from you, with
a hidden instruction in your place (see prompts.py). Its prompt is saved with its
details too. Another version of such a message is asked for the same way: a
message of the AI right after another one (or first in the chat, if it isn't the
character's first message) can only have been written like that. When your
message is the last one, continuing the scene is simply replying to it.

Stopping cancels the request: providers that support it stop generating (and
charging) too, since the reply is streamed underneath.

The memory (see memory.py) is written by background jobs of its own, after a
reply once the prompt will soon drop messages it hasn't read, and when a chat is
opened (to catch up). A reply that can't hold the messages the running update is
reading waits for it ("Finishing the memory…"): never out of both. They don't hold the chat up: a reply can be
written meanwhile. One memory job at a time per conversation; asked for again
while one runs, it looks again once done.

Summaries (compaction.py, with Settings › Compaction on) are written apart from
those, quietly: after each reply, and when a chat is opened, those of the
exchanges the prompt will want, oldest first (compact_soon()). And as a reply is
asked for (a message of yours, the scene continued): those the prompt will want
once it's there, written meanwhile, unless their connection and the reply's would
wait on each other (connections.wait_on_each_other(): local models, say). Ready
early, a summary waits until its exchange is old enough (the reply failed, say).
A reply never waits for them: an exchange without its summary yet is sent in full.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field, model_validator

from .chat_setup import ChatSetup, chat_setup, missing_connection
from .compaction import CONTEXT as SUMMARY_CONTEXT
from .compaction import (
    Exchange,
    StoryItem,
    Summaries,
    Summary,
    SummaryPart,
    SummaryRequest,
    exchanges,
    pieces,
    read_as,
    story,
    summarize,
)
from .conditions import Facts
from .connections import (
    SESSION,
    Connection,
    GenerationParams,
    ModelError,
    Reply,
    UpstreamBody,
    Usage,
    session_for,
    wait_on_each_other,
)
from .conversations import ChatMessage, Conversation, ConversationStore
from .descriptions import without_pictures
from .lore import Meaning, activate
from .lorebooks import LoreBook
from .days import days_of
from .fields import StateField, fields_of, last_status, starts
from .memory import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_TEMPERATURE,
    MemoryCallError,
    MemoryChanges,
    MemoryConflict,
    MemoryRequest,
    MemoryState,
    MemoryStep,
    Pause,
    changes_from,
    memory_request,
    read_answer,
    to_read,
)
from .presets import PromptPreset, chat_preset
from .profiles import ProfileStore
from .prompts import (
    DEFAULT_CONTEXT,
    MARGIN,
    ExtendMethod,
    Prompt,
    PromptReport,
    build_prompt,
    lore_books_for,
)
from .settings import Settings, SettingsStore
from .storage import JsonStore, StoredModel
from .tokens import estimate

if TYPE_CHECKING:
    from .characters import Character
    from .personas import Persona
    from .vectors import Vectorizer

log = logging.getLogger(__name__)

SUMMARY_ROUNDS = 20  # rounds of summaries in a row at most (each wants older ones, as long as they're shorter than
#                      reckoned: in an existing chat, when compaction is turned on)


class ReplyError(Exception):
    """No reply: the message says why, for the chat page."""


class ReplyDetails(BaseModel):
    """What there is to know about one AI reply, beyond its text."""
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    connection: str = ''      # 'DeepSeek (deepseek/deepseek-chat)'
    model: str = ''           # the model that answered, as the server reports it
    provider: str = ''        # OpenRouter: the company that ran it
    finish_reason: str = ''   # 'stop', 'length' (cut off), 'content_filter'...
    request_id: str = ''
    usage: Usage = Field(default_factory=Usage)
    reasoning: str = ''       # the model's thinking, if it shows it
    seconds: float = 0        # from sending the prompt to the end of the reply
    reply_to: str = ''        # id of the message replied to: its prompt is the one that was sent
    prompt_estimate: int = 0  # the prompt's estimated size, to compare with usage.prompt_tokens
    max_tokens: int | None = None  # the max reply length at the time
    # An extension: the version it extends (counted from 0), how it was asked for, and the prompt sent
    # (the usage and the times are the extension's alone)
    extends: int | None = None
    extend_method: ExtendMethod = ''
    continues: bool = False   # written to continue the scene (the prompt is kept here too)
    prompt: Prompt | None = None
    # With the connection's "Keep what OpenRouter sends the provider": what the app sent OpenRouter, and what it
    # sent each provider it tried (connections.Reply)
    sent: dict[str, Any] | None = None
    upstream: list[UpstreamBody] = Field(default_factory=list)


class ReplyRecord(StoredModel):
    """The file kept for a reply: the details of each of its versions, in order."""
    name: str = Field('', exclude=True)  # from StoredModel; unused
    versions: list[ReplyDetails | None] = Field(default_factory=list)

    @model_validator(mode='before')
    @classmethod
    def _upgrade(cls, data: Any) -> Any:
        """The first version of the file held one reply's details, at the top level."""
        if isinstance(data, dict) and 'versions' not in data and 'usage' in data:
            return {'id': data.get('id', ''), 'versions': [data]}
        return data

    def get(self, index: int) -> ReplyDetails | None:
        return self.versions[index] if 0 <= index < len(self.versions) else None

    def put(self, index: int, details: ReplyDetails) -> None:
        self.versions = [*self.versions, *[None] * (index + 1 - len(self.versions))]
        self.versions[index] = details


@dataclass(eq=False)
class Job:
    """One reply (or one memory update) being written, or that was."""
    conversation_id: str
    reply_to: str                        # id of the message replied to (the memory: the last message then)
                                         # ('' for the first message of a chat, when continuing the scene)
    version_of: str = ''                 # for another version of a reply: that reply's id
    extend: bool = False                 # that version: the one shown, extended
    continue_scene: bool = False         # no message of yours to reply to: a hidden instruction in your place
    kind: Literal['reply', 'memory'] = 'reply'
    reading: list[str] = field(default_factory=list)  # the memory: ids of the messages to read
    groups: list[list[str]] = field(default_factory=list)  # and in which batches
    at: int = 0                          # the batch being read (counted from 0)
    task: asyncio.Task | None = None
    finished: bool = False
    message: ChatMessage | None = None   # the reply, once added to the conversation
    details: ReplyDetails | None = None
    summary: str = ''                    # the memory: '2 events, 1 new person' ('' for nothing new)
    request: str = ''                    # the memory: the id of its last request (kept: memory.MemoryRequest)
    progress: str = ''                   # the memory: '2 / 3' while reading in batches
    vectorizing: bool = False            # a reply: vector search is vectorizing what isn't yet (vectors.py)
    finishing_memory: bool = False       # a reply: waiting for the memory to read what the prompt can't hold
    note: str = ''                       # a reply: why vector search couldn't be used, if it was on
    error: str = ''
    conflict: bool = False               # the memory: it failed as the chat or the memory changed meanwhile
    stopped: bool = False
    _listeners: list[Callable[[Job], None]] = field(default_factory=list)
    _progress_listeners: list[Callable[[Job], None]] = field(default_factory=list)

    def on_done(self, listener: Callable[[Job], None]) -> None:
        """Call `listener(job)` when it's over (right away if it already is)."""
        if self.finished:
            listener(self)
        else:
            self._listeners.append(listener)

    def on_progress(self, listener: Callable[[Job], None]) -> None:
        self._progress_listeners.append(listener)

    def _set_progress(self, text: str) -> None:
        self.progress = text
        self._progressed()

    def _set_vectorizing(self, on: bool) -> None:
        self.vectorizing = on
        self._progressed()

    def _set_finishing_memory(self, on: bool) -> None:
        self.finishing_memory = on
        self._progressed()

    def _progressed(self) -> None:
        for listener in self._progress_listeners:
            try:
                listener(self)
            except Exception:
                log.exception('A progress listener failed')


def _read_after_prefill(prefill: str, text: str) -> dict:
    """The JSON of an answer that a prefill started: read from the prefill on (a prefill that starts the JSON, or
    opens the thinking), else from what the model wrote alone, if that starts with the JSON (held to the shape, a
    model may start it over; not braces in thinking it never ended). Raises the first's MemoryCallError if neither
    reads."""
    try:
        return read_answer(after_prefill(prefill, text))
    except MemoryCallError as first:
        if not text.lstrip().startswith(('{', '```')):
            raise
        try:
            return read_answer(text)
        except MemoryCallError:
            raise first from None


def _take_status(changes: MemoryChanges, notes: list[str], before: MemoryState, fields: Sequence[StateField],
                 replies: list[str]) -> None:
    """The fields in the status line take the values of the last status line in these replies (the AI's, in the
    batch read: fields.last_status()), whatever the answer said; noted where it said otherwise."""
    names = {f.key: f.name for f in fields}
    for key, value in last_status(replies, fields).items():
        said = changes.state.get(key)
        if said is not None and said != value:
            notes.append(f'state: {names[key]} is {value!r} in the last status line (the answer said {said!r})')
        if value != before.state.get(key) or key in changes.state:
            changes.state[key] = value


class Replies:
    def __init__(self, conversations: ConversationStore, *, characters: ProfileStore, personas: ProfileStore,
                 lore_books: JsonStore[LoreBook], settings: SettingsStore,
                 connections: JsonStore[Connection], presets: JsonStore[PromptPreset] | None = None,
                 vectors: Vectorizer | None = None) -> None:
        self.conversations = conversations
        self.vectors = vectors  # vector search (None: none, in some tests)
        self.presets = presets  # the saved prompts (None: no instructions at all, in some tests)
        self.characters = characters
        self.personas = personas
        self.lore_books = lore_books
        self.settings = settings
        self.connections = connections
        self._jobs: dict[str, Job] = {}  # the latest reply of each conversation, running or finished
        self._remembering: dict[str, Job] = {}  # the latest memory job of each conversation, running or finished
        self._remember_again: set[str] = set()  # asked for again meanwhile: look again once done
        self._stopped_by_you: set[str] = set()  # memory jobs you stopped (not the app, shutting down): a pause
        self._compacting: dict[str, asyncio.Task] = {}  # summaries being written, by conversation
        self._compact_again: set[str] = set()  # asked for again meanwhile: look again once done

    def running(self, conversation_id: str) -> Job | None:
        """The reply being written for this conversation, if any."""
        job = self._jobs.get(conversation_id)
        return job if job and not job.finished else None

    def last(self, conversation_id: str) -> Job | None:
        """The latest reply for this conversation, written or being written (since the app started)."""
        return self._jobs.get(conversation_id)

    def remembering(self, conversation_id: str) -> Job | None:
        """The memory job running for this conversation, if any."""
        job = self._remembering.get(conversation_id)
        return job if job and not job.finished else None

    def last_memory(self, conversation_id: str) -> Job | None:
        """The latest memory job for this conversation, running or finished (since the app started)."""
        return self._remembering.get(conversation_id)

    def start(self, conversation_id: str, *, version_of: str = '', extend: bool = False,
              continue_scene: bool = False) -> Job:
        """Start a reply to the conversation's last message (or return the one already running).

        With `version_of` (the id of the last message, a reply), write another version of it instead;
        with `extend` too, that version is the one shown, extended. With `continue_scene`, the AI's next
        message without one from you (a plain reply if yours is the last one).
        """
        if job := self.running(conversation_id):
            return job
        conversation = self.conversations.get(conversation_id)
        messages = conversation.messages if conversation else []
        extend = extend and bool(version_of)
        if version_of:
            index = next((i for i, m in enumerate(messages) if m.id == version_of), 0)
            reply_to = messages[index - 1].id if index > 0 else ''
            continue_scene = not extend and continues_scene(messages, index)
        else:
            reply_to = messages[-1].id if messages else ''
            continue_scene = continue_scene and not (messages and messages[-1].role == 'user')
        job = Job(conversation_id, reply_to=reply_to, version_of=version_of, extend=extend,
                  continue_scene=continue_scene)
        self._jobs[conversation_id] = job
        job.task = asyncio.create_task(self._run(job), name=f'reply to {conversation_id}')
        job.task.add_done_callback(lambda task: self._finish(job, task))
        if not version_of and conversation is not None:
            try:  # (a message to come: the summaries it will want, written meanwhile)
                if self.current_settings().compaction.enabled and self._side_by_side(conversation):
                    self.compact_soon(conversation_id)
            except Exception:
                log.exception('Starting summaries failed')
        return job

    def _side_by_side(self, conversation: Conversation) -> bool:
        """Whether summaries can be written while the chat's reply is: their connections wouldn't wait on each
        other (connections.wait_on_each_other()). Not known (a connection missing): no."""
        settings = self.current_settings()
        character = self.characters.get(conversation.character.id)
        reply = self._connection(chat_setup(settings, character, conversation))
        try:
            summaries = self._summary_connection(settings, character, conversation)
        except ReplyError:
            return False
        return reply is not None and not wait_on_each_other(reply, summaries)

    def start_memory(self, conversation_id: str, *, retry: bool = False) -> Job | None:
        """Start writing the memory, if the prompt will soon drop messages it hasn't read (memory.to_read(); None if
        there's nothing to read now; the job already running, if one is: it looks again once done). Never the AI's
        last reply while it can still be changed. Not while the memory is paused (its last update failed, or you
        stopped it: Memory.paused), unless you `retry` (the chat's Retry), which ends the pause."""
        if job := self.remembering(conversation_id):
            self._remember_again.add(conversation_id)
            return job
        conversation = self.conversations.get(conversation_id)
        if conversation is None:
            return None
        memory = self.conversations.memories.get(conversation_id)
        if memory.paused is not None:
            if not retry:
                return None
            memory.paused = None
            self.conversations.memories.save(memory)
        groups = self.to_remember(conversation)
        if not groups:
            return None
        job = Job(conversation_id, reply_to=conversation.messages[-1].id, kind='memory',
                  reading=[m.id for group in groups for m in group], groups=[[m.id for m in g] for g in groups])
        self._remembering[conversation_id] = job
        self._remember_again.discard(conversation_id)
        job.task = asyncio.create_task(self._run(job), name=f'memory of {conversation_id}')
        job.task.add_done_callback(lambda task: self._finish(job, task))
        return job

    def _pause_memory(self, job: Job, *, stopped: bool) -> None:
        if self.conversations.get(job.conversation_id) is None:
            return  # (deleted meanwhile)
        memory = self.conversations.memories.get(job.conversation_id)
        memory.paused = Pause(stopped=stopped, error='' if stopped else job.error, request=job.request)
        self.conversations.memories.save(memory)

    def to_remember(self, conversation: Conversation) -> list[list[ChatMessage]]:
        """The batches of messages the memory should read now (see start_memory): as the prompt says
        (prompts.py: what it will drop soon, and how far a batch may go)."""
        settings = self.current_settings()
        if not settings.memory.enabled:
            return []
        memory = self.conversations.memories.get(conversation.id)
        messages = conversation.messages
        until = len(messages) - 1 if conversation.can_change_reply else len(messages)
        report = self._prompt(conversation, settings).report
        ends = {e.end for e in exchanges(messages)} if report.compaction else None
        return to_read(messages, memory, wanted=report.memory_wanted, limit=report.memory_limit, until=until,
                       ends=ends, cost=lambda m: estimate(without_pictures(m.content)))

    def messages_left_out(self, conversation: Conversation) -> int:
        """How many of the conversation's messages have left the prompt, in full and in short (the cut): the memory
        reads those only (to_remember()), and its steps are in effect once theirs have (memory.Memory.in_effect)."""
        return self._prompt(conversation, self.current_settings()).report.messages_left_out

    def stop(self, conversation_id: str) -> None:
        """Stop the reply being written."""
        if (job := self.running(conversation_id)) and job.task:
            job.task.cancel()

    def paused(self, conversation_id: str) -> Pause | None:
        """Why the memory waits for you to retry, if it does (see start_memory())."""
        return self.conversations.memories.get(conversation_id).paused

    def stop_memory(self, conversation_id: str) -> None:
        """Stop the memory job (the batches already read stay). It's paused then, until you retry."""
        self._remember_again.discard(conversation_id)
        if (job := self.remembering(conversation_id)) and job.task:
            self._stopped_by_you.add(conversation_id)
            job.task.cancel()

    def stop_all(self) -> None:
        """Cancel every running reply and memory job (when the app shuts down)."""
        for job in [*self._jobs.values(), *self._remembering.values()]:
            if not job.finished and job.task:
                job.task.cancel()
        for task in list(self._compacting.values()):
            task.cancel()

    # -- the work ----------------------------------------------------------------------

    async def _run(self, job: Job) -> None:
        SESSION.set(session_for(job.conversation_id, job.kind))  # (this task's own: see connections.py)
        try:
            await (self._remember(job) if job.kind == 'memory' else self._reply(job))
        except asyncio.CancelledError:
            job.stopped = True  # not raised again: this task is ours and ends here
        except (ReplyError, ModelError, MemoryCallError) as e:
            job.error = str(e)
            job.conflict = isinstance(e, MemoryConflict)
        except Exception as e:  # a bug: say so rather than spin forever
            log.exception('Writing a reply failed')
            job.error = f'Something went wrong: {e}'

    def _finish(self, job: Job, task: asyncio.Task) -> None:
        """When the task is over, however it ended (even if stopped before it began)."""
        if task.cancelled():
            job.stopped = True
        job.finished = True
        if job.kind == 'memory':
            by_you = job.conversation_id in self._stopped_by_you
            self._stopped_by_you.discard(job.conversation_id)
            if (job.error and not job.conflict) or (job.stopped and by_you):
                try:  # no update starts by itself until you retry (memory.py)
                    self._pause_memory(job, stopped=job.stopped)
                except Exception:
                    log.exception('Pausing the memory failed')
        if job.kind == 'reply' and job.message and not job.version_of:
            try:  # there may be a batch to read now (before telling the page)
                self.start_memory(job.conversation_id)
            except Exception:
                log.exception('Starting the memory failed')
        elif job.kind == 'memory' and not (job.error or job.stopped) and \
                job.conversation_id in self._remember_again:
            try:  # asked for again meanwhile: more may have come to read
                self._remember_again.discard(job.conversation_id)
                self.start_memory(job.conversation_id)
            except Exception:
                log.exception('Starting the memory again failed')
        if job.kind == 'reply' and job.message:
            try:  # an exchange may have become old enough to summarize
                self.compact_soon(job.conversation_id)
            except Exception:
                log.exception('Starting summaries failed')
        for listener in job._listeners:
            try:
                listener(job)
            except Exception:
                log.exception('A reply listener failed')
        job._listeners.clear()

    def current_settings(self) -> Settings:
        try:
            return self.settings.load()
        except ValueError:
            return Settings()  # the Settings page says the file is broken

    def books_for(self, conversation: Conversation) -> tuple[list[LoreBook], list[str]]:
        """The lore books in play in the conversation, and the names of missing ones (see lore_books_for)."""
        character = self.characters.get(conversation.character.id)
        persona = self.personas.get(conversation.persona.id)
        return lore_books_for(character, persona, self.lore_books)

    def _prompt(self, conversation: Conversation, settings: Settings, *, extend: ExtendMethod = '',
                continue_scene: bool = False, meaning: Meaning | None = None):
        """The chat prompt for the conversation as it is (or to extend its last message, or continue the scene).
        `meaning`: vector search's part (see _meaning)."""
        character = self.characters.get(conversation.character.id)
        persona = self.personas.get(conversation.persona.id)
        books, missing = lore_books_for(character, persona, self.lore_books)
        setup = chat_setup(settings, character, conversation)
        summaries = self.conversations.summaries.get(conversation.id) if settings.compaction.enabled else None
        memorized, memory = None, None
        if settings.memory.enabled:  # (how many of its first messages the memory has read: the cut, prompts.py)
            ids = [m.id for m in conversation.messages]
            memory = self.conversations.memories.get(conversation.id)
            memorized = ids.index(memory.read_until) + 1 if memory.read_until in ids else 0
        prompt = build_prompt(conversation, character=character, persona=persona, settings=settings,
                              connection=self._connection(setup), books=books, missing_books=missing,
                              preset=chat_preset(setup.preset, self.presets) if self.presets else None,
                              preset_ref=setup.preset, extend=extend, continue_scene=continue_scene, meaning=meaning,
                              summaries=summaries.texts(conversation.messages) if summaries is not None else None,
                              memorized=memorized,
                              memory=memory)
        if summaries is not None:
            prompt.report.summaries_problem = summaries.problem
        return prompt

    async def _memory_first(self, job: Job, conversation: Conversation, report: PromptReport) -> bool:
        """The prompt can't hold messages the memory hasn't read (report.memory_gap): if the update running now
        reads them next, wait for it ("Finishing the memory…") rather than send them nowhere. Not for a long
        catch-up (a chat that had left messages out before): the reply goes on without them. Returns whether it
        waited."""
        running = self.remembering(conversation.id)
        ids = [m.id for m in conversation.messages]
        if running is None or running.finished or not 0 < report.messages_left_out <= len(ids):
            return False
        last = ids[report.messages_left_out - 1]  # (the newest of those left out)
        if last not in {i for group in running.groups[running.at:running.at + 2] for i in group}:
            return False
        done = asyncio.Event()
        running.on_done(lambda _: done.set())
        job._set_finishing_memory(True)
        try:
            while not done.is_set():
                read_until = self.conversations.memories.get(conversation.id).read_until
                if read_until in ids and ids.index(read_until) >= ids.index(last):
                    break
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(done.wait(), 0.5)
        finally:
            job._set_finishing_memory(False)
        return True

    def setup_for(self, conversation: Conversation) -> ChatSetup:
        """Which connection and prompt the conversation uses, and why (chat_setup.py)."""
        return chat_setup(self.current_settings(), self.characters.get(conversation.character.id), conversation)

    def _connection(self, setup: ChatSetup) -> Connection | None:
        return self.connections.get(setup.connection.id) if setup.connection is not None else None

    async def _meaning(self, job: Job, conversation: Conversation, settings: Settings) -> Meaning | None:
        """Vector search's part in the prompt, once what isn't vectorized yet is (see vectors.py)."""
        if self.vectors is None:
            return None
        books, _ = self.books_for(conversation)
        names = {conversation.character.title, conversation.persona.title}  # (left out of what's compared)
        for profile in (self.characters.get(conversation.character.id), self.personas.get(conversation.persona.id)):
            if profile is not None:
                names |= {profile.name, profile.title}
        memory = self.conversations.memories.get(conversation.id) if settings.memory.enabled else None
        meaning = await self.vectors.prepare(conversation, books=books, settings=settings, names=names,
                                             busy=job._set_vectorizing, memory=memory)
        job.note = meaning.note if meaning else ''
        return meaning

    async def _reply(self, job: Job) -> None:
        conversation = self._still_there(job)
        settings = self.current_settings()
        character = self.characters.get(conversation.character.id)
        setup = chat_setup(settings, character, conversation)
        connection = self._connection(setup)
        extend: ExtendMethod = (connection.extend_method if connection else 'instruction') if job.extend else ''
        if extend:  # the chat up to the reply, which goes on
            extended_version = conversation.messages[-1].alternative if conversation.messages[-1].alternatives else 0
            base = conversation.messages[-1].content
        elif job.version_of:  # the chat up to the message replied to
            conversation = conversation.model_copy(update={'messages': conversation.messages[:-1]})
        continuing = job.continue_scene and not extend
        meaning = await self._meaning(job, conversation, settings)
        conversation = self._still_there(job) if not (extend or job.version_of) else conversation  # (meanwhile?)
        prompt = self._prompt(conversation, settings, extend=extend, continue_scene=continuing, meaning=meaning)
        if prompt.report.memory_gap and await self._memory_first(job, conversation, prompt.report):
            prompt = self._prompt(conversation, settings, extend=extend, continue_scene=continuing, meaning=meaning)
        if not (extend or continuing):  # (those go with the details, below: they don't follow a message of yours)
            self.conversations.prompts.save(conversation.id, job.reply_to, prompt)
        if connection is None:
            raise ReplyError(missing_connection(setup, character.title if character else conversation.character.title))
        if prompt.report.text_problems:  # (a mistake in a condition: never sent half right, conditions.py)
            raise ReplyError(prompt.report.text_problems[0])

        started = time.monotonic()
        prefill = prompt.report.prefill if prompt.report else ''  # (the prompt's: presets.py)
        # Extended by prefill: the model goes on with its answer. A prefill: the start of what it writes next, its
        # thinking for one that thinks first (a local model's: then it's the start of the thinking, not the reply)
        thought = bool(prefill) and extend != 'prefill' and connection.thinks_first()
        reply = await connection.generate(prompt.messages(), continue_last=True if extend == 'prefill' else
                                          'prefill' if prefill else False)
        seconds = time.monotonic() - started
        char = (character.name or character.title) if character else conversation.character.title
        text = clean(reply.text, char)
        if not text:
            raise ReplyError(empty_reply_reason(reply))
        if thought:
            reply.reasoning = after_prefill(prefill, reply.reasoning)
        elif prefill and prompt.report.keep_prefill:  # what the model wrote goes on from it, as it wrote it
            text = clean(after_prefill(prefill, reply.text), char)
        if extend:
            text = extended(base, reply.text if extend == 'prefill' else text, prefill=extend == 'prefill')
            if text == base.rstrip():
                raise ReplyError('The model only repeated the reply, and added nothing to it. Try again.')

        conversation = self._still_there(job, while_writing=True)  # it may have changed meanwhile
        if job.version_of:
            job.message = conversation.add_version(job.version_of, text)
        else:
            job.message = conversation.add('assistant', text)
        self.conversations.save(conversation)
        job.details = ReplyDetails(
            connection=prompt.connection, model=reply.model, provider=reply.provider,
            finish_reason=reply.finish_reason, request_id=reply.request_id, usage=reply.usage,
            reasoning=reply.reasoning.strip(), seconds=round(seconds, 2), reply_to=job.reply_to,
            prompt_estimate=prompt.tokens, max_tokens=connection.params.max_tokens,
            sent=reply.sent, upstream=reply.upstream,
            **(dict(extends=extended_version, extend_method=extend, prompt=prompt) if extend else {}),
            **(dict(continues=True, prompt=prompt) if continuing else {}),
        )
        record = self.conversations.replies.get(conversation.id, job.message.id) or ReplyRecord()
        record.put(job.message.alternative if job.message.alternatives else 0, job.details)
        self.conversations.replies.save(conversation.id, job.message.id, record)

    def _still_there(self, job: Job, *, while_writing: bool = False):
        when = ' while the reply was written' if while_writing else ''
        conversation = self.conversations.get(job.conversation_id)
        if conversation is None:
            raise ReplyError(f'The conversation was deleted{when}.')
        ids = [m.id for m in conversation.messages]
        expected = [i for i in (job.reply_to, job.version_of) if i]
        if job.reply_to:
            same = ids[-len(expected):] == expected
        else:  # the chat's first message, when continuing the scene (or extending what that wrote)
            same = (job.continue_scene or job.extend) and ids == expected
        if not same:
            raise ReplyError(f'The chat changed{when}: there\'s nothing to reply to.')
        return conversation

    async def _remember(self, job: Job) -> None:
        conversation = self.conversations.get(job.conversation_id)
        if conversation is None:
            raise MemoryConflict('The conversation was deleted.')
        settings = self.current_settings()
        memory = settings.memory
        character = self.characters.get(conversation.character.id)
        setup = chat_setup(settings, character, conversation)  # (memory's "same as the chat connection": the chat's)
        if memory.connection is not None:
            connection = self.connections.get(memory.connection.id)
            if connection is None:
                raise MemoryCallError(f'The memory connection "{memory.connection.name}" is missing: choose another '
                                      'one in Settings.')
        elif (connection := self._connection(setup)) is None:
            raise MemoryCallError(missing_connection(
                setup, character.title if character else conversation.character.title))
        connection = connection.model_copy(deep=True)
        connection.params.stop = []  # stop sequences are for chat replies
        max_tokens = memory.max_tokens or DEFAULT_MAX_TOKENS
        temperature = memory.temperature if memory.temperature is not None else DEFAULT_TEMPERATURE

        persona = self.personas.get(conversation.persona.id)
        char = (character.name or character.title) if character else conversation.character.title
        user = (persona.name or persona.title) if persona else conversation.persona.title
        preset = chat_preset(setup.preset, self.presets) if self.presets else None  # (its modules on: presets.py)
        modules = [(m.name, m.memory_instructions) for m in (preset.modules_on(conversation.modules) if preset else [])]
        books, _ = lore_books_for(character, persona, self.lore_books)
        fields = fields_of(character)  # (the card's, or the defaults: fields.py)
        summaries = []
        for number, group in enumerate(job.groups, start=1):
            if len(job.groups) > 1:
                job.at = number - 1
                job._set_progress(f'{number} / {len(job.groups)}')
            conversation = self.conversations.get(job.conversation_id)
            if conversation is None:
                raise MemoryConflict('The conversation was deleted.')
            messages = conversation.messages
            where = {m.id: i for i, m in enumerate(messages)}
            if any(i not in where for i in group):
                raise MemoryConflict('The chat changed: some of the messages to read were deleted.')
            saved = self.conversations.memories.get(conversation.id)
            before_id = messages[where[group[0]] - 1].id if where[group[0]] > 0 else ''
            if saved.read_until != before_id:
                raise MemoryConflict('The memory changed while it was written: try again.')
            edits_seen = saved.edits_seen  # (yours: one made meanwhile, and what it read is read again)
            days = days_of(messages)
            batch = [messages[where[i]] for i in group]
            lines = read_as(messages, [where[i] for i in group], user, days)
            covered = sorted({d for m in batch for d in (days[where[m.id]].start, days[where[m.id]].end,
                                                         *(day for _, day in days[where[m.id]].inside))})
            state = saved.now(starts(fields))
            params = GenerationParams(temperature=temperature, max_tokens=max_tokens)
            known = await self._known_lore(books, batch, settings=settings, names={'user': user, 'assistant': char},
                                           character=character, persona=persona, connection=connection, params=params)
            request, shape = memory_request(
                char=char, user=user, scenario=character.scenario if character else '',
                persona=persona.description if persona else '', memory=state, lines=lines, days=covered,
                fields=fields, lore=known, modules=modules, pronouns=persona.pronoun_forms if persona else None,
                facts=Facts.of(connection), instructions=memory.update_instructions, prefill=memory.prefill)
            # The prefill: the start of the model's message, as the prompt's is sent. Of its thinking, for a model
            # that thinks first (a local model's: no <think> needed); else of its answer, read from it on.
            prefill = request[-1].content if request[-1].role == 'assistant' else ''
            thinks = bool(prefill) and connection.thinks_first()
            record = MemoryRequest(reading=list(group), batch=number, batches=len(job.groups), messages=list(request),
                                   shape=shape, connection=connection.name, model=connection.model,
                                   temperature=temperature, max_tokens=max_tokens,
                                   prefill_in=('thinking' if thinks else 'answer') if prefill else '')
            job.request = record.id
            try:
                started = time.monotonic()
                reply = await self._ask_for_memory(connection, request, params, shape, record, prefill=prefill,
                                                   enforce=memory.enforce_shape)
                record.took(reply, time.monotonic() - started)
                if thinks:
                    record.reasoning = after_prefill(prefill, reply.reasoning)
                try:
                    answer = read_answer(reply.text) if not prefill or thinks else \
                        _read_after_prefill(prefill, reply.text)
                except MemoryCallError:
                    if reply.finish_reason == 'length':
                        thinking = reply.usage.reasoning_tokens
                        spent = f', {thinking:,} of them thinking' if thinking else ', thinking included'
                        raise MemoryCallError(f'The answer was cut off at the max length ({max_tokens:,} tokens'
                                              f'{spent}): raise it in Settings › Memory.') from None
                    raise
                changes, notes = changes_from(answer, state, days=covered, fields=fields)
                _take_status(changes, notes, state, fields, [without_pictures(m.content) for m in batch
                                                             if m.role == 'assistant'])
                saved = self.conversations.memories.get(conversation.id)  # again: it may have changed meanwhile
                if saved.read_until != before_id:
                    raise MemoryConflict('The memory changed while it was written: try again.')
                if saved.edits_seen != edits_seen:
                    raise MemoryConflict('You edited the memory while it was written: it reads those messages again '
                                         'after the next reply.')
                saved.steps = [*saved.steps, MemoryStep(first=group[0], last=group[-1], count=len(group),
                                                        changes=changes, notes=notes, request=record.id)]
                self.conversations.memories.save(saved)
                if self.vectors is not None:  # (its new people and events: vectorized for the next replies)
                    self.vectors.soon('memories', conversation.id)
                record.outcome, record.notes = changes.summary(state, fields), notes
            except asyncio.CancelledError:
                record.problem = 'You stopped it before the answer came.'
                raise
            except (ModelError, MemoryCallError) as e:
                record.problem = str(e)
                if isinstance(e, ModelError) and (e.sent is not None or e.upstream):  # (as far as it went)
                    record.sent, record.upstream = e.sent, e.upstream
                raise
            except Exception as e:
                record.problem = f'Something went wrong: {e}'
                raise
            finally:
                try:
                    self.conversations.keep_memory_request(conversation.id, record)
                except Exception:
                    log.exception('Keeping the memory request failed')
            if record.outcome:
                summaries.append(record.outcome)
        job.summary = '; '.join(summaries)

    async def _ask_for_memory(self, connection: Connection, request: list, params: GenerationParams,
                              shape: dict, record: MemoryRequest, *, prefill: str = '', enforce: bool = True) -> Reply:
        """The memory connection's answer, its shape enforced if `enforce` (Settings › Memory), where the connection
        allows it: a server that refuses it is asked again without (the answer is checked either way; `record` says
        so). `prefill`: the request's last message, the start of what the model writes next (Connection.generate())."""
        continue_last = 'prefill' if prefill else False
        record.shape_enforced = enforce
        if not enforce:
            return await connection.generate(request, params, continue_last=continue_last)
        enforced = params.model_copy(update={'response_format': {
            'type': 'json_schema', 'json_schema': {'name': 'memory_update', 'strict': True, 'schema': shape}}})
        try:
            return await connection.generate(request, enforced, continue_last=continue_last)
        except ModelError as e:
            if e.status not in (400, 404, 415, 422, 500):
                raise
            log.info('The memory connection refused the answer\'s schema (%s): asked again without it', e)
            record.shape_refused, record.shape_enforced = str(e), False
            return await connection.generate(request, params, continue_last=continue_last)

    async def _known_lore(self, books: list[LoreBook], messages: list[ChatMessage], *, settings: Settings,
                          names: dict[str, str], character: Character | None, persona: Persona | None,
                          connection: Connection, params: GenerationParams) -> list[tuple[str, str]]:
        """The lore book entries these messages bring in, as a chat reply would get them, all of them scanned:
        (title, text). In the same share of the memory connection's space as lore in a chat."""
        if not books:
            return []
        char, user = names['assistant'], names['user']
        chat = [(names.get(m.role, 'System'), without_pictures(m.content)) for m in messages]
        context = connection.context_window or DEFAULT_CONTEXT
        available = max(0, context - (params.max_tokens or 0) - math.ceil(context * MARGIN))
        closeness = None
        if self.vectors is not None:
            leave_out = {char, user} | {p.name for p in (character, persona) if p} | \
                        {p.title for p in (character, persona) if p}
            closeness = await self.vectors.lore_closeness(books, [without_pictures(m.content) for m in messages],
                                                          settings=settings,
                                                          names=leave_out)
        budget = available * settings.lore.budget_percent // 100
        found = activate(books, chat=chat, settings=settings.lore, budget=budget, char=char, user=user,
                         closeness=closeness, scan_all=True, pronouns=persona.pronoun_forms if persona else None,
                         texts={'scenario': character.scenario if character else '',
                                'persona': persona.description if persona else ''})
        return [(a.entry.title, a.content) for a in found.used]

    # -- summaries (compaction.py) ------------------------------------------------------

    def compact_soon(self, conversation_id: str) -> asyncio.Task | None:
        """Write the summaries the conversation's prompt will want, in the background (with Settings › Compaction
        on): those of the exchanges older than the last messages kept in full, from where the chat starts in the
        prompt, oldest first. Already at it: it looks again once done. None if there's nothing to do."""
        if not self.current_settings().compaction.enabled:
            return None
        if (task := self._compacting.get(conversation_id)) is not None and not task.done():
            self._compact_again.add(conversation_id)
            return task
        task = asyncio.create_task(self._compact(conversation_id), name=f'summaries of {conversation_id}')
        self._compacting[conversation_id] = task
        task.add_done_callback(lambda t: self._compacting.pop(conversation_id, None)
                               if self._compacting.get(conversation_id) is t else None)
        return task

    def compacting(self, conversation_id: str) -> bool:
        """Whether summaries are being written for the conversation."""
        task = self._compacting.get(conversation_id)
        return task is not None and not task.done()

    async def _compact(self, conversation_id: str) -> None:
        SESSION.set(session_for(conversation_id, 'summary'))  # (this task's own: see connections.py)
        try:
            while True:
                self._compact_again.discard(conversation_id)
                for _ in range(SUMMARY_ROUNDS):  # (summaries written, the cut may want older ones: in an existing
                    if not await self._summarize_all(conversation_id):  # chat, when compaction is turned on)
                        break
                if conversation_id not in self._compact_again:
                    return
        except asyncio.CancelledError:
            pass
        except Exception:  # a bug: the summaries wait, the chat goes on in full
            log.exception('Writing summaries failed')

    def to_summarize(self, conversation: Conversation, settings: Settings) -> list:
        """The exchanges whose summaries the prompt wants and doesn't have (compaction.py), oldest first. With a
        reply being written that adds a message (yours sent, the scene continued): as the prompt will want them once
        it's there (one message more), but never the last exchange (it may grow still)."""
        summaries = self.conversations.summaries.get(conversation.id)
        report = self._prompt(conversation, settings).report
        job = self.running(conversation.id)
        coming = 1 if job is not None and job.kind == 'reply' and not job.version_of else 0
        window = max(0, len(conversation.messages) + coming - settings.compaction.keep_full)
        found = exchanges(conversation.messages)
        if coming and found:
            found = found[:-1]
        return [e for e in found if e.start >= report.summaries_from and e.end <= window
                and e.fingerprint not in summaries.items]

    async def _summarize_all(self, conversation_id: str) -> int:
        """The summaries the prompt wants, written: how many (0: none to write, or they can't be)."""
        settings = self.current_settings()
        conversation = self.conversations.get(conversation_id)
        if conversation is None or not settings.compaction.enabled:
            return 0
        todo = self.to_summarize(conversation, settings)
        done = 0
        store = self.conversations.summaries
        if todo:
            try:
                writer = self._summary_writer(conversation, settings)
            except ReplyError as e:
                self._summary_problem(conversation_id, str(e))
                return 0
            for exchange in todo:
                try:
                    parts = await writer(exchange)
                except (ModelError, ValueError) as e:
                    self._summary_problem(conversation_id, str(e))
                    return 0
                if not self._keep_summary(conversation_id, exchange, parts):
                    return 0
                done += 1
        # those of exchanges the chat doesn't have any more (edited, deleted, another version chosen): gone
        if (conversation := self.conversations.get(conversation_id)) is not None:
            summaries = store.get(conversation_id)
            current = {e.fingerprint for e in exchanges(conversation.messages)}
            if any(key not in current for key in summaries.items):
                summaries.items = {k: v for k, v in summaries.items.items() if k in current}
                store.save(summaries)
            requests = self.conversations.summary_requests  # (by fingerprint, then "-" and the piece: <fp>-0)
            requests.delete(conversation_id, [k for k in requests.ids(conversation_id)
                                              if k.split('-')[0] not in current])
        return done

    def _summary_writer(self, conversation: Conversation, settings: Settings):
        """What writes the summary of one of the conversation's exchanges: a request for each of its pieces (split
        at the AI's headers: compaction.pieces()), each with the two summaries before it as context (under their
        labels: day, time and place). ReplyError: no connection for it."""
        character = self.characters.get(conversation.character.id)
        persona = self.personas.get(conversation.persona.id)
        char = (character.name or character.title) if character else conversation.character.title
        user = (persona.name or persona.title) if persona else conversation.persona.title
        connection = self._summary_connection(settings, character, conversation)
        found = exchanges(conversation.messages)

        days = days_of(conversation.messages)

        async def write(exchange: Exchange) -> list[SummaryPart]:
            summaries = self.conversations.summaries.get(conversation.id)
            place = found.index(exchange)
            earlier: list[tuple[str, str]] = []  # (the summaries before, under their labels)
            for e in found[max(0, place - SUMMARY_CONTEXT):place]:
                if (summary := summaries.items.get(e.fingerprint)) is not None:
                    first = None if summary.parts else pieces(conversation.messages, e, days=days)[0]
                    earlier.extend(summary.labelled(first))
            parts: list[SummaryPart] = []
            for number, piece in enumerate(pieces(conversation.messages, exchange, user, days)):
                said = [*earlier, *((p.label, p.text) for p in parts)][-SUMMARY_CONTEXT:]
                key = f'{exchange.fingerprint}-{number}'

                def keep(request: SummaryRequest, key: str = key) -> None:  # (how it was asked for: Story so far)
                    if self.conversations.get(conversation.id) is not None:
                        self.conversations.summary_requests.save(conversation.id, key, request)

                text = await summarize(piece.lines, [f'{label} {text}'.strip() for label, text in said],
                                       connection=connection, instructions=settings.compaction.instructions,
                                       char=char, user=user, pronouns=persona.pronoun_forms if persona else None,
                                       prefill=settings.compaction.prefill,
                                       keep_prefill=settings.compaction.keep_prefill, on_request=keep)
                parts.append(SummaryPart(day=piece.day, time=piece.time, place=piece.place, text=text))
            return parts

        return write

    def _keep_summary(self, conversation_id: str, exchange: Exchange, parts: list[SummaryPart] | str, *,
                      edited: bool = False) -> bool:
        """Saved: its parts (or, for one from before parts, edited, its text). False: the conversation was deleted
        meanwhile."""
        if self.conversations.get(conversation_id) is None:
            return False
        summaries = self.conversations.summaries.get(conversation_id)
        summaries.items[exchange.fingerprint] = Summary(text=parts, messages=list(exchange.ids), edited=edited) \
            if isinstance(parts, str) else Summary.of(parts, messages=list(exchange.ids), edited=edited)
        if not edited:
            summaries.problem = ''
            if self.conversations.summary_requests.get(conversation_id, exchange.fingerprint) is not None:
                self.conversations.summary_requests.delete(conversation_id, [exchange.fingerprint])  # (before parts)
        self.conversations.summaries.save(summaries)
        return True

    # (Story so far, See summary: ui/story_page.py)

    def story(self, conversation: Conversation) -> tuple[list[StoryItem], Settings, Summaries]:
        """Each exchange of the conversation, its summary, and where it stands in the next prompt (compaction.py)."""
        settings = self.current_settings()
        summaries = self.conversations.summaries.get(conversation.id)
        report = self._prompt(conversation, settings).report if settings.compaction.enabled else None
        items = story(conversation.messages, summaries, enabled=settings.compaction.enabled,
                      keep_full=settings.compaction.keep_full,
                      **(dict(left_out=report.messages_left_out, wanted_from=report.summaries_from,
                              full_from=report.messages_left_out + report.summarized_messages) if report else {}))
        return items, settings, summaries

    def edit_summary(self, conversation_id: str, exchange: Exchange, text: str, part: int | None = None) -> None:
        """Your summary of the exchange (of one of its parts: `part`, its place): kept, never written again over
        (unless its messages change). Its label stays the app's."""
        if not text.strip():
            return
        summary = self.conversations.summaries.get(conversation_id).items.get(exchange.fingerprint)
        if part is None or summary is None or not 0 <= part < len(summary.parts):
            self._keep_summary(conversation_id, exchange, text.strip(), edited=True)
            return
        parts = [p.model_copy() for p in summary.parts]
        parts[part].text = text.strip()
        self._keep_summary(conversation_id, exchange, parts, edited=True)

    async def rewrite_summary(self, conversation_id: str, exchange: Exchange) -> str:
        """The exchange summarized again now (or for the first time), replacing what there was, yours too.
        ReplyError, ModelError or ValueError if it can't be."""
        conversation = self.conversations.get(conversation_id)
        if conversation is None:
            raise ReplyError('The conversation was deleted.')
        if exchange not in exchanges(conversation.messages):
            raise ReplyError('Its messages changed meanwhile: look again.')
        SESSION.set(session_for(conversation_id, 'summary'))
        parts = await self._summary_writer(conversation, self.current_settings())(exchange)
        self._keep_summary(conversation_id, exchange, parts)
        return '\n\n'.join(p.text for p in parts)

    def _summary_connection(self, settings: Settings, character: Character | None,
                            conversation: Conversation) -> Connection:
        """Settings › Compaction's connection, or the chat's (ReplyError: none, or missing)."""
        ref = settings.compaction.connection
        if ref is not None:
            if (found := self.connections.get(ref.id)) is None:
                raise ReplyError(f'The summaries\' connection "{ref.name}" is missing: choose another one in '
                                 'Settings › Compaction.')
            return found
        setup = chat_setup(settings, character, conversation)
        if (found := self._connection(setup)) is None:
            raise ReplyError(missing_connection(setup, character.title if character else
                                                conversation.character.title))
        return found

    def _summary_problem(self, conversation_id: str, problem: str) -> None:
        """Why the summaries can't be written, kept for the prompt view (until one is)."""
        if self.conversations.get(conversation_id) is None:
            return
        log.warning('Summaries of %s: %s', conversation_id, problem)
        summaries = self.conversations.summaries.get(conversation_id)
        summaries.problem = problem
        self.conversations.summaries.save(summaries)

    def details(self, conversation_id: str, message: ChatMessage) -> ReplyDetails | None:
        """The details of the version of this reply that's shown."""
        record = self.conversations.replies.get(conversation_id, message.id)
        return record.get(message.alternative if message.alternatives else 0) if record else None


def continues_scene(messages: list[ChatMessage], index: int) -> bool:
    """True if the AI's message at `index` was written to continue the scene: it follows another of the
    AI's, or opens the chat without being the character's first message."""
    if not 0 <= index < len(messages):
        return False
    message = messages[index]
    if message.role != 'assistant' or message.greeting:
        return False
    return index == 0 or messages[index - 1].role == 'assistant'


def after_prefill(prefill: str, text: str) -> str:
    """What the model wrote, after the prefill it went on from (once: some servers send it back with it)."""
    return text if text.startswith(prefill) else prefill + text


def clean(text: str, char: str) -> str:
    """The reply as it goes into the chat: trimmed, without a leading "Name:" some models add."""
    text = text.strip()
    prefix = f'{char}:'
    if char and text[:len(prefix)].lower() == prefix.lower():
        text = text[len(prefix):].lstrip()
    return text


# How an extension is joined to the reply (instruction method: the model's answer is a new message)
ATTACHED = set(',.;:!?…)]}”’»」』')     # starts the extension: no space before it
SENTENCE_END = set('.!?…"”’»」』*_~)]')  # ends the reply: a sentence (or an action, a line of dialogue) is over
MIN_OVERLAP = 12                       # characters: shorter repeats of the reply's end may be a coincidence


def extended(base: str, addition: str, *, prefill: bool) -> str:
    """The reply `base`, with what the model added to it.

    Prefill: the model wrote the rest of its own message, so the addition goes on as is, spaces
    included (one is added only where it clearly forgot it, after the end of a sentence).
    Instruction: the model wrote a new message. What it repeated of the reply's end is dropped, then
    it's joined with nothing before punctuation, a space mid-sentence (or before a lowercase word),
    and a new paragraph after a finished sentence.
    """
    base = base.rstrip()
    if prefill:
        addition = addition.rstrip()
        if base and addition and not addition[0].isspace() and base[-1] in SENTENCE_END and addition[0].isalnum():
            return f'{base} {addition}'
        return base + addition
    addition = _without_repeat(base, addition.strip())
    if not addition or not base:
        return base + addition
    if addition[0] in ATTACHED:
        separator = ''
    elif base[-1] not in SENTENCE_END or addition[0].islower():
        separator = ' '
    else:
        separator = '\n\n'
    return base + separator + addition


def _without_repeat(base: str, addition: str) -> str:
    """The addition without the reply's end, or the whole reply, if it starts by repeating it. Mid-sentence,
    a shorter repeat counts too, of up to the last three words ("and" + "and then she leaves")."""
    for size in range(min(len(base), len(addition)), MIN_OVERLAP - 1, -1):
        if base.endswith(addition[:size]):
            return addition[size:].lstrip()
    if base and base[-1] not in SENTENCE_END:
        last, first = base.split()[-3:], addition.split(maxsplit=3)
        for count in range(min(3, len(last), len(first)), 0, -1):
            if [w.lower() for w in last[-count:]] == [w.lower() for w in first[:count]]:
                return addition.split(maxsplit=count)[count] if len(first) > count else ''
    return addition


def empty_reply_reason(reply: Reply) -> str:
    if reply.finish_reason == 'length':
        if reply.reasoning:
            return ('The model spent the whole max reply length thinking, and wrote no reply. Raise the max '
                    'reply length in the connection, or lower its reasoning effort.')
        return 'The model was stopped before writing anything: raise the max reply length in the connection.'
    if reply.finish_reason == 'content_filter':
        return 'The provider\'s content filter blocked the reply. Try again, or try another model.'
    return 'The model sent back an empty reply. Try again, or try another model.'
