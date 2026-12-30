"""Compaction: in a long chat, the older messages sent as short summaries instead of in full, to make the prompt
smaller, cheaper, and easier for the model to follow (Settings › Compaction; off by default).

    the chat, in the prompt:   [left out: the memories remember it] [summaries] [the last messages, in full]

What's summarized
-----------------
An exchange at a time (exchanges()): one of your messages and all the AI wrote after it, until your next one
(its reply, or more when it continued the scene); the AI's messages before your first one (the greeting) are one
of their own. Once an exchange is older than the last messages kept in full (CompactionSettings.keep_full), a
cheap model summarizes it, in the background (replies.py: after each reply, and when a chat is opened; and while
a reply is written, those it will make old enough, unless their connections would wait on each other): one short
paragraph, with the two summaries before it to know who "she" is and what "the plan" was. Memories still read the
messages themselves. In the request, your messages are your persona's (its name), the AI's are Narrator's: the AI
voices several characters and the world, and the summary names those who act, not the character card. Each with the
day it starts on, as the memory has them: "Mira (day 2): text" (read_as()).

In pieces: an exchange is split at the AI's headers (its day lines, days.py, the same day again too: the prompt's
Header asks for one at the start of each reply, and another when time passes or the place changes), each piece
summarized on its own (pieces()). The first header names what's before it too (your message). The app says when each
happened, from its header, not the model: in the prompt, each part under its label,

    On day 10 at 2:59 PM (Academy Precantatio — Council Chamber Corridor):
    <its summary>

(the day from the day count; the time and the place as the header gives them, if it does: "2:59 PM", "Location: …").
A header that gives either is left out of the text summarized. Summaries written before pieces are kept as they are,
under the label of their exchange's first piece.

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
    {"id": "<conversation id>", "items": {"<fingerprint>": {"text": "...", "messages": ["<id>", ...],
        "parts": [{"day": 10, "time": "2:59 PM", "place": "...", "text": "..."}, ...]}, ...}, "problem": ""}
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
from .days import day_lines, days_of
from .descriptions import without_pictures
from .macros import fill
from .storage import JsonStore, StoredModel

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .connections import Connection
    from .conversations import ChatMessage
    from .days import MessageDays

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
- answer with the summary only, no title, no comments
- convert relative temporal references into absolute in-world dates whenever they can be determined from the source message timestamp (example: "Tomorrow at dusk" on Day 10 → "Day 11 at dusk", "Yesterday morning" on Day 10 → "Day 9 in the morning")'''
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


# --- pieces: an exchange split at the AI's headers ------------------------------------------------------------

# In a header: a time of day ("2:59 PM", "14:05", "9.30 am"), and where ("Location: …", "Place: …")
_TIME = re.compile(r'(?<![\d:.])(\d{1,2})[:.h](\d{2})(?!\d)(?:\s*([AaPp])\.?\s?[Mm]\b\.?)?')
_PLACE = re.compile(r'\b(?:location|place)\s*:\s*([^\]\n]+)', re.IGNORECASE)


@dataclass(frozen=True)
class Piece:
    """A part of an exchange, summarized on its own: from one of the AI's headers to the next (the first takes in
    what's before it too: your message, say). When, as its header says: the app's label, not the summary's."""
    day: int
    time: str = ''                    # as its header gives it ('2:59 PM'; '': none found)
    place: str = ''                   # its header's Location ('': none)
    lines: tuple[str, ...] = ()       # as sent to be summarized: "Mira (day 10): text", the header left out

    @property
    def label(self) -> str:
        return label(self.day, self.time, self.place)


def label(day: int, time: str = '', place: str = '') -> str:
    """'On day 10 at 2:59 PM (Academy — Council Chamber Corridor):'"""
    return f'On day {day}' + (f' at {time}' if time else '') + (f' ({place})' if place else '') + ':'


def _header(text: str, start: int) -> tuple[int, str, str]:
    """The header whose day line starts at `start`: the day line and the lines right after it in brackets
    ("[Location: …]"). Where it ends, its time, its place (those it gives)."""
    end = text.find('\n', start)
    end = len(text) if end < 0 else end
    while end < len(text):
        following = text.find('\n', end + 1)
        following = len(text) if following < 0 else following
        if not text[end + 1:following].strip().startswith('['):
            break
        end = following
    header = text[start:end]
    found = _TIME.search(header)
    time = ''
    if found:
        hours, minutes, half = found.groups()
        time = f'{int(hours)}:{minutes}' + (f' {half.upper()}M' if half else '')
    place = _PLACE.search(header)
    return end, time, place.group(1).strip().rstrip('.,;') if place else ''


