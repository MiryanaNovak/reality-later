"""The memory of a chat: what the AI keeps of the story, written from the messages as they leave the prompt.

What it holds (MemoryState)
---------------------------
- the state of {{user}} (your persona): the fields the character's card names (fields.py), else Clothing, Condition and
  Carrying (DEFAULT_FIELDS); their values when a chat starts, the card's or the chat's own (Memory.start);
- the characters met: one line each, under the name you know them by;
- the open plotlines: what drives the story, each with an id, where it stands and who's in it (MAX_PLOTLINES at most,
  softly); a plotline that ends becomes an event;
- people: one entry per character, updated in place, with keys (their name, other names, titles);
- events: what happened that matters, one per development, each with its day (days.py).

How it's written
----------------
A message is always in the prompt (in full, or in short with compaction) or in the memory, never neither: the
memory reads the messages the prompt's cut will drop next a little before it does, and they leave the prompt once
it has read them (prompts.py: the cut is where its reading stopped). To make a whole batch (to_read(): BATCH_MIN to
BATCH_MAX tokens), it takes more of them out early, never from the newest half of the prompt. After each reply,
and when a chat is opened (to catch up on one that had left messages out before), in the background; never the
AI's last reply while you can still change it. An update that fails, or that you stop, pauses the memory
(Memory.paused, kept in its file): no update starts by itself until you retry (the chat's Retry), and the chat says
why meanwhile, even after the app restarts. Replies go on without what it hasn't read. One that failed because the
chat or the memory changed under it (MemoryConflict: messages deleted meanwhile, say) doesn't pause it.

Each batch is one request to the memory connection (Settings › Memory), in the background: the chat goes on
meanwhile. The request (memory_request()) holds the instructions (yours, Settings › Memory, or DEFAULT_INSTRUCTIONS:
with the memory instructions of the chat's prompt modules, and the answer's shape), the memory so far (the people the
messages name, the last events), and the messages, labelled with the day each starts on; then the prefill, if
Settings › Memory has one: the start of the model's message, as the prompt's prefill is sent (or of its thinking, for
a model that thinks first). The answer is JSON in a fixed shape (schema()): enforced where the connection allows it
(unless Settings › Memory says not to), checked anyway (changes_from()). Thinking helps a lot here, and takes room:
DEFAULT_MAX_TOKENS.

Steps, and going back
---------------------
Each batch makes a step (MemoryStep) that keeps what it changed (MemoryChanges), not a copy of everything: the memory
at any point is its steps replayed from the start (replay()). So:
- deleting messages drops the steps that read any of them, and those after (they built on them);
- a fork keeps the steps that read only messages it has (conversations.py);
- editing a message changes nothing.
A step is in effect once the first message it read has left the prompt (in_effect()); one that hasn't was read ahead
(memory written before it only read messages that had left), or its messages came back (a bigger prompt, say).
The chat's Memory page shows it all (ui/memories_page.py).

In the prompt (prompts.py), from the first reply: the memory as of where the chat starts in it (the steps in effect),
in a section of its own (prompt_section(): the prompt's Memory text, or MEMORY_SECTION), framed as where things
stood before the messages below: the state about you, the characters met and the open plotlines, every heading
there even empty (an empty list says something too); then the people the last messages name or come close to in
meaning, and the past events close in meaning to them (vector search: vectors.py; without it, the last few events),
as many as the memory's room holds (recall()). Your edits (the Memory page: MemoryEdit) are kept in its history,
among the updates, to undo, and count right away (replay()). Your state at the chat's start: the card's starting values (fields.py),
and the chat's own, which win (Memory.start, set on the Memory page); the memory goes on from it. Fields in the status
line take the values of the last status line a batch reads, whatever the answer says (fields.last_status()).

Each request is kept too, answered or not (MemoryRequest): what was sent, the model's thinking and its answer as they
came, and what came of it; the last KEEP_REQUESTS of a chat, to see on its Memory page, or from the chat when an update
fails. Deleting messages deletes the requests that read them.

    data/conversations/memory/<conversation id>.json
    data/conversations/memory-requests/<conversation id>/<request id>.json

The memory before this one (data/conversations/memories/) isn't used anymore: its files are left as they were.
"""
from __future__ import annotations

import json
import math
import re
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from .conditions import Facts, prepare
from .connections import Message, UpstreamBody, Usage
from .fields import DEFAULT_FIELDS, StateField, instruction_of
from .lore import key_matches
from .macros import fill
from .storage import JsonStore, StoredModel
from .tokens import estimate

if TYPE_CHECKING:
    from .conversations import ChatMessage

DEFAULT_TEMPERATURE = None     # the model's own (thinking models do worse cooled down)
DEFAULT_MAX_TOKENS = 32_000    # thinking included: a busy batch took 11,000 to 16,000 (tried with GLM 5.3)
BATCH_MIN = 3_000              # tokens of chat: read once the oldest unread messages add up to this
BATCH_MAX = 4_000              # and so much at most in one request
MAX_PLOTLINES = 8              # open at once, asked for (the model may go past)
RECENT_EVENTS = 12             # the last events, shown with a batch (until they're chosen by meaning)
RECALLED_EVENTS = 6            # past events in a prompt, at most: those closest in meaning to the last messages
RECALLED_LAST = 4              # ... or, without vector search, the last ones
RECALLED_PEOPLE = 3            # people in a prompt by meaning alone, at most (those the messages name: all)

FOLDER = 'memory'              # under data/conversations
REQUESTS_FOLDER = 'memory-requests'
KEEP_REQUESTS = 30             # a chat's last requests kept (MemoryRequest)
OLD_FOLDER = 'memories'        # the memory before this one's (left as it was)

# --- what's kept -----------------------------------------------------------------------------

class Person(BaseModel):
    id: int
    name: str
    keys: list[str] = Field(default_factory=list)  # their name first, then other names and titles
    text: str = ''


class Acquaintance(BaseModel):
    """A character met: under the name you know them by, and who they are to you."""
    name: str
    who: str = ''


class Plotline(BaseModel):
    id: int
    title: str
    status: str = ''
    involves: list[str] = Field(default_factory=list)


class Event(BaseModel):
    id: int
    day: int      # 0: before day 1, `when` says when ("two weeks before Day 1")
    title: str
    text: str = ''
    when: str = ''

    @property
    def said_when(self) -> str:
        """'Day 3', or when before day 1."""
        return said_when(self.day, self.when)


def said_when(day: int, when: str = '') -> str:
    return f'Day {day}' if day > 0 else when or 'Before day 1'


class MemoryState(BaseModel):
    """The memory at one point: after so many steps."""
    state: dict[str, Any] = Field(default_factory=dict)  # by field key: text, a whole number, true/false
    met: list[Acquaintance] = Field(default_factory=list)
    plotlines: list[Plotline] = Field(default_factory=list)  # the open ones
    people: list[Person] = Field(default_factory=list)
    events: list[Event] = Field(default_factory=list)
    # The highest ids given so far: new ones never take an id that was used (a closed plotline's, say)
    last_plotline_id: int = 0
    last_person_id: int = 0
    last_event_id: int = 0


