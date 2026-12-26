"""Compaction: in a long chat, the older messages sent as short summaries instead of in full, to make the prompt
smaller, cheaper, and easier for the model to follow (Settings › Compaction; off by default).

    the chat, in the prompt:   [left out: the memories remember it] [summaries] [the last messages, in full]

What's summarized
-----------------
An exchange at a time (exchanges()): one of your messages and all the AI wrote after it, until your next one
(its reply, or more when it continued the scene); the AI's messages before your first one (the greeting) are one
of their own. Once an exchange is older than the last messages kept in full (CompactionSettings.keep_full), a
cheap model summarizes it, in the background (replies.py: after each reply, and when a chat is opened): one short
paragraph, with the two summaries before it to know who "she" is and what "the plan" was. Memories still read the
messages themselves. In the request, your messages are your persona's (its name), the AI's are Narrator's: the AI
voices several characters and the world, and the summary names those who act, not the character card. Each with the
day it starts on, as the memory has them: "Mira (day 2): text" (replies.read_as()).

Each summary is kept with the fingerprint of the exchange's text (summaries file, below): an exchange edited, or
with another version of its reply chosen, is summarized again; one whose summary isn't written yet is sent in full.

In the prompt (prompts.py)
--------------------------
The summaries go in one block, "The story so far", just before the messages sent in full: a recap, not messages
of yours or the AI's (it would take up their short style). They replace the exchanges a batch at a time
(CompactionSettings.batch): the start of the chat in the prompt changes only then, not with every reply, so that
providers caching prompts reuse it in between. Where old exchanges are left out to fit (the cut) is reckoned as
if every exchange older than the full ones were summarized already, so that it moves only as the chat grows, not
back and forth as batches are swapped in. If the prompt is too long all the same, more is summarized, then more
is left out.

A summary not written yet counts as the share of its exchange those written take (a fifth, until there are a few).
In an existing chat, when compaction is turned on, the summaries the cut wants are those of its recent exchanges:
they're written first, and used at once (the chat starts where they begin, if it doesn't fit from the cut). Shorter
than reckoned, they move the cut back: the older ones are written next, right away (replies.py: in rounds), and
then the whole chat, as far back as it fits, goes in short.

    data/conversations/summaries/<conversation id>.json
    {"id": "<conversation id>", "items": {"<fingerprint>": {"text": "...", "messages": ["<id>", ...]}, ...},
     "problem": ""}
"""
from __future__ import annotations

import hashlib
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from .conditions import Facts, prepare
from .connections import GenerationParams, Message, ModelError, Usage, generate_plainly
from .descriptions import without_pictures
from .macros import fill
from .storage import JsonStore, StoredModel

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .connections import Connection
    from .conversations import ChatMessage

log = logging.getLogger(__name__)

DEFAULT_INSTRUCTIONS = '''\
You summarize roleplay chats.

Each message starts with its sender: {{user}} or Narrator.
Narrator voices multiple characters and describes the world.
Attribute actions and statements to the characters performing them, not to Narrator. Narrator never voices {{user}}.

READ
- split the input into statements
- attribute each of them to a characters
- identify {{user}} and other characters by name only, never pronouns
- interpret irony, sarcasm and rhetorical questions and replace them by their intended meaning

SUMMARIZE
- remove literary style, irrelevant descriptions and information already summarized, keep everything else
- prioritize factual accuracy and information density over prose quality
- answer with the summary only, no title, no comments'''
NARRATOR = 'Narrator'  # who the AI's messages are from, in a summary's request (not {{char}}: it voices several)

HEADER = 'The story so far, in short (the earlier messages, summarized):'
TEMPERATURE = 0.3
MAX_TOKENS = 1200   # a paragraph, and room to think for models that can't do without
MAX_TOKENS_THINKING = 6000  # thinking first, as asked (a local model's "Let it think", or a prefill that opens it)
CONTEXT = 2         # summaries before the exchange, sent with it


@dataclass(frozen=True)
class Exchange:
    """Messages summarized together: yours, and all the AI wrote after it until your next one."""
    start: int                 # where its first message is in the chat
    end: int                   # after its last one
    ids: tuple[str, ...]
    fingerprint: str           # of its text: a summary is only good for this text

    @property
    def size(self) -> int:
        return self.end - self.start


def exchanges(messages: Sequence[ChatMessage]) -> list[Exchange]:
    """The chat's exchanges, in order: a new one starts at each of your messages."""
    found: list[Exchange] = []
    start = 0
    for index in range(1, len(messages) + 1):
        if index == len(messages) or messages[index].role == 'user':
            if index > start:
                part = messages[start:index]
                found.append(Exchange(start, index, tuple(m.id for m in part), fingerprint(part)))
            start = index
    return found


def fingerprint(messages: Sequence[ChatMessage]) -> str:
    """Of the exchange's text as the AI gets it (without pictures: the same, pictures there or not)."""
    text = '\n\x1e'.join(f'{m.role}\x1f{without_pictures(m.content)}' for m in messages)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:32]


# --- the summaries file ---------------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc)