def pieces(messages: Sequence[ChatMessage], exchange: Exchange, user: str = '',
           days: Sequence[MessageDays] | None = None) -> list[Piece]:
    """The exchange in pieces, each summarized on its own (and said with its own day, time and place): a new one
    at each of the AI's headers (its day lines, days.py: the same day again too). The first names what's before it
    when that's only your message (a reply that opens with its header); after the AI's own words (a reply that
    forgot to open with one), it starts a piece of its own, and those words keep the day alone. A piece with nothing
    in it (a reply that ends with a header) is left out. A header that gives its time or place is left out of the
    text sent (the label says it); one that gives neither stays in it. `days`: the chat's (days_of())."""
    days = days if days is not None else days_of(messages[:exchange.end])
    names = {'user': user, 'assistant': NARRATOR}
    done: list[Piece] = []
    current: dict = {'day': days[exchange.start].start, 'time': '', 'place': '', 'lines': [], 'headed': False,
                     'theirs': False}

    def add(sender: str, day: int, text: str) -> None:
        if text.strip():
            current['lines'].append(f'{sender} (day {day}): {text.strip()}')
            current['theirs'] = current['theirs'] or sender != names['user']

    for number in range(exchange.start, exchange.end):
        message = messages[number]
        text = without_pictures(message.content)
        sender = names.get(message.role, 'System')
        at, day = 0, days[number].start
        for where, said in day_lines(text) if message.role == 'assistant' else ():
            add(sender, day, text[at:where])
            day = max(day, said)  # (the count only goes forward: days.py)
            end, time, place = _header(text, where)
            if current['lines'] and (current['headed'] or current['theirs']):  # (a new piece)
                done.append(Piece(current['day'], current['time'], current['place'], tuple(current['lines'])))
                current = {'lines': [], 'theirs': False}
            current.update(day=day, time=time, place=place, headed=True)
            at = end if time or place else where
        add(sender, day, text[at:])
    if current['lines'] or not done:
        done.append(Piece(current['day'], current['time'], current['place'], tuple(current['lines'])))
    return done


def read_as(messages: Sequence[ChatMessage], numbers: Sequence[int], user: str,
            days: Sequence[MessageDays] | None = None) -> list[str]:
    """These messages of the chat (by their place in it) as the memory and the summaries read them: "Mira (day 2):
    text", each with its sender (your persona's name, or Narrator for the AI's: it voices several characters) and the
    day it starts on (days.py; one that moves to another day partway is sent whole, its day line where it was).
    `days`: the chat's (days_of()), if known."""
    days = days if days is not None else days_of(messages[:max(numbers, default=-1) + 1])
    names = {'user': user, 'assistant': NARRATOR}
    return [f'{names.get(messages[n].role, "System")} (day {days[n].start}): '
            f'{without_pictures(messages[n].content).strip()}' for n in numbers]


# --- the summaries file ---------------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc)


class SummaryPart(BaseModel):
    """A piece of an exchange (pieces()), summarized: when it was, as its header said, and what happened."""
    day: int = 1
    time: str = ''
    place: str = ''
    text: str

    @property
    def label(self) -> str:
        return label(self.day, self.time, self.place)


class Summary(BaseModel):
    """An exchange's summary: one per piece (`parts`, each with its day, time and place), or, written before the
    pieces, one for the whole of it (`text` alone: said with the label of its first piece, labelled())."""
    text: str = ''        # the parts' texts, one after the other (or the whole exchange's, before parts)
    parts: list[SummaryPart] = Field(default_factory=list)
    messages: list[str] = Field(default_factory=list)  # the exchange's messages (their ids), when it was summarized
    made_at: datetime = Field(default_factory=_now)
    edited: bool = False  # by you (Story so far): never written again over that, unless the messages change

    @classmethod
    def of(cls, parts: Sequence[SummaryPart], **more) -> Summary:
        return cls(text='\n\n'.join(p.text for p in parts), parts=list(parts), **more)

    def labelled(self, first: Piece | None = None) -> list[tuple[str, str]]:
        """(label, text) for each part; a summary from before parts: its text, with the label of the exchange's
        first piece (`first`), if known."""
        if self.parts:
            return [(p.label, p.text) for p in self.parts]
        return [(first.label if first is not None else '', self.text)]

    def shown(self, first: Piece | None = None) -> str:
        """As the prompt has it: each part under its label."""
        return '\n\n'.join(f'{said}\n{text}' if said else text for said, text in self.labelled(first))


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

    def texts(self, messages: Sequence[ChatMessage] | None = None) -> dict[str, str]:
        """Each summary as the prompt has it (Summary.shown()), by its exchange's fingerprint. `messages`: the chat's,
        for the labels of those written before parts (none without)."""
        firsts = firsts_of(messages, self) if messages is not None else {}
        return {key: summary.shown(firsts.get(key)) for key, summary in self.items.items()}


def firsts_of(messages: Sequence[ChatMessage], summaries: Summaries) -> dict[str, Piece]:
    """The first piece of each exchange whose summary is from before parts (for its label), by fingerprint."""
    old = {key for key, summary in summaries.items.items() if not summary.parts}
    if not old:
        return {}
    days = days_of(messages)
    return {e.fingerprint: pieces(messages, e, days=days)[0] for e in exchanges(messages) if e.fingerprint in old}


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
    """The call: the instructions, then the summaries before (for context) and the exchange (a piece of it), as "Name
    (day N): text" (read_as(), pieces()).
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