class NewEvent(BaseModel):
    day: int      # 0: before day 1 (when)
    title: str
    text: str = ''
    when: str = ''


class MetChange(BaseModel):
    name: str
    who: str = ''
    was: str | None = None  # the name it had in the list, for a rename or a new line


class StatusChange(BaseModel):
    id: int
    status: str = ''                     # its new status ('': as it was)
    involves: list[str] | None = None    # who's involved now, all of them (None: as it was)


class Ending(BaseModel):
    id: int
    ending: str
    day: int  # its event's


class MemoryChanges(BaseModel):
    """What one step changed: the answer, checked, with the new ids given (replayed as it is)."""
    events: list[NewEvent] = Field(default_factory=list)
    people: list[Person] = Field(default_factory=list)       # new ones (an id never used) and updated ones (whole)
    met: list[MetChange] = Field(default_factory=list)
    opened: list[Plotline] = Field(default_factory=list)
    updated: list[StatusChange] = Field(default_factory=list)
    closed: list[Ending] = Field(default_factory=list)
    state: dict[str, Any] = Field(default_factory=dict)      # the fields it changed, by key

    def summary(self, before: MemoryState, fields: Sequence[StateField] = DEFAULT_FIELDS) -> str:
        """'2 events, 1 new person, 1 plotline opened, Condition changed' ('' for nothing)."""
        known = {p.id for p in before.people}
        new_people = sum(p.id not in known for p in self.people)
        names = {f.key: f.name for f in fields}
        parts = [
            _count(len(self.events), 'event'),
            _count(new_people, 'new person', 'new people'),
            _count(len(self.people) - new_people, 'person updated', 'people updated'),
            _count(sum(m.was is None for m in self.met), 'character met', 'characters met'),
            _count(len(self.opened), 'plotline opened', 'plotlines opened'),
            _count(len(self.updated), 'plotline moved on', 'plotlines moved on'),
            _count(len(self.closed), 'plotline ended', 'plotlines ended'),
            *(f'{names.get(k, k)} changed' for k in self.state),
        ]
        return ', '.join(p for p in parts if p)


def _count(n: int, one: str, many: str = '') -> str:
    return '' if not n else f'1 {one}' if n == 1 else f'{n} {many or one + "s"}'


def _now() -> datetime:
    return datetime.now(timezone.utc)


class MemoryStep(BaseModel):
    """One batch read: the first and last messages it read (ids), and what it changed."""
    first: str
    last: str
    count: int = 0  # how many messages it read
    created_at: datetime = Field(default_factory=_now)
    changes: MemoryChanges = Field(default_factory=MemoryChanges)
    notes: list[str] = Field(default_factory=list)  # what in the answer couldn't be used, and why
    request: str = ''  # the id of the request it came from (MemoryRequest; '': from before they were kept)


def request_id(when: datetime) -> str:
    """A request's id, from when it was made: in order, by name."""
    return when.strftime('%Y%m%d-%H%M%S-%f')


class MemoryRequest(StoredModel):
    """One batch of the memory as it was asked for, and what came back, used or not: to see what the model was given,
    what it thought and what it wrote (the Memory page). One file per request, by when it was made."""
    name: str = Field('', exclude=True)  # (StoredModel's: unused)
    made_at: datetime = Field(default_factory=_now)
    reading: list[str] = Field(default_factory=list)  # the ids of the messages it read
    batch: int = 1                # which batch of its update (from 1), of how many
    batches: int = 1
    messages: list[Message] = Field(default_factory=list)  # as sent: the instructions, then the material
    shape: dict[str, Any] = Field(default_factory=dict)   # the answer's JSON schema
    prefill_in: Literal['', 'answer', 'thinking'] = ''     # the prefill (the last message): the start of which
                                                           # ('': none)
    shape_enforced: bool = True   # the server was asked to hold the answer to its shape (and didn't refuse)
    shape_refused: str = ''       # why the server wouldn't enforce it (asked again without: the answer was checked)
    connection: str = ''          # its name
    model: str = ''               # the model asked for; answered_by: the one that answered, as the server said
    answered_by: str = ''
    provider: str = ''            # (OpenRouter's)
    temperature: float | None = None
    max_tokens: int | None = None
    reasoning: str = ''           # the model's thinking, as it showed it (none: '')
    answer: str = ''              # what it wrote, as it came
    finish_reason: str = ''       # 'stop'; 'length': cut off at max_tokens
    usage: Usage | None = None
    request_id: str = ''          # the server's
    seconds: float = 0
    answered: bool = False        # an answer came (even an empty one)
    outcome: str = ''             # what the memory took from it ('' for nothing new); see problem
    notes: list[str] = Field(default_factory=list)  # what in the answer couldn't be used, and why
    problem: str = ''             # why the memory wasn't updated from it ('': it was)
    # With the connection's "Keep what OpenRouter sends the provider": what the app sent OpenRouter, and what it
    # sent each provider it tried (connections.Reply), even for a request that failed, as far as it went
    sent: dict[str, Any] | None = None
    upstream: list[UpstreamBody] = Field(default_factory=list)

    def took(self, reply: Any, seconds: float) -> None:
        """The answer that came (a connections.Reply)."""
        self.answered = True
        self.answer, self.reasoning, self.finish_reason = reply.text, reply.reasoning, reply.finish_reason
        self.usage, self.request_id, self.seconds = reply.usage, reply.request_id, round(seconds, 2)
        self.answered_by, self.provider = reply.model, reply.provider
        self.sent, self.upstream = reply.sent, reply.upstream

    def model_post_init(self, context: Any, /) -> None:
        if not self.id:
            self.id = request_id(self.made_at)


def apply_changes(before: MemoryState, changes: MemoryChanges) -> MemoryState:
    """The memory after a step (`before` stays as it was)."""
    after = before.model_copy(deep=True)
    for person in changes.people:
        found = next((p for p in after.people if p.id == person.id), None)
        if found is None:
            after.people.append(person.model_copy(deep=True))
        else:
            found.name, found.keys, found.text = person.name, list(person.keys), person.text
        after.last_person_id = max(after.last_person_id, person.id)
    for change in changes.met:
        named = (change.was or change.name).casefold()
        found = next((m for m in after.met if m.name.casefold() == named), None)
        if found is None:
            after.met.append(Acquaintance(name=change.name, who=change.who))
        else:
            found.name, found.who = change.name, change.who
    for event in changes.events:
        after.last_event_id += 1
        after.events.append(Event(id=after.last_event_id, **event.model_dump()))
    for change in changes.updated:
        for plotline in after.plotlines:
            if plotline.id == change.id:
                plotline.status = change.status or plotline.status
                if change.involves is not None:
                    plotline.involves = list(change.involves)
    for ending in changes.closed:  # (it becomes an event)
        plotline = next((p for p in after.plotlines if p.id == ending.id), None)
        if plotline is None:
            continue
        after.plotlines.remove(plotline)
        after.last_event_id += 1
        after.events.append(Event(id=after.last_event_id, day=ending.day, title=f'{plotline.title}: how it ended',
                                  text=ending.ending))
    for plotline in changes.opened:
        after.plotlines.append(plotline.model_copy(deep=True))
        after.last_plotline_id = max(after.last_plotline_id, plotline.id)
    after.state.update(changes.state)
    return after


