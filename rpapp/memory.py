"""The memory of a chat: what the AI keeps of the story, written from the messages before they leave the prompt.

What it holds (MemoryState)
---------------------------
- the state of {{user}} (your persona), a few fields: Clothing and Condition for now (DEFAULT_FIELDS);
- the characters met: one line each, under the name you know them by;
- the open plotlines: what drives the story, each with an id, where it stands and who's in it (MAX_PLOTLINES at most,
  softly); a plotline that ends becomes an event;
- people: one entry per character, updated in place, with keys (their name, other names, titles);
- events: what happened that matters, one per development, each with its day (days.py).

How it's written
----------------
A batch of messages at a time (to_read()), of about BATCH_MIN to BATCH_MAX tokens, the oldest first. After a reply,
once the oldest messages it hasn't read add up to BATCH_MIN: it reads ahead, while they're still in the prompt, so
nothing is ever out of both the prompt and the memory; or as soon as one of them has left the prompt. When you ask
(Generate memories now): all of them. Never the AI's last reply while < > can still change it.

Each batch is one request to the memory connection (Settings › Memory), in the background: the chat goes on
meanwhile. The request (memory_request()) holds the instructions (yours, Settings › Memory, or DEFAULT_INSTRUCTIONS:
with the memory instructions of the chat's prompt modules, and the answer's shape), the memory so far (the people the
messages name, the last events), and the messages, labelled with the day each starts on; then the prefill, if
Settings › Memory has one: the start of the model's message, as the prompt's prefill is sent (or of its thinking, for
a model that thinks first). The answer is JSON in a fixed shape (schema()): enforced where the connection allows it
(not after a prefill that starts the answer: the shape would start over), checked anyway (changes_from()). Thinking
helps a lot here, and takes room: DEFAULT_MAX_TOKENS.

Steps, and going back
---------------------
Each batch makes a step (MemoryStep) that keeps what it changed (MemoryChanges), not a copy of everything: the memory
at any point is its steps replayed from the start (replay()). So:
- deleting messages drops the steps that read any of them, and those after (they built on them);
- a fork keeps the steps that read only messages it has (conversations.py);
- editing a message changes nothing.
A step is in effect once the first message it read has left the prompt (in_effect()); until then, it was read ahead.
The memory isn't sent with replies yet: the chat's Memory page shows it (ui/memories_page.py).

Each request is kept too, answered or not (MemoryRequest): what was sent, the model's thinking and its answer as they
came, and what came of it; the last KEEP_REQUESTS of a chat, to see on its Memory page, or from the chat when an update
fails. Deleting messages deletes the requests that read them.

    data/conversations/memory/<conversation id>.json
    data/conversations/memory-requests/<conversation id>/<request id>.json

The memory before this one (data/conversations/memories/) isn't used anymore: its files are left as they were.
"""
from __future__ import annotations

import json
import re
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from .conditions import Facts, prepare
from .connections import Message, Usage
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

FOLDER = 'memory'              # under data/conversations
REQUESTS_FOLDER = 'memory-requests'
KEEP_REQUESTS = 30             # a chat's last requests kept (MemoryRequest)
OLD_FOLDER = 'memories'        # the memory before this one's (left as it was)

FieldType = Literal['text', 'number', 'yes/no', 'choice']


class StateField(BaseModel):
    """A value kept about {{user}}: its name, its type, and what goes in it (`instruction`, {user} for your
    persona's name)."""
    name: str
    type: FieldType = 'text'
    instruction: str = ''
    choices: list[str] = Field(default_factory=list)  # for a choice

    @property
    def key(self) -> str:
        """The field in the answer: its name, in lower case, words joined by _."""
        return slug(self.name)


DEFAULT_FIELDS: tuple[StateField, ...] = (
    StateField(name='Clothing', instruction='what {user} wears, as last described: the clothes, not how they are '
                                            'worn for a moment (a top loosened for an exam)'),
    StateField(name='Condition', instruction='{user}\'s injuries, illnesses, curses, exhaustion and other lasting '
                                             'effects, not a passing restraint, mood or treatment (a pill taken, a '
                                             'shot given); "" once the last one recorded in where things stood has '
                                             'ended'),
)


def slug(name: str) -> str:
    return re.sub(r'\W+', '_', name.strip().lower()).strip('_') or 'field'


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
    day: int
    title: str
    text: str = ''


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
    day: int
    title: str
    text: str = ''


