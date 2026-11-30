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
messages themselves.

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
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from .connections import GenerationParams, Message, generate_plainly
from .macros import fill
from .storage import JsonStore, StoredModel

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .connections import Connection
    from .conversations import ChatMessage

log = logging.getLogger(__name__)

DEFAULT_INSTRUCTIONS = '''\
You summarize roleplay chats between {{user}} and {{char}}, one exchange at a time. The AI that writes {{char}}'s \
replies reads these summaries instead of the old messages, so they must keep what matters to the story.

Summarize the exchange you're given in one short paragraph: one to three sentences, in the present tense, \
naming {{user}} and the others by name (never "you" or "the user"). Keep who did and said what, decisions, \
promises and plans (with their times and places), names, places, items, and the feelings or relationships that \
changed. Leave out the style, the descriptions and what's said again. Never add anything that isn't in the \
exchange.'''
ANSWER = 'Answer with the summary only: no title, no comments.'  # (always added: the answer is used as it is)

HEADER = 'The story so far, in short (the earlier messages, summarized):'
TEMPERATURE = 0.3
MAX_TOKENS = 1200   # a paragraph, and room to think for models that can't do without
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
    text = '\n\x1e'.join(f'{m.role}\x1f{m.content}' for m in messages)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:32]


# --- the summaries file ---------------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc)


class Summary(BaseModel):
    text: str
    messages: list[str] = Field(default_factory=list)  # the exchange's messages (their ids), when it was summarized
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


# --- writing a summary --------------------------------------------------------------------------------------

def instructions_of(instructions: str) -> str:
    """Your instructions (Settings › Compaction), or the default ones."""
    return instructions.strip() or DEFAULT_INSTRUCTIONS


def summary_messages(lines: Sequence[str], before: Sequence[str], *, instructions: str, char: str, user: str,
                     pronouns: Sequence[str] | None = None) -> list[Message]:
    """The call: the instructions, then the summaries before (for context) and the exchange, as "Name: text"."""
    system = fill(instructions_of(instructions), char=char, user=user, pronouns=pronouns) + '\n\n' + ANSWER
    context = ('What happened just before, already summarized (for context: don\'t repeat it):\n'
               + '\n'.join(f'- {s}' for s in before) + '\n\n') if before else ''
    return [Message(role='system', content=system),
            Message(role='user', content=context + 'The exchange to summarize:\n\n' + '\n\n'.join(lines))]


async def summarize(lines: Sequence[str], before: Sequence[str], *, connection: Connection, instructions: str,
                    char: str, user: str, pronouns: Sequence[str] | None = None) -> str:
    """One exchange's summary (ModelError if the model fails; ValueError if it answers nothing)."""
    connection = connection.model_copy(deep=True)
    connection.params.stop = []  # (stop sequences are for chat replies)
    reply = await generate_plainly(connection, summary_messages(
        lines, before, instructions=instructions, char=char, user=user, pronouns=pronouns),
        GenerationParams(temperature=TEMPERATURE, max_tokens=MAX_TOKENS))
    text = re.sub(r'^\s*(?:\*\*)?summary(?:\*\*)?\s*:\s*', '', reply.text.strip(), flags=re.IGNORECASE).strip()
    if not text:
        raise ValueError('the model spent all its room thinking, and wrote no summary' if reply.finish_reason ==
                         'length' else 'the model gave an empty answer')
    return text