EditKind = Literal['state', 'met', 'plotline', 'ending', 'person', 'event']


class MemoryEdit(BaseModel):
    """One of your edits (the Memory page): kept in the memory's history, replayed in its place among the updates
    (after the first `after` of them), to undo.

    kind      target                                item: what it is now (None: deleted)
    state     the field's key                       {"value": ...} (None: not known)
    met       their name in the list (new: theirs)  {"name", "who"}
    plotline  its id                                {"title", "status", "involves"}
    ending    the plotline's id                     {"ending", "day", "when"}: it ends, an event (its id: `new_id`)
    person    their id                              {"name", "keys", "text"}
    event     its id                                {"day", "when", "title", "text"}

    A new plotline, person or event (`new`) has an id of its own from the start (`target`), kept even once undone:
    the ids after it don't move (vectors, and your other edits, know them by it)."""
    after: int = 0                   # the updates before it
    kind: EditKind
    target: str = ''
    item: dict[str, Any] | None = None
    new: bool = False                # it adds (a plotline, person, event or character met)
    new_id: int = 0                  # an ending's event's id
    title: str = ''                  # what it did, in words: 'Event "The ambush" changed'
    undone: bool = False
    created_at: datetime = Field(default_factory=_now)


def _edit_id(edit: MemoryEdit) -> int:
    return int(edit.target) if edit.target.isdigit() else -1


def edit_applies(state: MemoryState, edit: MemoryEdit) -> bool:
    """Whether what it changes is there (where it's replayed): not once the update that made it is undone, say."""
    if edit.new or edit.kind == 'state':
        return True
    if edit.kind == 'met':
        return any(m.name.casefold() == edit.target.casefold() for m in state.met)
    found = {'plotline': state.plotlines, 'ending': state.plotlines, 'person': state.people,
             'event': state.events}[edit.kind]
    return any(x.id == _edit_id(edit) for x in found)


def apply_edit(before: MemoryState, edit: MemoryEdit) -> MemoryState:
    """The memory after one of your edits (`before` stays as it was). One undone changes nothing, but its new ids
    stay taken; one that doesn't apply (edit_applies()) changes nothing either."""
    after = before.model_copy(deep=True)
    number, item = _edit_id(edit), edit.item
    taken = edit.new_id if edit.kind == 'ending' else number if edit.new else 0
    if attr := {'plotline': 'last_plotline_id', 'person': 'last_person_id', 'event': 'last_event_id',
                'ending': 'last_event_id'}.get(edit.kind) if taken > 0 else None:
        setattr(after, attr, max(getattr(after, attr), taken))  # (taken, undone or not)
    if edit.undone or not edit_applies(before, edit):
        return after
    if edit.kind == 'state':
        if item is None:
            after.state.pop(edit.target, None)
        else:
            after.state[edit.target] = item.get('value')
    elif edit.kind == 'met':
        found = next((m for m in after.met if m.name.casefold() == edit.target.casefold()), None)
        if item is None:
            after.met = [m for m in after.met if m is not found]
        elif found is None:
            after.met.append(Acquaintance(name=item['name'], who=item.get('who', '')))
        else:
            found.name, found.who = item['name'], item.get('who', '')
    elif edit.kind == 'ending':  # (as when the memory ends one: it becomes an event)
        plotline = next(p for p in after.plotlines if p.id == number)
        after.plotlines.remove(plotline)
        if item is not None:
            after.events.append(Event(id=edit.new_id, day=item.get('day', 0), when=item.get('when', ''),
                                      title=f'{plotline.title}: how it ended', text=item.get('ending', '')))
    else:
        kind = {'plotline': Plotline, 'person': Person, 'event': Event}[edit.kind]
        found_in: list = {'plotline': after.plotlines, 'person': after.people, 'event': after.events}[edit.kind]
        index = next((i for i, x in enumerate(found_in) if x.id == number), None)
        if item is None:
            if index is not None:
                del found_in[index]
        elif index is None:
            found_in.append(kind(**{**item, 'id': number}))
        else:
            found_in[index] = kind(**{**item, 'id': number})
    return after


def replay(steps: Sequence[MemoryStep], start: dict[str, Any] | None = None, edits: Sequence[MemoryEdit] = (),
           count: int | None = None) -> MemoryState:
    """The memory after these steps and your edits, each in its place, from nothing but your state at the start
    (`start`: Memory.start). `count`: only the first so many steps (those in effect: in_effect()); your edits all
    count, even those after a step that doesn't yet (what one changes may not be there yet: then it doesn't apply)."""
    count = len(steps) if count is None else count
    state = MemoryState(state=dict(start or {}))
    waiting = sorted(edits, key=lambda e: e.after)  # (stable: in the order made)
    for number, step in enumerate(steps):
        while waiting and waiting[0].after <= number:
            state = apply_edit(state, waiting.pop(0))
        if number < count:
            state = apply_changes(state, step.changes)
    for edit in waiting:
        state = apply_edit(state, edit)
    return state