class MetChange(BaseModel):
    name: str
    who: str = ''
    was: str | None = None  # the name it had in the list, for a rename or a new line


class StatusChange(BaseModel):
    id: int
    status: str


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
                                                           # ('': none). Of the answer: the shape not enforced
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

    def took(self, reply: Any, seconds: float) -> None:
        """The answer that came (a connections.Reply)."""
        self.answered = True
        self.answer, self.reasoning, self.finish_reason = reply.text, reply.reasoning, reply.finish_reason
        self.usage, self.request_id, self.seconds = reply.usage, reply.request_id, round(seconds, 2)
        self.answered_by, self.provider = reply.model, reply.provider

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
                plotline.status = change.status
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


def replay(steps: Sequence[MemoryStep]) -> MemoryState:
    """The memory after these steps, from nothing."""
    state = MemoryState()
    for step in steps:
        state = apply_changes(state, step.changes)
    return state


class Memory(StoredModel):
    """A conversation's memory: data/conversations/memory/<conversation id>.json"""
    name: str = Field('', exclude=True)  # from StoredModel; unused
    steps: list[MemoryStep] = Field(default_factory=list)

    @property
    def read_until(self) -> str:
        """Id of the last message read ('' for none yet)."""
        return self.steps[-1].last if self.steps else ''

    def now(self) -> MemoryState:
        """The memory after every step (those read ahead too)."""
        return replay(self.steps)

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
        return Memory(id=new_id, steps=kept)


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


def unread(messages: Sequence[ChatMessage], memory: Memory, *, until: int) -> list[ChatMessage]:
    """The messages before index `until` the memory hasn't read yet."""
    ids = [m.id for m in messages]
    start = ids.index(memory.read_until) + 1 if memory.read_until in ids else 0
    return list(messages[start:max(start, until)])


def to_read(messages: Sequence[ChatMessage], memory: Memory, *, until: int, left_out: int | None,
            cost=lambda m: estimate(m.content)) -> list[list[ChatMessage]]:
    """The batches to read now, the oldest first (see the notes at the top). `until`: messages from that index on
    aren't read (the AI's last reply, while it can still change); `left_out`: how many messages have left the
    prompt (None: when you ask, everything unread is)."""
    waiting = unread(messages, memory, until=until)
    index = {m.id: i for i, m in enumerate(messages)}
    batches: list[list[ChatMessage]] = []
    while waiting:
        total = sum(cost(m) for m in waiting)
        gone = left_out is None or index[waiting[0].id] < left_out
        if total < BATCH_MIN and not gone:
            break
        batch, size = [], 0
        for message in waiting:
            if batch and size + cost(message) > BATCH_MAX:
                break
            batch.append(message)
            size += cost(message)
        batches.append(batch)
        waiting = waiting[len(batch):]
    return batches


# --- the request ---------------------------------------------------------------------------------