class Summary(BaseModel):
    text: str
    messages: list[str] = Field(default_factory=list)  # the exchange's messages (their ids), when it was summarized
    made_at: datetime = Field(default_factory=_now)
    edited: bool = False  # by you (Story so far): never written again over that, unless the messages change


class SummaryRequest(StoredModel):
    """How an exchange's summary was last asked for, and what came back (written or not): to see what the model
    was given and what it thought (Story so far). In <conversations>/summary-requests/<conversation id>/, one file
    per exchange (by its fingerprint): read only to be shown."""
    name: str = Field('', exclude=True)  # (StoredModel's: unused)
    messages: list[Message] = Field(default_factory=list)  # as sent: the instructions, the exchange, the prefill
    prefill_in: Literal['', 'answer', 'thinking'] = ''     # where the prefill went: the start of which ('': none)
    connection: str = ''          # its name
    model: str = ''
    provider: str = ''            # (OpenRouter's)
    temperature: float | None = None
    max_tokens: int | None = None
    reasoning: str = ''           # the model's thinking, as it showed it (none: '')
    answer: str = ''              # what it wrote, as it came: the summary is made from it
    summary: str = ''             # what was kept of it ('': none)
    problem: str = ''             # why there's none
    finish_reason: str = ''
    usage: Usage | None = None
    seconds: float = 0
    made_at: datetime = Field(default_factory=_now)


class Summaries(StoredModel):
    """A chat's summaries, by the fingerprint of the exchange they summarize."""
    name: str = Field('', exclude=True)  # (StoredModel's: unused)
    items: dict[str, Summary] = Field(default_factory=dict)
    problem: str = ''  # why the last ones couldn't be written ('' once one is)

    def texts(self) -> dict[str, str]:
        return {key: summary.text for key, summary in self.items.items()}


class SummaryStore:
    """One summaries file per conversation."""

    def __init__(self, folder: str | Path) -> None:
        self._store = JsonStore(Path(folder), Summaries.model_validate)
        self.folder = self._store.folder

    def get(self, conversation_id: str) -> Summaries:
        """The conversation's summaries (none, if there's no file yet, or it's broken)."""
        try:
            found = self._store.get(conversation_id)
        except ValueError:
            found = None
        return found or Summaries(id=conversation_id)

    def save(self, summaries: Summaries) -> None:
        self._store.save(summaries)

    def delete(self, conversation_id: str) -> None:
        self._store.delete(conversation_id)

    def copy(self, from_id: str, to_id: str) -> None:
        """For a fork: the same summaries (those of exchanges it doesn't have are pruned at its next ones)."""
        if self._store.exists(from_id):
            self._store.save(self.get(from_id).model_copy(update={'id': to_id}, deep=True))


# --- where each one stands (Story so far, See summary: ui/story_page.py) ------------------------------------

Status = Literal['sent', 'batch', 'waiting', 'recent', 'to_write', 'left_out', 'off']


@dataclass
class StoryItem:
    """An exchange, its summary, and where it stands in the next prompt."""
    exchange: Exchange
    status: Status
    summary: Summary | None = None   # written for its messages as they are
    outdated: Summary | None = None  # written for them as they were (before an edit, or another version chosen)


def story(messages: Sequence[ChatMessage], summaries: Summaries, *, enabled: bool, keep_full: int,
          left_out: int = 0, full_from: int = 0, wanted_from: int = 0) -> list[StoryItem]:
    """Each exchange of the chat, with where its summary stands in the prompt the next reply gets (from its report:
    where the chat starts, where the messages in full start, from where summaries are wanted; see prompts.py):

        'sent'      in the prompt, in place of its messages
        'batch'     written; its messages still go in full, until its batch is complete
        'waiting'   written; in the prompt once those after it, before the ones sent, are written too
        'recent'    among the last messages, always in full
        'to_write'  wanted, not written yet
        'left_out'  before where the chat starts in the prompt (memories have it)
        'off'       compaction is off
    """
    window = max(0, len(messages) - keep_full)
    by_first = {s.messages[0]: s for key, s in summaries.items.items() if s.messages}
    items = []
    for e in exchanges(messages):
        summary = summaries.items.get(e.fingerprint)
        old = by_first.get(e.ids[0]) if summary is None else None
        if not enabled:
            status: Status = 'off'
        elif e.end > window:
            status = 'recent'
        elif left_out <= e.start < full_from:
            status = 'sent'
        elif e.start < wanted_from:
            status = 'left_out'
        elif summary is None:
            status = 'to_write'
        elif e.start < left_out:
            status = 'waiting'
        else:
            status = 'batch'
        items.append(StoryItem(e, status, summary, old))
    return items


def exchange_of(messages: Sequence[ChatMessage], message_id: str) -> Exchange | None:
    return next((e for e in exchanges(messages) if message_id in e.ids), None)


def messages_text(exchange: Exchange) -> str:
    """'message 3' or 'messages 3–5' (counted from 1, as the prompt view says them)."""
    return f'message {exchange.start + 1}' if exchange.size == 1 else f'messages {exchange.start + 1}–{exchange.end}'


# --- writing a summary --------------------------------------------------------------------------------------