class Pause(BaseModel):
    """Why the memory waits for you to retry (Memory.paused): its last update failed, or you stopped it."""
    stopped: bool = False   # you stopped it (else it failed)
    error: str = ''         # why it failed
    request: str = ''       # its request (MemoryRequest), to see
    at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class Memory(StoredModel):
    """A conversation's memory: data/conversations/memory/<conversation id>.json"""
    name: str = Field('', exclude=True)  # from StoredModel; unused
    steps: list[MemoryStep] = Field(default_factory=list)
    start: dict[str, Any] = Field(default_factory=dict)  # your state when the chat starts, by field key (yours to
    #                                                      set, on the Memory page: not known, if not there)
    paused: Pause | None = None  # the last update failed, or you stopped it: none starts by itself until you retry
    edits: list[MemoryEdit] = Field(default_factory=list)  # yours (the Memory page), in the order made

    @property
    def read_until(self) -> str:
        """Id of the last message read ('' for none yet)."""
        return self.steps[-1].last if self.steps else ''

    def started(self, defaults: dict[str, Any] | None = None) -> dict[str, Any]:
        """Your state when the chat starts: `defaults` (the card's: fields.starts()), the chat's own over them."""
        return {**(defaults or {}), **self.start}

    def now(self, defaults: dict[str, Any] | None = None) -> MemoryState:
        """The memory after every step (those read ahead too) and your edits. `defaults`: the starting values
        (started())."""
        return replay(self.steps, self.started(defaults), self.edits)

    def after(self, count: int, defaults: dict[str, Any] | None = None) -> MemoryState:
        """The memory after its first `count` steps (those in effect, say: in_effect()), and your edits (they count
        right away: replay())."""
        return replay(self.steps, self.started(defaults), self.edits, count)

    def edit(self, edit: MemoryEdit) -> None:
        """Keep one of your edits, after the updates so far."""
        edit.after = len(self.steps)
        self.edits = [*self.edits, edit]

    @property
    def edits_seen(self) -> list[tuple[datetime, bool]]:
        """Your edits, as a memory update compares them before and after it asks (replies.py): changed meanwhile?"""
        return [(e.created_at, e.undone) for e in self.edits]

    def in_effect(self, message_ids: Sequence[str], left_out: int) -> int:
        """How many steps are in effect: those whose first message has left the prompt (`left_out`: how many of the
        chat's messages, whose ids are `message_ids`, have). The others were read ahead."""
        where = {m: i for i, m in enumerate(message_ids)}
        return sum(1 for step in self.steps if where.get(step.first, len(message_ids)) < left_out)

    def forget(self, deleted: set[str]) -> bool:
        """Drop the steps that read deleted messages, and those after (returns whether any were)."""
        cut = next((k for k, s in enumerate(self.steps) if s.first in deleted or s.last in deleted), None)
        if cut is None:
            return False
        self.steps = self.steps[:cut]
        for edit in self.edits:  # (yours stay, after the updates left: those whose things are gone don't apply)
            edit.after = min(edit.after, cut)
        return True

    def until(self, message_ids: Sequence[str], *, new_id: str) -> Memory:
        """For a copy of the chat with only these messages (a fork, whose id is `new_id`): the steps that read only
        messages it has."""
        have = set(message_ids)
        kept = []
        for step in self.steps:
            if step.first not in have or step.last not in have:
                break
            kept.append(step.model_copy(deep=True))
        edits = [e.model_copy(deep=True) for e in self.edits if e.after <= len(kept)]  # (made where the fork is)
        return Memory(id=new_id, steps=kept, start=dict(self.start), edits=edits)


class MemoryStore:
    """One memory file per conversation."""

    def __init__(self, folder: str | Path) -> None:
        self._store = JsonStore(Path(folder), Memory.model_validate)
        self.folder = self._store.folder

    def get(self, conversation_id: str) -> Memory:
        """The conversation's memory (an empty one if there's none yet, or its file is broken)."""
        try:
            found = self._store.get(conversation_id)
        except ValueError:
            found = None
        return found or Memory(id=conversation_id)

    def save(self, memory: Memory) -> None:
        self._store.save(memory)

    def flush(self) -> None:
        self._store.flush()

    def delete(self, conversation_id: str) -> None:
        self._store.delete(conversation_id)

    def exists(self, conversation_id: str) -> bool:
        return self._store.exists(conversation_id)

    def forget(self, conversation_id: str, deleted_ids: Sequence[str]) -> None:
        if not self.exists(conversation_id):
            return
        memory = self.get(conversation_id)
        if memory.forget(set(deleted_ids)):
            self.save(memory)


# --- what to read ------------------------------------------------------------------------------

class MemoryCallError(Exception):
    """The memory couldn't be written: the message says why."""


class MemoryConflict(MemoryCallError):
    """The chat or the memory changed while it was written (messages deleted meanwhile, say): it goes on after the
    next reply, as usual (not a reason to pause it)."""


def to_read(messages: Sequence[ChatMessage], memory: Memory, *, wanted: int, limit: int, until: int,
            ends: set[int] | None = None, cost=lambda m: estimate(m.content)) -> list[list[ChatMessage]]:
    """The batches to read now, the oldest first (see the notes at the top). Nothing unless some of the messages the
    prompt will drop soon (those before index `wanted`) aren't read yet; then those, and the messages after them up to
    a whole batch (BATCH_MIN), which leave the prompt early: up to index `limit` at most, and where an exchange ends
    if `ends` (with compaction: the summaries go by exchanges). In batches of BATCH_MAX at most, about even. Never
    from index `until` on (the AI's last reply, while it can still change)."""
    ids = [m.id for m in messages]
    start = ids.index(memory.read_until) + 1 if memory.read_until in ids else 0
    stop = min(limit, until, len(messages))
    end = min(wanted, stop)
    if start >= end:
        return []
    total = sum(cost(m) for m in messages[start:end])
    while end < stop and (total < BATCH_MIN or (ends is not None and end not in ends)):
        total += cost(messages[end])
        end += 1
    count = math.ceil(total / BATCH_MAX) if total else 1
    even = math.ceil(total / count) if total else 0
    batches: list[list[ChatMessage]] = [[]]
    size = 0
    for message in messages[start:end]:
        if batches[-1] and size + cost(message) > (even if len(batches) < count else BATCH_MAX):
            batches.append([])
            size = 0
        batches[-1].append(message)
        size += cost(message)
    return batches


# --- the request ---------------------------------------------------------------------------------