# The instructions of each request, unless you wrote yours (Settings › Memory). {{fields}}, {{modules}} and {{shape}}:
# the parts the app writes (memory_instructions()).
DEFAULT_INSTRUCTIONS = """\
You keep the memory of a long roleplay between {{user}} and Narrator. Narrator voices every other character and \
describes the world. You read messages that are about to leave the AI's view, and record what must not be lost.

Each message starts with its sender, {{user}} or Narrator, and the day it starts on. A Narrator line starting with \
"Day N" begins a new day. Attribute what is said and done to the characters who say and do it, not to Narrator. \
Name characters, never use pronouns. Read irony, sarcasm and rhetorical questions for what they mean. Record only \
what the messages show: never guess or invent, and leave out what the scenario, {{user}}'s description and the lore \
books already say. Give times as days ("on day 3", "by day 8", "two weeks before day 1"), never as "today", \
"tomorrow" or "two weeks ago": what you write is read on later days.

Write, in this order:

EVENTS
- What happened in these messages that will matter later: one event per development (a revelation, a decision, a \
deal or a promise, a fight and its outcome), so that each can be found on its own later. Not one per message, and \
not the back-and-forth. Keep the terms of a deal, a promise or a threat: who gets what, and what happens if.
- day: the day it happened, from the day lines.
- text: one to three sentences, in the present tense: who does what, where, and why if it is known.
- title: a few words naming it.
- Leave out what the past events or where things stood already hold.

PEOPLE
- Characters other than {{user}} about whom these messages tell something lasting: who they are, their looks, their \
role, what they want or know, how they stand with {{user}}. Lasting facts only: who they are, not what they are \
doing or mean to do now ("a knight sworn to the Duke", not "is questioning Mira" or "means to free her"): that \
belongs in the events and the plotlines.
- To update a character's entry, give its id and its whole new text, not only what changed. A character with no \
entry yet: id null.
- name: their name. keys: their other names, and the titles or descriptions only they match ("the ferryman"), \
if any: their name is a key already. Never pronouns or common words.
- Leave out characters these messages add nothing to.

CHARACTERS MET
- Every character who appears with {{user}} in these messages and isn't in the list yet. Under the name the story \
gives them, unless the messages show {{user}} doesn't know it: then a description, such as "the hooded stranger".
- who: one short line: who they are to {{user}}, as a lasting fact (not how or when they met).
- A character already in the list whose name is revealed, or whose line must change: name as now, was: the name in \
the list. A new one: was null.

PLOTLINES
- open: new threads that will drive the story for many scenes: what a character wants, owes, hides, risks or is \
hunted for. Open the larger thread, not the scene's next step: "Mira must break the moon curse", not "Mira looks \
for the herbalist". A challenge, a deal or a fight about to happen is a step of a larger thread: say it in that \
thread's status. title, status (where it stands), involves (the characters).
- update: an open plotline whose situation changed: its id and its new status.
- close: an open plotline the story resolved or abandoned: its id, and how it ended. A plotline that only went \
quiet stays open.
- Keep at most {max_plotlines} open: rather than open a new one, update a related one.

STATE
- {{user}} as of the end of these messages. For each field, its new value if these messages changed it, else null:
{{fields}}
{{modules}}
If you think first, keep it to short notes on what to record, then write the JSON once: don't draft it while \
thinking.

Answer with JSON only, in this shape:
{{shape}}""".replace('{max_plotlines}', str(MAX_PLOTLINES))

# Where the parts the app writes go in the instructions, and what goes at the end without them
_PART = re.compile(r'\{\{\s*(fields|modules|shape)\s*\}\}', re.IGNORECASE)
SHAPE_AT_END = 'Answer with JSON only, in this shape:'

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


TYPES = {'text': ['string', 'null'], 'number': ['integer', 'null'], 'yes/no': ['boolean', 'null'],
         'choice': ['string', 'null']}


def schema(state: MemoryState, *, days: Sequence[int], fields: Sequence[StateField] = DEFAULT_FIELDS,
           people: Sequence[Person] = ()) -> dict:
    """The answer's shape, as a JSON schema: its days, ids and plotlines are those it can name. `people`: those shown
    (their ids)."""
    person_ids = [p.id for p in people]
    plotline_ids = [p.id for p in state.plotlines]
    met_names = [m.name for m in state.met]
    plotline_id = {'type': 'integer', 'enum': plotline_ids} if plotline_ids else {'type': 'integer'}
    return _obj({
        'events': _array(_obj({'day': {'type': 'integer', 'enum': sorted(set(days))}, 'text': {'type': 'string'},
                               'title': {'type': 'string'}})),
        'people': _array(_obj({'id': _nullable(['integer', 'null'], person_ids) if person_ids else {'type': 'null'},
                               'name': {'type': 'string'}, 'text': {'type': 'string'},
                               'keys': {'type': 'array', 'items': {'type': 'string'}}})),
        'met': _array(_obj({'name': {'type': 'string'},
                            'was': _nullable(['string', 'null'], met_names) if met_names else {'type': 'null'},
                            'who': {'type': 'string'}})),
        'plotlines': _obj({
            'open': _array(_obj({'title': {'type': 'string'}, 'status': {'type': 'string'},
                                 'involves': {'type': 'array', 'items': {'type': 'string'}}})),
            'update': _array(_obj({'id': plotline_id, 'status': {'type': 'string'}}), none=not plotline_ids),
            'close': _array(_obj({'id': plotline_id, 'ending': {'type': 'string'}}), none=not plotline_ids),
        }),
        'state': _obj({f.key: _nullable(TYPES[f.type], f.choices if f.type == 'choice' else None) for f in fields}),
    })


def mentioned(people: Sequence[Person], texts: Sequence[str]) -> list[Person]:
    """The people whose name or keys are in these texts (as whole words, case aside)."""
    joined = '\n'.join(texts)
    return [p for p in people if any(key_matches(k, joined) for k in [p.name, *p.keys] if k.strip())]