def instructions_of(instructions: str, facts: Facts | None = None) -> str:
    """Your instructions (Settings › Compaction) as sent: without their comments (comments.py), with the branches
    of their conditions the summary connection takes (`facts`: conditions.py); or the default ones. ConditionError
    (a ModelError): a mistake in their conditions."""
    return prepare(instructions, facts or Facts(), where='Summary instructions (Settings › Compaction)').strip() \
        or DEFAULT_INSTRUCTIONS


def summary_messages(lines: Sequence[str], before: Sequence[str], *, instructions: str, char: str, user: str,
                     pronouns: Sequence[str] | None = None, facts: Facts | None = None) -> list[Message]:
    """The call: the instructions, then the summaries before (for context) and the exchange, as "Name (day N): text"
    (replies.read_as()).
    `facts`: the summary connection's (conditions.py)."""
    system = fill(instructions_of(instructions, facts), char=char, user=user, pronouns=pronouns)
    context = ('What happened just before, already summarized (for context: don\'t repeat it):\n'
               + '\n'.join(f'- {s}' for s in before) + '\n\n') if before else ''
    return [Message(role='system', content=system),
            Message(role='user', content=context + 'The exchange to summarize:\n\n' + '\n\n'.join(lines))]


async def summarize(lines: Sequence[str], before: Sequence[str], *, connection: Connection, instructions: str,
                    char: str, user: str, pronouns: Sequence[str] | None = None, prefill: str = '',
                    keep_prefill: bool = False, on_request: Callable[[SummaryRequest], None] | None = None) -> str:
    """One exchange's summary (ModelError if the model fails; ValueError if it answers nothing).

    `prefill` (Settings › Compaction; empty or spaces: none): the start of the model's answer, already written, for
    it to go on from (its placeholders filled, trailing spaces trimmed: some providers refuse them). The summary is
    what the model adds, or the prefill and then that, as written, with `keep_prefill`. When the answer has a
    </think> (a prefill that opens the model's thinking, or thinking left in though asked not to), the summary is
    what follows it, never the thinking; a prefill that opens it and an answer cut short before it ends: none.
    A connection whose model thinks first (a local model's "Let it think"): the prefill starts its thinking (no
    <think> needed), never kept in the summary. Thinking gets room: MAX_TOKENS_THINKING instead of MAX_TOKENS.
    `on_request`: given how it was asked for, and what came back, written or not (SummaryRequest)."""
    connection = connection.model_copy(deep=True)
    connection.params.stop = []  # (stop sequences are for chat replies)
    facts = Facts.of(connection, background=True)  # (for the conditions: conditions.py. Thinking off, if it can be)
    messages = summary_messages(lines, before, instructions=instructions, char=char, user=user, pronouns=pronouns,
                                facts=facts)
    prefill = prepare(prefill, facts, where='Summary prefill (Settings › Compaction)')  # (as sent: comments out...)
    prefill = fill(prefill, char=char, user=user, pronouns=pronouns).rstrip() if prefill.strip() else ''
    if prefill:
        messages.append(Message(role='assistant', content=prefill))
    thinks = connection.thinks_first()  # (a local model's thinking: the prefill starts it, then the summary)
    opens = '<think>' in prefill and '</think>' not in prefill  # (a prefill that opens it, in the answer)
    room = MAX_TOKENS_THINKING if thinks or opens else MAX_TOKENS
    record = SummaryRequest(messages=list(messages), prefill_in=('thinking' if thinks else 'answer') if prefill else '',
                            connection=connection.name, model=connection.model, temperature=TEMPERATURE,
                            max_tokens=room)
    started = time.monotonic()

    def report(**what: object) -> None:
        if on_request is not None:
            on_request(record.model_copy(update={**what, 'seconds': round(time.monotonic() - started, 2)}))

    try:
        reply = await generate_plainly(connection, messages, GenerationParams(temperature=TEMPERATURE,
                                                                              max_tokens=room),
                                       continue_last='prefill' if prefill else False)
    except ModelError as e:
        report(problem=str(e))
        raise
    thought = reply.reasoning
    if prefill and thinks and not thought.startswith(prefill):  # (its thinking started with it)
        thought = prefill + thought
    record = record.model_copy(update=dict(model=reply.model or connection.model, provider=reply.provider,
                                           reasoning=thought, answer=reply.text, finish_reason=reply.finish_reason,
                                           usage=reply.usage))
    text = reply.text
    if '</think>' in text:  # (what's after the thinking: the prefill was part of it, if any)
        text = text.rsplit('</think>', 1)[1]
    elif opens and not thinks:  # (its thinking never ended: cut short, it isn't a summary)
        text = ''
    elif prefill and keep_prefill and not thinks and text.strip():
        text = prefill + text if not text.startswith(prefill) else text
    text = re.sub(r'^\s*(?:\*\*)?summary(?:\*\*)?\s*:\s*', '', text.strip(), flags=re.IGNORECASE).strip()
    if not text:
        problem = 'the model spent all its room thinking, and wrote no summary' if reply.finish_reason == 'length' \
            else 'the model gave an empty answer'
        report(problem=problem)
        raise ValueError(problem)
    report(summary=text)
    return text