# The instructions of each request, unless you wrote yours (Settings › Memory). {{fields}}, {{modules}} and {{shape}}:
# the parts the app writes (memory_instructions()).
DEFAULT_INSTRUCTIONS = """\
You keep the memory of a long roleplay between {{user}} and Narrator. Narrator voices every other character and \
describes the world. You read messages that have left the AI's view and record important new information.

Each message starts with its sender, {{user}} or Narrator, and the day it starts on. A Narrator line starting with \
"Day N" begins a new day.

GENERAL RULES

- Attribute words and actions to the characters responsible for them, not to Narrator.
- Name characters instead of using pronouns.
- Preserve established proper names of characters, places, organizations, groups and abilities instead of replacing \
them with generic descriptions.
- Understand irony, sarcasm and rhetorical questions according to their intended meaning.
- Record only information established by the messages. Preserve uncertainty: suspected, reported or alleged facts \
must not become confirmed facts. Never guess or invent.
- For EVENTS and PEOPLE, omit facts already established in the scenario, {{user}}'s description, characters' \
descriptions, lore books or existing memories. Record new developments involving those facts.
- Express times relative to the numbered days ("on day 3", "by day 8", "two weeks before day 1"), never as "today", \
"tomorrow" or "two weeks ago".
- Categories are independent. Information may appear in multiple categories when it satisfies their respective \
requirements.

Write the following categories in order.

EVENTS

- Record meaningful developments: revelations, discoveries, decisions, agreements, promises, threats, conflicts, \
outcomes and changes in relationships or circumstances.
- Also record newly revealed background information about {{user}}, including personal history, motivations and \
abilities, even when the events described occurred before the roleplay began.
- Write one event per development so that each can be retrieved independently. Do not write one event per message \
or reproduce the back-and-forth of a conversation.
- Preserve the exact terms of agreements, promises and threats: who gets what and under which conditions.
- day: the day the event happened. If before Day 1, write a relative time before Day 1 ("two weeks before Day 1", \
"one year before Day 1").
- text: one to three sentences in the present tense describing who does what, where, and why if known.
- title: a few words identifying the development.
- Omit routine actions, conversational details and developments already recorded in past events or where things \
stood.

PEOPLE

- Record new lasting facts about characters other than {{user}}: identity, appearance, role, abilities, knowledge, \
enduring motivations, established relationships and standing with {{user}}.
- When uncertain whether a fact is lasting, omit it.
- Do not record temporary actions, immediate intentions, passing moods or momentary attitudes. These belong in \
EVENTS or PLOTLINES when relevant.
- A greeting or brief encounter does not by itself establish a lasting relationship.
- Omit characters about whom the messages establish no new lasting facts.
- To update an existing character, provide its id and the complete revised text, preserving previous facts that \
remain valid.
- For a character without an existing entry, use id null.
- name: the character's name.
- keys: established alternative names, nicknames, and unique titles. The character's name is already a key. Do not \
include it again. Exclude generic roles. Return an empty array when no qualifying keys exist.

CHARACTERS MET

- Record characters who directly interact with {{user}} through speech or actions and are not already in the list.
- Mere proximity, observation, being pointed out or being mentioned does not count as interaction.
- When uncertain whether an interaction occurred, omit the character.
- Omit characters merely mentioned, depicted elsewhere or whose presence {{user}} could only hypothetically \
perceive.
- Omit unnamed characters whose only interaction is performing a routine service.
- Use the name provided by the story, even when it appears only in narration. Use a descriptive name such as "the \
hooded stranger" only when the story explicitly establishes that {{user}} does not know the character's identity.
- who: one short line identifying who the character is in relation to {{user}}. Do not describe the circumstances \
of the meeting.
- For a character whose name is revealed or whose existing description changes, provide the current name and use \
was for the previous name.
- For a new character, use was null.
- Do not update an existing entry unless the information it contains has changed.

PLOTLINES

Plotlines track established, unresolved objectives, obligations, conflicts, threats and mysteries.

Routine procedures, immediate tasks and intermediate steps are not independent plotlines. Record them as events or \
milestones of an existing plotline.

- open: a new unresolved thread established by the messages. Record the larger objective or conflict, not its \
immediate next step. Do not open threads based solely on hints, speculation or possible future developments.
  - title: a short name identifying the thread.
  - status: its current situation.
  - involves: the characters involved.

- update: an existing open plotline whose situation or involved characters have changed.
  - id: the existing plotline's id.
  - status: its complete new status, preserving relevant unresolved details.
  - involves: the complete list of characters currently involved, including {{user}} when applicable. Preserve \
existing participants unless their involvement has ended.
  - Challenges, agreements, fights and other milestones within an existing plotline belong in its status rather \
than in a new plotline.

- close: an existing plotline whose underlying objective, conflict or obligation has been resolved or explicitly \
abandoned. Provide its id and how it ended.
  - Reaching a milestone does not close a plotline if its underlying stakes remain unresolved.
  - A plotline that goes quiet stays open.

- When uncertain whether to open a plotline, do not open it.
- When uncertain whether to close a plotline, keep it open.
- Maintain at most {max_plotlines} open plotlines. Update an existing related plotline instead of opening a \
separate one when they concern the same underlying issue.
- If the limit is reached, record otherwise relevant developments in EVENTS instead of merging unrelated plotlines.

STATE

Record {{user}}'s state as of the end of these messages.

- Compare each field exclusively against its previous value in "Where things stood".
- Ignore whether the information also appears in the persona, scenario, lore books or other memories.
- An unknown value becoming known counts as a change.
- If the messages establish a new or different value, provide the complete new value. Otherwise return null.
- Never infer a change from the absence of information.

For each field, provide its complete new value if it changed, otherwise null.

{{fields}}

{{modules}}

EXTRACTION PROCEDURE

Apply each category's rules independently.
Use the stated defaults for ambiguous cases.
Minor omissions are preferable to speculation.
Keep reasoning brief and write the JSON only once.

Answer with JSON only, in this shape:

{{shape}}""".replace('{max_plotlines}', str(MAX_PLOTLINES))

# Where the parts the app writes go in the instructions, and what goes at the end without them
_PART = re.compile(r'\{\{\s*(fields|modules|shape)\s*\}\}', re.IGNORECASE)
SHAPE_AT_END = 'Answer with JSON only, in this shape:'
# After a field in the status line: replies end with its exact value (fields.py), which the app takes in any case.
STATUS_HINT = 'Its exact value is in the status line at the end of the narrator\'s replies: take it from the last one.'

MATERIAL = """\
# {char} and the story
{scenario}

# {user}, played by the user
{persona}
{lore}
# Where things stood
## {user}
{state}

## Characters met
{met}

## Open plotlines
{plotlines}

# People
{people}

# Past events
{events}

# Messages to remember
{messages}"""


def _nullable(types: list[str], enum: list | None = None) -> dict:
    schema: dict = {'type': types}
    if enum is not None:
        schema['enum'] = [*enum, None]
    return schema


def _obj(properties: dict) -> dict:
    """An object whose every key is required, nothing else allowed: what strict schema modes ask."""
    return {'type': 'object', 'properties': properties, 'required': list(properties), 'additionalProperties': False}


def _array(items: dict, *, none: bool = False) -> dict:
    """A list; `none`: of ids there are none of, so an empty one only."""
    schema: dict = {'type': 'array', 'items': items}
    if none:
        schema['maxItems'] = 0
    return schema


BEFORE_DAY_1 = 'Relative time before Day 1, e.g. two weeks before Day 1.'
TYPES = {'text': ['string', 'null'], 'number': ['integer', 'null'], 'yes/no': ['boolean', 'null'],
         'choice': ['string', 'null']}