def shown_value(value: Any) -> str:
    if value is None or value == '':
        return '(not known yet)'
    if isinstance(value, bool):
        return 'yes' if value else 'no'
    return str(value)


def memory_instructions(*, user: str, char: str = '', fields: Sequence[StateField] = DEFAULT_FIELDS,
                        modules: Sequence[str] = (), day: int = 1, instructions: str = '',
                        pronouns: Sequence[str] | None = None, facts: Facts | None = None) -> str:
    """The instructions of a memory request, as sent: `instructions` (yours: Settings › Memory; '' or only comments:
    DEFAULT_INSTRUCTIONS), their comments out and the branches of their conditions taken for the memory connection's
    `facts` (conditions.py: a mistake raises ConditionError), their placeholders filled ({{day}}: `day`). Then the
    parts the app writes, in their places: {{fields}}, the fields kept about `user`; {{modules}}, the memory
    instructions of the chat's prompt modules (as sent: `modules`); {{shape}}, the answer's shape (its example event
    on `day`). Instructions without {{modules}} or {{shape}} get them at the end; without {{fields}}, no fields."""
    def field_line(field: StateField) -> str:
        what = {'text': 'text', 'number': 'a whole number', 'yes/no': 'true or false',
                'choice': 'one of ' + ', '.join(f'"{c}"' for c in field.choices)}[field.type]
        rule = f': {field.instruction.format(user=user)}' if field.instruction else ''
        return f'  - {field.key} ({what}){rule}'

    def one(value: object) -> str:
        return json.dumps(value, ensure_ascii=False)

    shape = '\n'.join([
        '{"events": ' + one([{'day': day, 'text': '...', 'title': '...'}]) + ',',
        ' "people": ' + one([{'id': None, 'name': '...', 'text': '...', 'keys': ['...']}]) + ',',
        ' "met": ' + one([{'name': '...', 'was': None, 'who': '...'}]) + ',',
        ' "plotlines": {"open": ' + one([{'title': '...', 'status': '...', 'involves': ['...']}]) + ',',
        '               "update": ' + one([{'id': 1, 'status': '...'}]) + ',',
        '               "close": ' + one([{'id': 1, 'ending': '...'}]) + '},',
        ' "state": ' + one({f.key: None for f in fields}) + '}',
    ])
    text = prepare(instructions, facts or Facts(), where='Memory instructions (Settings › Memory)').strip() \
        or DEFAULT_INSTRUCTIONS
    text = fill(text, char=char, user=user, pronouns=pronouns, day=day)
    parts = {'fields': '\n'.join(field_line(f) for f in fields), 'modules': ''.join(f'\n{m}\n' for m in modules),
             'shape': shape}
    there = {m.lower() for m in _PART.findall(text)}
    text = _PART.sub(lambda m: parts[m[1].lower()], text)
    if modules and 'modules' not in there:
        text = text.rstrip() + '\n' + parts['modules']
    if 'shape' not in there:
        text = f'{text.rstrip()}\n\n{SHAPE_AT_END}\n{shape}'
    return text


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
    them). The answer is read from it on, unless it starts the thinking of a model that thinks first.
    """
    facts = facts or Facts()

    def filled(text: str) -> str:
        return fill(text, char=char, user=user, pronouns=pronouns).strip()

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
        events='\n'.join(f'Day {e.day}, {e.title}: {e.text}' for e in memory.events[-RECENT_EVENTS:]) or '(none yet)',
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
        day = item.get('day')
        if not isinstance(day, int) or isinstance(day, bool) or day not in days:
            notes.append(f'events: "{title or text[:40]}" has no day of these messages ({day!r}): day {last_day}')
            day = last_day
        changes.events.append(NewEvent(day=day, title=title or text[:60], text=text))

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
        if found not in open_ids:
            notes.append(f'plotlines: there is no open plotline {found!r} to update')
        elif found not in closed and status:
            changes.updated.append(StatusChange(id=found, status=status))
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
              'number': isinstance(value, int) and not isinstance(value, bool),
              'choice': isinstance(value, str) and value in field.choices}[field.type]
        if not ok:
            notes.append(f'state: {field.name} can\'t be {value!r}: left as it was')
            continue
        changes.state[key] = value.strip() if isinstance(value, str) else value
    return changes, notes