def schema(state: MemoryState, *, days: Sequence[int], fields: Sequence[StateField] = DEFAULT_FIELDS,
           people: Sequence[Person] = ()) -> dict:
    """The answer's shape, as a JSON schema: its days, ids and plotlines are those it can name. `people`: those shown
    (their ids). An event's day: one up to the last of these messages, or, before day 1, how long before."""
    person_ids = [p.id for p in people]
    plotline_ids = [p.id for p in state.plotlines]
    met_names = [m.name for m in state.met]
    plotline_id = {'type': 'integer', 'enum': plotline_ids} if plotline_ids else {'type': 'integer'}
    return _obj({
        'events': _array(_obj({'day': {'anyOf': [
                                   {'type': 'integer', 'minimum': 1, 'maximum': max(days, default=1)},
                                   {'type': 'string', 'description': BEFORE_DAY_1}]},
                               'text': {'type': 'string'}, 'title': {'type': 'string'}})),
        'people': _array(_obj({'id': _nullable(['integer', 'null'], person_ids) if person_ids else {'type': 'null'},
                               'name': {'type': 'string'}, 'text': {'type': 'string'},
                               'keys': {'type': 'array', 'items': {'type': 'string'}}})),
        'met': _array(_obj({'name': {'type': 'string'},
                            'was': _nullable(['string', 'null'], met_names) if met_names else {'type': 'null'},
                            'who': {'type': 'string'}})),
        'plotlines': _obj({
            'open': {**_array(_obj({'title': {'type': 'string'}, 'status': {'type': 'string'},
                                    'involves': {'type': 'array', 'items': {'type': 'string'}}})),
                     'maxItems': MAX_PLOTLINES},
            'update': _array(_obj({'id': plotline_id, 'status': {'type': 'string'},
                                   'involves': {'type': 'array', 'items': {'type': 'string'}}}), none=not plotline_ids),
            'close': _array(_obj({'id': plotline_id, 'ending': {'type': 'string'}}), none=not plotline_ids),
        }),
        'state': _obj({f.key: _field_schema(f) for f in fields}),
    })


def _field_schema(field: StateField) -> dict:
    """A field's value: of its type, or null (unchanged); a number within its limits, a choice among its choices."""
    found = _nullable(TYPES[field.type], field.choices if field.type == 'choice' else None)
    if field.type == 'number':
        limits = {k: v for k, v in (('minimum', field.minimum), ('maximum', field.maximum)) if v is not None}
        if limits:  # (on the integer alone: null stays allowed)
            found = {'anyOf': [{'type': 'integer', **limits}, {'type': 'null'}]}
    return found


def mentioned(people: Sequence[Person], texts: Sequence[str]) -> list[Person]:
    """The people whose name or keys are in these texts (as whole words, case aside)."""
    joined = '\n'.join(texts)
    return [p for p in people if any(key_matches(k, joined) for k in [p.name, *p.keys] if k.strip())]


def shown_value(value: Any) -> str:
    """A field's value, as said: not there, not known; empty, none (a condition that has ended)."""
    if value is None:
        return '(not known yet)'
    if value == '':
        return 'none'
    if isinstance(value, bool):
        return 'yes' if value else 'no'
    return str(value)


# --- in the prompt (prompts.py) -----------------------------------------------------------------------------------

MEMORY_SECTION = """\
Where things stood before the messages below, as the story's memory keeps it. The messages below came after: \
where they differ, they're right. Someone not among the characters met and not met in the messages below, \
{{user}} hasn't met yet.

{{user}}:
{{state}}

Characters {{user}} has met:
{{met}}

Open plotlines:
{{plotlines}}

What's known of people in the scene:
{{people}}

Past events that may matter now:
{{events}}"""
_SECTION_PART = re.compile(r'\{\{\s*(state|met|plotlines|people|events)\s*\}\}', re.IGNORECASE)


def event_text(event: Event) -> str:
    """What's vectorized of an event (vectors.py): its title, then what happened."""
    return f'{event.title}\n{event.text}'.strip()


def person_text(person: Person) -> str:
    """What's vectorized of a person: their names, then what's known of them."""
    return '\n'.join([', '.join(dict.fromkeys([person.name, *person.keys])), person.text]).strip()


def memory_texts(state: MemoryState) -> dict[tuple[str, int], str]:
    """What vector search compares, by ('event', id) and ('person', id) (vectors.py)."""
    return {**{('event', e.id): event_text(e) for e in state.events},
            **{('person', p.id): person_text(p) for p in state.people}}


class Recalled(BaseModel):
    """What a prompt brings back of the memory besides where things stood (recall())."""
    people: list[Person] = Field(default_factory=list)   # in the order the memory has them
    events: list[Event] = Field(default_factory=list)    # by day, then as recorded
    by_meaning: bool = False                             # events found by meaning (else: the last ones)
    closeness: dict[str, float] = Field(default_factory=dict)  # of those found by meaning: 'event 3', 'person 1'


def recall(state: MemoryState, texts: Sequence[str], closeness: Any = None, depth: int = 0) -> Recalled:
    """The people the last messages (`texts`) name, and those and the past events close in meaning to them
    (`closeness`: lore.Closeness, by ('person', id) and ('event', id), its last `depth` messages; None: vector search
    isn't used, and the last RECALLED_LAST events come instead)."""
    recalled = Recalled(people=mentioned(state.people, texts))
    named = {p.id for p in recalled.people}
    if closeness is None:
        recalled.events = sorted(state.events[-RECALLED_LAST:], key=lambda e: (e.day, e.id))
        return recalled
    recalled.by_meaning = True

    def close(kind: str, items: Sequence[Any], limit: int) -> list[tuple[float, Any]]:
        found = [(score, item) for item in items
                 if (score := closeness.score(kind, item.id, depth)) is not None and score >= closeness.threshold]
        return sorted(found, key=lambda x: -x[0])[:limit]

    people = close('person', [p for p in state.people if p.id not in named], RECALLED_PEOPLE)
    events = close('event', state.events, RECALLED_EVENTS)
    recalled.closeness = {**{f'person {p.id}': s for s, p in people}, **{f'event {e.id}': s for s, e in events}}
    chosen = named | {p.id for _, p in people}
    recalled.people = [p for p in state.people if p.id in chosen]
    recalled.events = sorted((e for _, e in events), key=lambda e: (e.day, e.id))
    return recalled


def prompt_section(template: str, state: MemoryState, recalled: Recalled, *, fields: Sequence[StateField],
                   user: str, char: str = '', pronouns: Sequence[str] | None = None, day: int = 1) -> str:
    """The prompt's memory section: `template` (the prompt's Memory text, as sent: MEMORY_SECTION if empty), its
    {{state}}, {{met}}, {{plotlines}}, {{people}} and {{events}} filled (each a list, or a line saying there's
    none), and its other placeholders ({{user}}, {{char}}, {{day}}...)."""
    def joined(lines: list[str], none: str) -> str:
        return '\n'.join(lines) or none

    parts = {
        'state': joined([f'- {f.name}: {shown_value(state.state.get(f.key))}' for f in fields], '(nothing tracked)'),
        'met': joined([f'- {m.name}: {m.who}' if m.who else f'- {m.name}' for m in state.met], 'No one yet.'),
        'plotlines': joined([f'- {p.title}: {p.status}' + (f' (involves {", ".join(p.involves)})' if p.involves
                                                            else '') for p in state.plotlines], 'None.'),
        'people': joined([f'- {p.name}' + (f' (also: {", ".join(k for k in p.keys if k != p.name)})'
                                            if any(k != p.name for k in p.keys) else '') + f': {p.text}'
                          for p in recalled.people], 'No one the memory knows of.'),
        'events': joined([f'- {e.said_when}, {e.title}: {e.text}' for e in recalled.events], 'None.'),
    }
    text = fill(template.strip() or MEMORY_SECTION, char=char, user=user, pronouns=pronouns, day=day)
    return _SECTION_PART.sub(lambda m: parts[m[1].lower()], text)


def memory_instructions(*, user: str, char: str = '', fields: Sequence[StateField] = DEFAULT_FIELDS,
                        modules: Sequence[str] = (), day: int = 1, instructions: str = '',
                        pronouns: Sequence[str] | None = None, facts: Facts | None = None) -> str:
    """The instructions of a memory request, as sent: `instructions` (yours: Settings › Memory; '' or only comments:
    DEFAULT_INSTRUCTIONS), their comments out and the branches of their conditions taken for the memory connection's
    `facts` (conditions.py: a mistake raises ConditionError), their placeholders filled ({{day}}: `day`). Then the
    parts the app writes, in their places: {{fields}}, the fields kept about `user`; {{modules}}, the memory
    instructions of the chat's prompt modules (as sent: `modules`); {{shape}}, the answer's shape (its example event
    on `day`). Instructions without {{modules}} or {{shape}} get them at the end; without {{fields}}, no fields.
    Empty lines in a row become one (where a part is empty: no modules, say)."""
    def field_line(field: StateField) -> str:
        what = {'text': '', 'number': f'a whole number {field.limits()}'.strip(), 'yes/no': 'true or false',
                'choice': 'one of ' + ', '.join(f'"{c}"' for c in field.choices)}[field.type]
        rule = f': {instruction_of(field, user, char, pronouns)}' if field.instruction.strip() else ''
        line = f'- {field.key}' + (f' ({what})' if what else '') + rule
        if not field.status:
            return line
        return f'{line}{"" if line.endswith((".", "!", "?")) else "."} {STATUS_HINT}' if rule else f'{line}: {STATUS_HINT}'

    def one(value: object) -> str:
        return json.dumps(value, ensure_ascii=False)

    shape = '\n'.join([
        '{"events": ' + one([{'day': day, 'text': '...', 'title': '...'}]) + ',',
        ' "people": ' + one([{'id': None, 'name': '...', 'text': '...', 'keys': ['...']}]) + ',',
        ' "met": ' + one([{'name': '...', 'was': None, 'who': '...'}]) + ',',
        ' "plotlines": {',
        '     "open": ' + one([{'title': '...', 'status': '...', 'involves': ['...']}]) + ',',
        '     "update": ' + one([{'id': 1, 'status': '...', 'involves': ['...']}]) + ',',
        '     "close": ' + one([{'id': 1, 'ending': '...'}]),
        ' },',
        ' "state": ' + one({f.key: None for f in fields}) + '}',
    ])
    text = prepare(instructions, facts or Facts(), where='Memory instructions (Settings › Memory)').strip() \
        or DEFAULT_INSTRUCTIONS
    text = fill(text, char=char, user=user, pronouns=pronouns, day=day)
    parts = {'fields': '\n\n'.join(field_line(f) for f in fields), 'modules': '\n\n'.join(modules), 'shape': shape}
    there = {m.lower() for m in _PART.findall(text)}
    text = _PART.sub(lambda m: parts[m[1].lower()], text)
    if modules and 'modules' not in there:
        text = f'{text.rstrip()}\n\n{parts["modules"]}'
    if 'shape' not in there:
        text = f'{text.rstrip()}\n\n{SHAPE_AT_END}\n\n{shape}'
    return re.sub(r'\n[ \t]*\n(?:[ \t]*\n)+', '\n\n', text)  # (no more than one empty line: a part left empty)


def memory_request(*, char: str, user: str, scenario: str, persona: str, memory: MemoryState, lines: Sequence[str],
                   days: Sequence[int], fields: Sequence[StateField] = DEFAULT_FIELDS,
                   lore: Sequence[tuple[str, str]] = (), modules: Sequence[tuple[str, str]] = (),
                   pronouns: Sequence[str] | None = None, facts: Facts | None = None, instructions: str = '',
                   prefill: str = '') -> tuple[list[Message], dict]:
    """The messages of one memory request, and the answer's schema.

    `lines`: the messages to read, as "Name (day N): text" (the AI's as Narrator's); `days`: those they're on;
    `scenario` and `persona`: the character's scenario (all the AI is told about them) and your persona's
    description; `lore`: the lore book entries the messages bring in, (title, text); `modules`: the memory
    instructions of the chat's prompt modules on, (name, text), after the fixed ones (their comments out, their
    conditions taken for the memory connection's `facts`: conditions.py, a mistake raising ConditionError).
    `instructions`: yours (memory_instructions()). `prefill` (Settings › Memory; empty, spaces or comments: none):
    the start of the model's message, already written, for it to go on from, as the last message (as sent: its
    comments out, its conditions taken, its placeholders filled, its trailing spaces trimmed: some providers refuse
    them). The answer is read from it on (or without it, if that doesn't read: held to its shape, a model may start
    over), unless it starts the thinking of a model that thinks first.
    """
    facts = facts or Facts()

    def filled(text: str) -> str:  # (as the instructions: {{day}}, the last day read)
        return fill(text, char=char, user=user, pronouns=pronouns, day=max(days)).strip()

    shown = mentioned(memory.people, lines)
    added = []
    for name, text in modules:
        text = prepare(text, facts, where=f'Memory instructions of the module "{name}"').strip()
        if text:
            added.append(filled(text))

    system = memory_instructions(user=user, char=char, fields=fields, modules=added, day=max(days),
                                 instructions=instructions, pronouns=pronouns, facts=facts)
    known = '\n\n'.join(f'{title}\n{text}' if title.strip() else text for title, text in lore if text.strip())
    people = '\n\n'.join(f'[id {p.id}] {p.name} (keys: {", ".join(p.keys)})\n{p.text}' for p in shown) or (
        '(none of those known so far is named in these messages)' if memory.people else '(none yet)')
    material = MATERIAL.format(
        char=char, user=user, scenario=filled(scenario) or '(no scenario)', persona=filled(persona) or '(no description)',
        lore=f'\n# Already in the lore books (the entries these messages bring in)\n{known}\n' if known else '',
        state='\n'.join(f'- {f.name}: {shown_value(memory.state.get(f.key))}' for f in fields),
        met='\n'.join(f'- {m.name}: {m.who}' for m in memory.met) or '(no one yet)',
        plotlines='\n'.join(f'[id {p.id}] {p.title}: {p.status}' + (f' (involves {", ".join(p.involves)})'
                                                                     if p.involves else '')
                            for p in memory.plotlines) or '(none yet)',
        people=people,
        events='\n'.join(f'{e.said_when}, {e.title}: {e.text}' for e in memory.events[-RECENT_EVENTS:])
        or '(none yet)',
        messages='\n\n'.join(lines))
    messages = [Message(role='system', content=system), Message(role='user', content=material)]
    prefill = prepare(prefill, facts, where='Memory prefill (Settings › Memory)')
    prefill = fill(prefill, char=char, user=user, pronouns=pronouns, day=max(days)).rstrip() if prefill.strip() else ''
    if prefill:
        messages.append(Message(role='assistant', content=prefill))
    return messages, schema(memory, days=days, fields=fields, people=shown)


# --- the answer ------------------------------------------------------------------------------------

def read_answer(text: str) -> dict:
    """The answer's JSON: alone, in a ``` block, or with words around it (thinking left in it included: what follows
    its </think>). Raises MemoryCallError if there's none."""
    if '</think>' in text:
        text = text.rsplit('</think>', 1)[1]
    elif text.lstrip().startswith('<think>'):  # (a prefill that opens it, say)
        raise MemoryCallError('The answer is only thinking: it never ended it (</think>).')
    fenced = re.search(r'```(?:json)?\s*(.*?)```', text, re.DOTALL)
    body = fenced[1] if fenced else text
    try:
        data = json.loads(body)
    except json.JSONDecodeError as e:
        start, end = body.find('{'), body.rfind('}')
        if start < 0:
            raise MemoryCallError('The answer had no JSON object in it.') from None
        try:
            data = json.loads(body[start:end + 1]) if start < end else json.loads(body[start:])
        except json.JSONDecodeError:
            raise MemoryCallError(f'The answer isn\'t valid JSON ({e.msg}).') from None
    if not isinstance(data, dict):
        raise MemoryCallError('The answer had no JSON object in it.')
    return data


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ''


def _texts(value: Any) -> list[str]:
    return [v.strip() for v in value if isinstance(v, str) and v.strip()] if isinstance(value, list) else []


def _items(value: Any) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def unique(names: Sequence[str]) -> list[str]:
    seen, kept = set(), []
    for name in (n.strip() for n in names):
        if name and name.casefold() not in seen:
            seen.add(name.casefold())
            kept.append(name)
    return kept


def event_day(value: Any) -> tuple[int | None, str]:
    """An event's day in an answer: (the day, '') for a day ('Day 3' and '3' too); (0, how long) before day 1
    ('two weeks before Day 1'); (None, '') for anything else."""
    if isinstance(value, str):
        said = value.strip()
        if found := re.fullmatch(r'(?:(?:on|by)\s+)?(?:day\s+)?(\d{1,5})', said, re.IGNORECASE):
            value = int(found[1])
        elif said and not re.search(r'\bafter\b', said, re.IGNORECASE):
            return 0, said[:1].upper() + said[1:]
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value, ''
    return None, ''


def changes_from(answer: dict, before: MemoryState, *, days: Sequence[int],
                 fields: Sequence[StateField] = DEFAULT_FIELDS) -> tuple[MemoryChanges, list[str]]:
    """The answer, checked against the memory before it: what can be used, with new ids given, and notes on what
    couldn't (an unknown id, a value of the wrong type...)."""
    notes: list[str] = []
    changes = MemoryChanges()
    last_day = max(days) if days else 1

    for item in _items(answer.get('events')):
        title, text = _text(item.get('title')), _text(item.get('text'))
        if not (title or text):
            continue
        day, when = event_day(item.get('day'))
        if day is None or day > last_day:
            notes.append(f'events: "{title or text[:40]}" has no day up to these messages\' ({item.get("day")!r}): '
                         f'day {last_day}')
            day, when = last_day, ''
        changes.events.append(NewEvent(day=day, title=title or text[:60], text=text, when=when))

    people = {p.id: p for p in before.people}
    new_id = before.last_person_id
    for item in _items(answer.get('people')):
        name, text = _text(item.get('name')), _text(item.get('text'))
        if not name:
            continue
        keys = unique([name, *_texts(item.get('keys'))])  # (a name is a key without being asked for)
        found = item.get('id')
        if found is None:
            new_id += 1
            changes.people.append(Person(id=new_id, name=name, keys=keys, text=text))
        elif found in people:
            changes.people.append(Person(id=found, name=name, keys=keys, text=text or people[found].text))
        else:
            notes.append(f'people: there is no entry {found!r} ({name}): left out')

    for item in _items(answer.get('met')):
        name = _text(item.get('name'))
        if not name:
            continue
        was = _text(item.get('was')) or None
        if was and not any(m.name.casefold() == was.casefold() for m in before.met):
            notes.append(f'characters met: "{was}" isn\'t in the list: {name} added')
            was = None
        changes.met.append(MetChange(name=name, who=_text(item.get('who')), was=was))

    plot = answer.get('plotlines') if isinstance(answer.get('plotlines'), dict) else {}
    open_ids = {p.id for p in before.plotlines}
    closed: set[int] = set()
    for item in _items(plot.get('close')):
        found = item.get('id')
        if found not in open_ids or found in closed:
            notes.append(f'plotlines: there is no open plotline {found!r} to close')
            continue
        closed.add(found)
        changes.closed.append(Ending(id=found, ending=_text(item.get('ending')), day=last_day))
    for item in _items(plot.get('update')):
        found, status = item.get('id'), _text(item.get('status'))
        involves = _texts(item.get('involves')) or None  # (none named: as it was)
        if found not in open_ids:
            notes.append(f'plotlines: there is no open plotline {found!r} to update')
        elif found not in closed and (status or involves):
            changes.updated.append(StatusChange(id=found, status=status, involves=involves))
    new_id = before.last_plotline_id
    for item in _items(plot.get('open')):
        title = _text(item.get('title'))
        if not title:
            continue
        new_id += 1
        changes.opened.append(Plotline(id=new_id, title=title, status=_text(item.get('status')),
                                       involves=_texts(item.get('involves'))))

    state = answer.get('state') if isinstance(answer.get('state'), dict) else {}
    by_key = {f.key: f for f in fields}
    for key, value in state.items():
        if value is None:
            continue  # (unchanged)
        field = by_key.get(key)
        if field is None:
            notes.append(f'state: there is no field "{key}": left out')
            continue
        ok = {'text': isinstance(value, str), 'yes/no': isinstance(value, bool),
              'number': isinstance(value, int | float) and not isinstance(value, bool) and value == int(value),
              'choice': isinstance(value, str) and value in field.choices}[field.type]
        if not ok:
            notes.append(f'state: {field.name} can\'t be {value!r}: left as it was')
            continue
        if field.type == 'number' and field.clamp(int(value)) != value:
            notes.append(f'state: {field.name} can\'t be {value!r} ({field.limits()}): {field.clamp(int(value))}')
            value = field.clamp(int(value))
        changes.state[key] = value.strip() if isinstance(value, str) else int(value) \
            if field.type == 'number' else value
    return changes, notes
