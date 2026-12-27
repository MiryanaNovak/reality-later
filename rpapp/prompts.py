"""The prompt sent to the model for a reply, and where each one is kept.

A prompt is a list of labelled parts, made by blocks in this order (LAYOUT):

    instructions  the instructions of the prompt chosen in Settings › Chat system
                  (or the character's, or the chat's), then those of its
                  modules on in the chat (presets.py), each a part of its own
    scenario      About {{char}} and the story: the character's         system
                  scenario, all the AI is told about them
    persona       About {{user}}: gender, pronouns, description          system
    examples      the character's example dialogues, with the lore      system
                  entries placed before/after the example messages
    lore          lore entries placed before/after the character        system
    memory        (the chat's memory: where things stood before the chat below, and what the last messages
                  recall of it: memory.py)
    summaries     with Settings › Compaction on: "The story so far",    system
                  the chat's older exchanges in short (compaction.py)
    history       the chat; the oldest messages are left out when it    user / assistant
                  doesn't fit. Lore entries placed "at a depth" go in
                  among the messages, that many messages from the end.
                  With Settings › Lore books › "Lore and memories that
                  come and go" set to "just before the last message",
                  those (all but the ones always included, and those at
                  a depth) leave the lore and memory blocks for there.
    final         the prompt's final instructions, then its modules',   system
                  then the header: the day, and how the AI opens its
                  reply with it, the time and the place
                  (presets.DAY_INSTRUCTION, days.py; not to extend a reply),
                  then, when the character has fields in the status
                  line, how to end the reply with it (the prompt's Status
                  line, or fields.STATUS_INSTRUCTION; not to extend either)
    hidden        a hidden instruction, sent as you, never in the chat:  user
                  to extend the last reply, or to continue the scene
                  (the prompt's, or presets.EXTEND/CONTINUE_INSTRUCTION)

A character's description is only for you (it's shown in the list of characters):
it's never sent. Their scenario says who they are and what the story is.

Background first, what to do now last: models pay the most attention to the
end of a prompt. What never changes comes first too, so the providers that
cache the start of a prompt (DeepSeek, among others) can reuse it from one
reply to the next: everything up to the first part that changed. That's why
lore, which comes and goes with keywords, sits after the scenario and the
example dialogues rather than before the character as in SillyTavern.

Within each block, entries go in an order that doesn't change from one reply to the next: those always
included first (they're in every prompt), then by their position, their Order, their book and their place in
it. So an entry that's in again is where it was, after the same ones. But when one
comes or goes, everything after it changes: by default, the whole chat. Placed just before the last message
instead, what comes and goes leaves the chat as it was: providers reuse all of it. (Models pay more attention
to the end, though: there, lore weighs more on the reply.)

Fitting in the context window (sizes are estimates, see tokens.py):

    space for the prompt = context size - reply length - 10% margin
    lore and the memory get up to their share of that space (Settings),
    the chat gets what's left after the fixed parts and those shares, newest messages first.

Lore and the memory count with all they may take, used or not: lore its share (or
what its books hold, if that's less) and its entries that ignore the budget;
the memory its share, once it's on (it isn't sent with replies yet, but its room is
kept). Were the chat to get what they leave unused, the cut (and the example
dialogues, below) would move back and forth as entries come and go, and the start
of the chat in the prompt with it. This way, the cut moves only as the chat grows.

When messages have to be left out, they go in chunks of about a fifth of the
chat's space rather than one per reply, so the start of the prompt stays the
same (and cached) for several replies in a row.

With the memory on (memory.py), a message is always in the prompt (in full or in short) or in the memory, never
neither (_memory_cut()): the memory reads the messages the cut will drop next a little before it does (when the chat
is AHEAD tokens from it: an update takes a while), and messages leave only once it has read them, the cut being
where its reading stopped. To make a whole batch, it may take more of them out early, never from the newest half
of the room (the summaries with compaction: never a message sent in full). Messages it hasn't read stay in while
they fit: the room kept for the memory and for lore that isn't there gives them some; past that (the memory failing,
or catching up on a chat that had left messages out before), they're left out all the same, said so.

With Settings › Compaction on, the cut is reckoned as if the exchanges older than the last messages kept in
full were summaries already, and those it keeps go as summaries, a batch of exchanges at a time (each batch swapped
in moves only the end of the summaries: the start of the prompt stays). A summary not written yet: that exchange,
and those after it, go in full until it is (see compaction.py).

Example dialogues show the character's voice, which matters most early on: by
default (Settings › Chat), they're sent while the whole chat fits along with
them, and make room for it as it grows, the last ones first. Once a message has
to be left out, none are sent. As the chat only grows, they leave for good
rather than coming and going (which would change the start of the prompt each
time). With "always", they're sent like the other fixed parts.

Extending the AI's last reply (the chat ends with it), one of two ways, the connection says which:
- 'instruction': the hidden instruction goes last (as you: a chat ending with the model's own message
  would be continued as is, or refused);
- 'prefill': the reply moves to the very end, after the final instructions, as the unfinished start of
  the model's message (trailing spaces trimmed: some providers refuse them). The model writes the rest.

The prompt's prefill (presets.py), when it has one: the start of the model's message, at the very end, after the
final instructions and any hidden instruction (trailing spaces trimmed). The model writes the rest. Not when
extending a reply by prefill: the reply is the start of the model's message then.

Continuing the scene (the AI writes its next message, without one from you): the hidden instruction
goes last, in your place. Afterwards, the chat has two messages of the AI in a row: they're sent as one
(see below), since some models refuse two in a row.

When it's sent (Prompt.messages()), parts of the same role in a row become one
message, and system parts inside the chat become user messages if the
connection asks for it. If the chat opens with the character, a short
placeholder from you goes first: some models (Claude, Gemini) require it.

Each prompt is saved in a file of its own when it's built, under the id of
the message it follows (see conversations.py):

    data/conversations/prompts/<conversation id>/<message id>.json
"""
from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field, model_validator

from .comments import uncomment
from .compaction import HEADER as SUMMARIES_HEADER
from .compaction import Exchange, exchanges
from .conditions import ConditionError, Facts, prepare
from .connections import Message
from .days import current_day
from .descriptions import has_pictures, without_pictures
from .fields import (
    STATUS_INSTRUCTION,
    StateField,
    fields_of,
    starts,
    status_fields,
    status_instruction,
)
from .lore import Activation, Meaning, activate, most_tokens
from .lorebooks import AT_DEPTH, LoreBook
from .macros import fill
from .memory import Memory, Recalled, prompt_section, recall
from .personas import GENDERS, Persona
from .presets import CONTINUE_INSTRUCTION, DAY_INSTRUCTION, EXTEND_INSTRUCTION
from .reformat import DEFAULT_RULES, rules_of
from .settings import CompactionSettings, PresetRef, Settings
from .storage import JsonStore, StoredModel
from .tokens import MESSAGE_OVERHEAD, estimate

if TYPE_CHECKING:
    from .characters import Character
    from .connections import Connection
    from .conversations import ChatMessage, Conversation
    from .presets import PromptPreset

LAYOUT = ('instructions', 'scenario', 'persona', 'examples', 'lore', 'memory', 'summaries', 'history', 'final',
          'hidden', 'prefill')
ExtendMethod = Literal['', 'instruction', 'prefill']  # '' = a reply, not an extension

DEFAULT_CONTEXT = 16_384  # tokens, when the connection doesn't say
DEFAULT_REPLY = 1_024     # tokens kept for the reply, when the connection sets no maximum
MARGIN = 0.10             # of the context size, for the estimates' errors
SETTINGS_PRESET = object()  # build_prompt's preset_ref when not given: Settings › Chat's
TRIM_STEP = 0.20          # of the chat's space: how much is left out at a time

MODULE_INSTRUCTIONS = 'Instructions of the module "{}"'  # their parts' source (PromptPart.of_module)
MODULE_FINAL = 'Final instructions of the module "{}"'
MODULE_SOURCES = (MODULE_INSTRUCTIONS.split('{')[0], MODULE_FINAL.split('{')[0])

START_TEXT = '[Start of the chat]'
TRIMMED_TEXT = '[Earlier messages are left out]'

Role = Literal['system', 'user', 'assistant']
LORE_ROLES: dict[int, Role] = {0: 'system', 1: 'user', 2: 'assistant'}

# Where lore placed "with the background" goes, by SillyTavern position. Positions for things this
# app doesn't have yet (the author's note) join the others, with a note.
BACKGROUND_ORDER = {0: 0, 1: 1, 2: 2, 3: 3}
BACKGROUND_NOTES = {2: "there's no author's note yet", 3: "there's no author's note yet"}
BEFORE_EXAMPLES, AFTER_EXAMPLES = 5, 6  # SillyTavern's positions around the example messages

EXAMPLES_TEXT = 'Examples of how {char} speaks and acts. They show the style only: they aren\'t part of the story.'


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --- what a prompt is made of ---------------------------------------------------------

class PromptPart(BaseModel):
    role: Role
    content: str
    kind: str = ''    # the block it comes from: 'instructions', 'lore', 'message', 'start'... ('' in old prompts)
    source: str = ''  # what it is, for the prompt view: 'Instructions', 'Lore: Eldoria › The forest', 'Mira'

    @property
    def tokens(self) -> int:
        return estimate(self.content) + MESSAGE_OVERHEAD

    @property
    def of_module(self) -> bool:
        """Instructions (or final instructions) of one of the prompt's modules, not of the prompt itself."""
        return self.source.startswith(MODULE_SOURCES)


class LoreUse(BaseModel):
    """A lore entry that triggered, for the prompt view."""
    book: str
    entry: str
    uid: int
    reason: str                  # 'keyword "forest" in the last message'
    status: Literal['used', 'over_budget', 'skipped', 'unrelated'] = 'used'
    placement: str = ''          # 'with the background', 'in the chat, 2 messages from the end'
    note: str = ''               # why it was skipped
    tokens: int = 0
    level: int = 0               # 0: found in the chat or the texts; 1+: brought in by another entry (lore.py)
    by_meaning: bool = False     # found by meaning alone
    closeness: float | None = None  # to the last messages, with vector search (0 to 1)


class PromptReport(BaseModel):
    """How the prompt was put together: sizes, what was left out, which lore went in."""
    context_size: int
    context_known: bool          # False: the connection doesn't say, DEFAULT_CONTEXT was used
    reply_tokens: int
    reply_known: bool
    available: int               # space for the prompt
    tokens: int                  # the prompt's estimated size
    messages_total: int
    messages_left_out: int = 0    # the cut: the first message in (in full or in short)
    # With the memory on (_memory_cut()): it should have read the messages before `memory_wanted` (the cut will
    # drop them soon), and may read up to `memory_limit` to make a whole batch (they then leave early);
    # `memory_kept`: unread messages kept in past the cut; `memory_gap`: unread ones left out all the same
    memory_on: bool = False
    memory_wanted: int = 0
    memory_limit: int = 0
    memory_kept: int = 0
    memory_gap: int = 0
    compaction: bool = False      # Settings › Compaction was on: older exchanges as summaries (compaction.py)
    summarized_messages: int = 0  # messages sent as summaries
    summaries_sent: int = 0
    summaries_missing: int = 0    # exchanges that would be, but their summaries aren't written yet
    keep_full: int = 0            # the last messages always in full (Settings › Compaction)
    summaries_from: int = 0       # where the chat starts in the prompt as if every exchange older than those was
    #                               summarized already: summaries from there on are wanted (replies.py)
    summaries_problem: str = ''   # why the last summaries couldn't be written
    text_problems: list[str] = Field(default_factory=list)  # mistakes in the conditions of what you wrote: not sent
    reserved: int = 0            # the room kept for lore and memories, used or not (see the notes at the top)
    lore_budget: int = 0
    lore_tokens: int = 0
    lore_priority: str = 'relevance'  # who went first when they didn't all fit (Settings › Lore books)
    lore_placement: str = 'background'  # where lore and memories that come and go went (Settings › Lore books)
    books: list[str] = Field(default_factory=list)          # names of the lore books in play
    missing_books: list[str] = Field(default_factory=list)  # remembered names of deleted ones
    lore: list[LoreUse] = Field(default_factory=list)
    lore_notes: list[str] = Field(default_factory=list)     # book features not applied yet
    memory_budget: int = 0       # the room kept for the memory (0: it's off)
    # Prompts saved before the memory was redone (memory.py): the memories they had, and those sent
    memory_tokens: int = 0        # the memory's section (memory_sent), or the memories before it (memory_count)
    memory_count: int = 0         # (the memory before this one: how many memories the chat had)
    memories: list[LoreUse] = Field(default_factory=list)  # (... and how each came in)
    memory_sent: bool = False     # the memory's section is in (memory.prompt_section())
    memory_steps: int = 0         # its updates in effect, of memory_updates (those of messages in the prompt: not)
    memory_updates: int = 0
    memory_edits: int = 0         # yours, in effect (not undone: they count right away)
    memory_people: int = 0        # people and past events it brings back (memory.recall())
    memory_events: int = 0
    memory_by_meaning: bool = False  # the events: found by meaning (else the last ones: vector search not used)
    memory_dropped: int = 0       # people and events left out for room
    meaning_note: str = ''       # vector search was on, but couldn't be used: why
    preset: str = ''             # the name of the prompt (presets.py) the instructions come from
    modules: list[str] = Field(default_factory=list)  # the names of its modules on in the chat
    missing_preset: str = ''     # the remembered name of the one chosen, if it was deleted
    examples_total: int = 0      # the character's example dialogues
    examples_sent: int = 0       # how many went in (the first ones)
    examples_tokens: int = 0
    extend: ExtendMethod = ''    # to extend the last reply: how (see the notes at the top)
    continue_scene: bool = False  # to continue the scene, with a hidden instruction in your place
    prefill: str = ''            # the prompt's prefill, as sent last: the start of the model's message ('' = none)
    keep_prefill: bool = False   # it stays in the reply (presets.py)

    @property
    def over_limit(self) -> bool:
        return self.tokens > self.available


class Prompt(StoredModel):
    """A prompt as built when a message was sent."""
    name: str = Field('', exclude=True)  # from StoredModel; unused
    format_version: int = 2
    created_at: datetime = Field(default_factory=_now)
    connection: str = ''  # the chat connection at the time, e.g. 'DeepSeek (deepseek/deepseek-chat)'; '' if none
    system_in_chat: Literal['system', 'user'] = 'system'  # how system parts inside the chat are sent
    parts: list[PromptPart]
    report: PromptReport | None = None  # None in prompts saved by the first version

    @model_validator(mode='before')
    @classmethod
    def _upgrade(cls, data: Any) -> Any:
        """Version 1 saved the messages as sent, without labels."""
        if isinstance(data, dict) and 'parts' not in data and 'messages' in data:
            data = {**data, 'parts': [{'role': m['role'], 'content': m['content']} for m in data['messages']]}
        return data

    def messages(self) -> list[Message]:
        """The messages actually sent to the model."""
        return to_messages(self.parts, self.system_in_chat)

    @property
    def tokens(self) -> int:
        return sum(part.tokens for part in self.parts)


def to_messages(parts: list[PromptPart], system_in_chat: str = 'system') -> list[Message]:
    """Parts as messages: same-role parts in a row are joined, system parts inside the chat become
    user messages when `system_in_chat` is 'user'."""
    messages: list[Message] = []
    in_chat = False
    for part in parts:
        role = part.role
        if role != 'system':
            in_chat = True
        elif in_chat and system_in_chat == 'user':
            role = 'user'
        if messages and messages[-1].role == role:
            messages[-1] = Message(role=role, content=f'{messages[-1].content}\n\n{part.content}')
        else:
            messages.append(Message(role=role, content=part.content))
    return messages


# --- building one ------------------------------------------------------------------------

def build_prompt(conversation: Conversation, *, character: Character | None, persona: Persona | None,
                 settings: Settings, connection: Connection | None = None,
                 books: list[LoreBook] = (), missing_books: list[str] = (), preset: PromptPreset | None = None,
                 preset_ref: PresetRef | None | object = SETTINGS_PRESET,
                 extend: ExtendMethod = '', continue_scene: bool = False, meaning: Meaning | None = None,
                 summaries: dict[str, str] | None = None, memorized: int | None = None,
                 memory: Memory | None = None) -> Prompt:
    """The prompt for the model's next reply in this conversation.

    `character` and `persona` can be None if they were deleted: their remembered titles stand in for
    their names. `books` are the lore books in play (see lore_books_for), `preset` the prompt the chat uses, with the instructions (None: none chosen, or deleted); `preset_ref`, which
    one was chosen (chat_setup.py: the chat's own, its character's or Settings'), to say when it's missing
    (Settings' when not given).
    `extend`: to extend the last message, a reply of the AI, rather than reply to it (see the notes at the top).
    `memorized`: with the memory on, how many of the chat's first messages it has read (None: it's off): the cut
    never drops one it hasn't while it fits, and drops those it has (_memory_cut()). `memory`: the chat's (with it
    on): its section, as of where the chat starts in the prompt (_memory_part()).
    `continue_scene`: for the AI's next message without one from you (the chat may end with the AI's, or be empty).
    `meaning`: from vector search (vectors.py), for entries close in meaning to the chat, besides their keywords.
    `summaries`: the chat's (compaction.py: by their exchange's fingerprint), sent instead of its older messages
    with Settings › Compaction on.
    """
    conversation = for_model(conversation)  # (a greeting's pictures are for you: descriptions.py)
    char = (character.name or character.title) if character else conversation.character.title
    user = (persona.name or persona.title) if persona else conversation.persona.title
    pronouns = persona.pronoun_forms if persona else None  # (for {{sub}}, {{obj}}...: macros.py)
    day = current_day(conversation.messages)  # (for {{day}}, the header and lore: days.py)

    facts = Facts.of(connection)  # (for the conditions in what you wrote: conditions.py)
    problems: list[str] = []      # their mistakes: the reply isn't sent (replies.py)
    try:
        rules = rules_of(settings, facts)  # (what {{format}} stands for: reformat.py)
    except ConditionError as e:
        problems.append(str(e))
        rules = uncomment(settings.format.rules).strip() or DEFAULT_RULES

    def filled(text: str) -> str:
        return fill(text, char=char, user=user, pronouns=pronouns, format_rules=rules, day=day).strip()

    def written(text: str, where: str) -> str:
        """A text you wrote for the AI (the prompt's), as sent: without its comments (comments.py), with only the
        branches of its conditions this connection takes (conditions.py), filled in. A mistake in its conditions:
        noted, and the text with every branch (the prompt is only shown, then: replies.py doesn't send it)."""
        try:
            return filled(prepare(text, facts, where=where))
        except ConditionError as e:
            problems.append(str(e))
            return filled(uncomment(text))

    def speaker(message: ChatMessage) -> str:
        return {'user': user, 'assistant': char}.get(message.role, 'System')

    blocks: dict[str, list[PromptPart]] = {name: [] for name in LAYOUT}

    def add(block: str, content: str, source: str) -> None:
        if content.strip():
            blocks[block].append(PromptPart(role='system', content=content, kind=block, source=source))

    # -- the fixed parts
    chat = settings.chat
    chosen = chat.preset if preset_ref is SETTINGS_PRESET else preset_ref
    label = f' ({preset.name})' if preset is not None else ''
    modules = preset.modules_on(conversation.modules) if preset is not None else []  # (presets.py)
    add('instructions', written(preset.instructions, f'Instructions{label}') if preset else '', f'Instructions{label}')
    for module in modules:  # (after the prompt's; those empty are left out by add())
        add('instructions', written(module.instructions, MODULE_INSTRUCTIONS.format(module.name)),
            MODULE_INSTRUCTIONS.format(module.name))
    if character and character.scenario.strip():  # (their description is only for you: never sent)
        add('scenario', f'About {char} and the story:\n{filled(character.scenario)}', 'Scenario')
    if persona:
        about = [line for line in (
            f'Gender: {GENDERS[persona.gender].lower()}' if persona.gender in GENDERS and persona.gender else '',
            f'Pronouns: {persona.pronouns}' if persona.pronouns else '',
            filled(persona.description),
        ) if line]
        if about:
            add('persona', f'About {user}, played by the user:\n' + '\n'.join(about), f'About {user}')
    add('final', written(preset.final_instructions, f'Final instructions{label}') if preset else '',
        f'Final instructions{label}')
    for module in modules:
        add('final', written(module.final_instructions, MODULE_FINAL.format(module.name)),
            MODULE_FINAL.format(module.name))
    if not extend:  # the day, and how to mark it (days.py): the prompt's, or the default
        text = written(preset.day_instruction, f'Header{label}') if preset else ''
        add('final', text or filled(DAY_INSTRUCTION), f'Header{label}' if text else 'Header')
    fields = fields_of(character)  # (what the memory keeps about you: the card's, or the defaults)
    if not extend and (in_status := status_fields(fields)):  # (the card's fields in the status line: fields.py)
        text = written(preset.status_instruction, f'Status line{label}') if preset else ''
        add('final', status_instruction(text or filled(STATUS_INSTRUCTION), in_status), f'Status line{label}' if text else 'Status line')
    if extend == 'instruction':  # (yours, or the default if there's nothing left of them: only comments...)
        text = written(preset.extend_instruction, f'Extend the last reply{label}') if preset else ''
        blocks['hidden'] = [PromptPart(role='user', content=text or filled(EXTEND_INSTRUCTION), kind='extend',
                                       source=f'Hidden instruction: extend the reply{label}')]
    elif continue_scene:
        text = written(preset.continue_instruction, f'Continue the scene{label}') if preset else ''
        blocks['hidden'] = [PromptPart(role='user', content=text or filled(CONTINUE_INSTRUCTION), kind='continue',
                                       source=f'Hidden instruction: continue the scene{label}')]
    prefill = written(preset.prefill, f'Prefill{label}') if preset is not None and extend != 'prefill' else ''
    if prefill:  # (the start of the model's message: it writes the rest. Spaces trimmed: some providers refuse them)
        blocks['prefill'] = [PromptPart(role='assistant', content=prefill, kind='prefill', source=f'Prefill{label}')]

    # -- the space there is
    context_known = bool(connection and connection.context_window)
    context = connection.context_window if context_known else DEFAULT_CONTEXT
    reply_known = bool(connection and connection.params.max_tokens)
    reply = connection.params.max_tokens if reply_known else DEFAULT_REPLY
    available = max(0, context - reply - math.ceil(context * MARGIN))
    fixed = sum(part.tokens for parts in blocks.values() for part in parts)

    # -- lore
    scan = dict(chat=[(speaker(m), m.content) for m in conversation.messages], settings=settings.lore,
                char=char, user=user, pronouns=pronouns, day=day,
                texts={'scenario': character.scenario if character else '',
                       'persona': persona.description if persona else ''})
    lore_budget = available * settings.lore.budget_percent // 100
    lore = activate(list(books), budget=lore_budget, closeness=meaning.lore if meaning else None, **scan)

    late = settings.lore.placement == 'end'  # lore and memories that come and go: just before the last message
    places = {book.id: i for i, book in enumerate(books)}

    def placed(a: Activation) -> tuple:
        """Where an entry goes among those of its block (see the notes at the top): never by how relevant it was
        this time, which changes from one reply to the next."""
        e = a.entry
        return (not e.constant, BACKGROUND_ORDER.get(e.position, 9), e.order, places.get(a.book.id, 0),
                e.displayIndex if e.displayIndex is not None else e.uid, e.uid)

    def moves(a: Activation) -> bool:
        """Placed just before the last message: with `late`, those that come and go (not at a depth: in the chat
        already)."""
        return late and not a.entry.constant and a.entry.position != AT_DEPTH

    def lore_parts(chosen: list[Activation]) -> list[PromptPart]:
        return [PromptPart(role='system', content=a.content, kind='lore', source=_lore_label(a))
                for a in sorted(chosen, key=placed)]

    def at(position: int | None) -> list[Activation]:
        """The lore with the background (position None), or at one position around the examples."""
        return [a for a in lore.used if not moves(a) and (a.entry.position == position if position is not None
                else a.entry.position not in (AT_DEPTH, BEFORE_EXAMPLES, AFTER_EXAMPLES))]

    blocks['lore'] = lore_parts(at(None))

    # The memory's room (memory.py): kept for it, though it isn't sent with replies yet, so that the cut doesn't move
    # once it is
    memory_budget = available * settings.memory.budget_percent // 100 if settings.memory.enabled else 0
    near_the_end = lore_parts([a for a in lore.used if moves(a)])
    # what's kept for them: all they may take, used or not (see the notes at the top). Lore: its budget, or what
    # its books hold if less; the memory: its budget, once it's on
    reserved = max(most_tokens(list(books), budget=lore_budget, char=char, user=user, pronouns=pronouns),
                   lore.tokens) + memory_budget

    # -- the example dialogues, and the chat
    dialogues = [filled(d) for d in character.example_dialogues if d.strip()] if character else []
    messages = conversation.messages
    costs = [estimate(m.content) + MESSAGE_OVERHEAD for m in messages]
    room = available - fixed - reserved - MESSAGE_OVERHEAD  # overhead: the placeholder
    compact = settings.compaction.enabled and summaries is not None
    if compact:  # (the summaries' heading: always, so that the cut doesn't move when the first ones come)
        room -= PromptPart(role='system', content=SUMMARIES_HEADER).tokens
    chat_costs = _as_if_summarized(messages, costs, summaries, settings.compaction.keep_full)[3] if compact \
        else costs
    if chat.example_dialogues == 'always':
        sent = len(dialogues)
    else:  # while the whole chat fits along with them; the last ones leave first
        sent = len(dialogues)
        while sent and _examples(dialogues[:sent], char).tokens > room - sum(chat_costs):
            sent -= 1
    examples = _examples(dialogues[:sent], char) if sent else None
    room -= examples.tokens if examples else 0
    blocks['examples'] = [*lore_parts(at(BEFORE_EXAMPLES)), *([examples] if examples else []),
                          *lore_parts(at(AFTER_EXAMPLES))]
    if compact:  # older exchanges as summaries (compaction.py)
        compacted = _compacted(messages, costs, room, summaries, settings.compaction)
    else:
        compacted = _Compacted(left_out=first_kept(costs, room))
        compacted.full_from = compacted.left_out
    guide = _MemoryCut(compacted)
    recent = [m.content for m in messages[-settings.lore.scan_depth:]] if settings.lore.scan_depth > 0 else []
    remembering = memory is not None and memorized is not None
    template = written(preset.memory_section, f'Memory{label}') if remembering and preset else ''
    if memorized is not None:  # what the memory has read leaves, what it hasn't stays (see the notes at the top)
        section = 0  # (the room its section takes, about: what's left of its room is for messages it hasn't read)
        if memory is not None:
            now = memory.now(starts(fields))
            section = min(memory_budget, estimate(prompt_section(
                template, now, recall(now, recent), fields=fields, user=user, char=char, pronouns=pronouns,
                day=day)))
        guide = _memory_cut(messages, costs, room, room + reserved - lore.tokens - section,
                            summaries if compact else None, settings.compaction, memorized, compacted)
        compacted = guide.compacted
    start = compacted.left_out
    sent_memory = None
    if remembering:
        sent_memory = _memory_part(memory, [m.id for m in messages], start, recent, meaning, memory_budget,
                                   template=template, fields=fields, user=user, char=char, pronouns=pronouns,
                                   day=day, depth=settings.lore.scan_depth)
        blocks['memory'] = [sent_memory.part]
    blocks['summaries'] = compacted.parts
    kept = messages[compacted.full_from:]
    slots: dict[int, list[PromptPart]] = defaultdict(list)  # lore at a depth, by the message it goes before
    for a in sorted((a for a in lore.used if a.entry.position == AT_DEPTH), key=lambda a: placed(a)[2:]):
        slots[max(0, len(kept) - max(0, a.entry.depth))].append(PromptPart(
            role=LORE_ROLES.get(a.entry.role or 0, 'system'), content=a.content, kind='lore',
            source=_lore_label(a)))
    history: list[PromptPart] = []
    for index, message in enumerate(kept):
        history += slots.get(index, [])
        if index == len(kept) - 1:
            history += near_the_end
        if message.content.strip():  # (a greeting that was only pictures: nothing left to send)
            history.append(PromptPart(role=message.role, content=message.content, kind='message',
                                      source=speaker(message)))
    if not kept:
        history += near_the_end
    history += slots.get(len(kept), [])
    first = next((part for part in history if part.role != 'system'), None)
    if first is not None and first.role == 'assistant':
        history.insert(0, PromptPart(role='user', content=TRIMMED_TEXT if start else START_TEXT, kind='start',
                                     source='Placeholder: some models need the chat to start with you'))
    blocks['history'] = history

    parts = [part for name in LAYOUT for part in blocks[name]]
    if extend == 'prefill' and kept and kept[-1].role == 'assistant':
        unfinished = next(part for part in reversed(parts) if part.kind == 'message')
        parts.remove(unfinished)
        parts.append(unfinished.model_copy(update={'content': unfinished.content.rstrip(),
                                                   'source': f'{unfinished.source}, to go on with (prefill)'}))
    report = PromptReport(
        context_size=context, context_known=context_known, reply_tokens=reply, reply_known=reply_known,
        available=available, tokens=sum(p.tokens for p in parts),
        messages_total=len(messages), messages_left_out=start, memory_on=memorized is not None,
        memory_wanted=guide.wanted,
        memory_limit=guide.limit, memory_kept=guide.kept, memory_gap=guide.gap,
        compaction=compact, summarized_messages=compacted.summarized, summaries_sent=compacted.sent,
        summaries_missing=compacted.missing, keep_full=settings.compaction.keep_full if compact else 0,
        summaries_from=compacted.wanted_from,
        reserved=reserved, lore_budget=lore_budget, lore_tokens=lore.tokens, lore_priority=settings.lore.priority,
        books=[b.name for b in books], missing_books=list(missing_books),
        lore=[_lore_use(a, examples=bool(examples), late=moves(a)) for a in lore.activations],
        lore_notes=lore.notes, lore_placement=settings.lore.placement,
        memory_budget=memory_budget,
        memory_tokens=sent_memory.part.tokens if sent_memory else 0, memory_sent=sent_memory is not None,
        memory_steps=sent_memory.steps if sent_memory else 0, memory_updates=len(memory.steps) if memory else 0,
        memory_edits=sum(not e.undone for e in memory.edits) if sent_memory and memory else 0,
        memory_people=len(sent_memory.recalled.people) if sent_memory else 0,
        memory_events=len(sent_memory.recalled.events) if sent_memory else 0,
        memory_by_meaning=bool(sent_memory and sent_memory.recalled.by_meaning),
        memory_dropped=sent_memory.dropped if sent_memory else 0,
        meaning_note=meaning.note if meaning else '',
        examples_total=len(dialogues), examples_sent=sent, examples_tokens=examples.tokens if examples else 0,
        preset=preset.name if preset else '', modules=[m.name for m in modules], text_problems=problems,
        missing_preset=chosen.name if chosen is not None and preset is None else '',
        extend=extend, continue_scene=continue_scene and not extend,
        prefill=prefill, keep_prefill=bool(prefill) and preset.keep_prefill,
    )
    return Prompt(
        connection=f'{connection.name} ({connection.model or "no model chosen"})' if connection else '',
        system_in_chat=connection.system_in_chat if connection else 'system',
        parts=parts, report=report,
    )


@dataclass
class _Compacted:
    """The chat in the prompt: from which message (the cut), its summaries, and from which message in full."""
    left_out: int = 0                  # messages left out: the first one in
    full_from: int = 0                 # the first one sent in full
    parts: list[PromptPart] = field(default_factory=list)  # the summaries, under their heading ([]: none)
    summarized: int = 0                # messages sent as summaries
    sent: int = 0                      # summaries sent
    missing: int = 0                   # exchanges that would be in short, without their summary yet
    wanted_from: int = 0               # the cut, as if all were summarized: the summaries wanted from there on


def _summary_part(text: str, exchange: Exchange) -> PromptPart:
    where = f'message {exchange.start + 1}' if exchange.size == 1 else \
        f'messages {exchange.start + 1}–{exchange.end}'
    return PromptPart(role='system', content=text, kind='summary', source=f'Summary of {where}')


SUMMARY_SHARE = 0.2            # a summary not written yet, of its exchange: until a few are, to go by
SUMMARY_SHARES = (0.02, 0.5)   # what the written ones say, within these


def _as_if_summarized(messages, costs: list[int], summaries: dict[str, str] | None,
                      keep_full: int) -> tuple[list[Exchange], int, list[int], list[int]]:
    """The chat's exchanges; how many are older than the last messages kept in full; what each costs in full; and
    as if those older ones were all summaries already, which is what the cut is reckoned on (see compaction.py).
    A summary not written yet: the share of its exchange those written take (a fifth, until there are 3)."""
    found = exchanges(messages)
    window = max(0, len(messages) - keep_full)
    older = sum(1 for e in found if e.end <= window)
    full = [sum(costs[e.start:e.end]) for e in found]
    texts = summaries or {}
    short = {k: _summary_part(texts[e.fingerprint], e).tokens for k, e in enumerate(found) if e.fingerprint in texts}
    share = SUMMARY_SHARE
    if len(short) >= 3 and (whole := sum(full[k] for k in short)):
        share = min(max(sum(short.values()) / whole, SUMMARY_SHARES[0]), SUMMARY_SHARES[1])
    as_if = [(short[k] if k in short else max(MESSAGE_OVERHEAD, round(cost * share))) if k < older else cost
             for k, cost in enumerate(full)]
    return found, older, full, as_if


def _compacted(messages, costs: list[int], room: int, summaries: dict[str, str],
               settings: CompactionSettings) -> _Compacted:
    """Where the chat starts in the prompt, which of its exchanges go as summaries, and which in full (see
    compaction.py: the cut reckoned as if the older exchanges were all summaries; those swapped in a batch at a
    time; more if it's too long all the same. Still too long, because summaries from the cut on aren't written
    yet (an existing chat, when compaction is turned on): from where the summaries before the full messages begin,
    or more left out)."""
    found, older, full, as_if = _as_if_summarized(messages, costs, summaries, settings.keep_full)
    if not found:
        return _Compacted()
    first = wanted = first_kept(as_if, room)
    wanted_from = found[first].start
    batches = older // settings.batch * settings.batch  # (exchanges from the chat's start: the same for a batch)

    def summarized_up_to(limit: int) -> int:
        """From the first exchange in: the first one, before `limit`, without its summary (those before: summaries)."""
        k = first
        while k < limit and found[k].fingerprint in summaries:
            k += 1
        return k

    def size(start: int, to: int) -> int:
        return sum(as_if[start:to]) + sum(full[to:])

    to = summarized_up_to(batches) if batches > first else first
    if size(first, to) > room:
        to = max(to, summarized_up_to(older))  # (more summarized than the batches say)
    if size(first, to) > room:  # still too long: from the summaries written just before the full messages
        for end in dict.fromkeys((batches, older)):
            start = end
            while start > first and found[start - 1].fingerprint in summaries:
                start -= 1
            if start < end and size(start, end) <= room:
                first, to = start, end
                break
        else:  # (none): more left out, of what's sent
            first += first_kept(as_if[first:to] + full[to:], room)
            to = max(to, first)
    parts = [_summary_part(summaries[e.fingerprint], e) for e in found[first:to]]
    if parts:
        parts.insert(0, PromptPart(role='system', content=SUMMARIES_HEADER, kind='summary',
                                   source='Summaries: their heading'))
    return _Compacted(
        left_out=found[first].start, full_from=found[to].start if to < len(found) else len(messages), parts=parts,
        summarized=sum(e.size for e in found[first:to]), sent=to - first,
        missing=sum(1 for e in found[wanted:batches] if e.fingerprint not in summaries), wanted_from=wanted_from)


def for_model(conversation: Conversation) -> Conversation:
    """The conversation as an AI model gets it: its messages without pictures (a greeting's, from its card: they're
    for you, and nothing of them is sent, their alt text included). The same one when it has none."""
    if not any(has_pictures(m.content) for m in conversation.messages):
        return conversation
    messages = [m.model_copy(update={'content': without_pictures(m.content)}) if has_pictures(m.content) else m
                for m in conversation.messages]
    return conversation.model_copy(update={'messages': messages})


@dataclass
class _SentMemory:
    part: PromptPart
    recalled: Recalled
    steps: int      # its updates in effect
    dropped: int    # people and events left out for room


def _memory_part(memory: Memory, ids: list[str], start: int, recent: list[str], meaning: Meaning | None,
                 budget: int, *, template: str, fields: Sequence[StateField], user: str, char: str, pronouns,
                 day: int, depth: int) -> _SentMemory:
    """The memory's section: as of where the chat starts in the prompt (`start`: the updates in effect, those of
    messages left out, from your state at the start), and what the last messages (`recent`) bring back of it: as
    many people and events as its room holds (`budget`), the farthest in meaning (or the oldest) leaving first; where
    things stood is always there."""
    steps = memory.in_effect(ids, start)
    state = memory.after(steps, starts(fields))
    recalled = recall(state, recent, meaning.memory if meaning else None, depth)

    def text() -> str:
        return prompt_section(template, state, recalled, fields=fields, user=user, char=char,
                              pronouns=pronouns, day=day)

    content, dropped = text(), 0
    while estimate(content) > budget and (recalled.events or recalled.people):
        if recalled.events:  # (the farthest in meaning, or the oldest, first)
            farthest = min(recalled.events, key=lambda e: recalled.closeness.get(f'event {e.id}', 0.0)) \
                if recalled.by_meaning else recalled.events[0]
            recalled.events.remove(farthest)
        else:
            recalled.people.pop()
        dropped += 1
        content = text()
    part = PromptPart(role='system', content=content, kind='memory', source='Memory: where things stood')
    return _SentMemory(part, recalled, steps, dropped)


AHEAD = 4_000  # the memory reads what the cut will drop next once the chat is this close to it (tokens; a quarter
#               of the room at most): its update takes a while, and must be done by then


@dataclass
class _MemoryCut:
    """The chat in the prompt with the memory on, and what the memory should read (see the notes at the top)."""
    compacted: _Compacted
    wanted: int = 0     # it should have read the messages before this one: the cut will drop them soon
    limit: int = 0      # it may read up to this one to make a whole batch (those then leave early)
    kept: int = 0       # messages it hasn't read, kept in past the cut
    gap: int = 0        # messages it hasn't read, left out all the same: they didn't fit


def _memory_cut(messages, costs: list[int], room: int, fits: int, summaries: dict[str, str] | None,
                settings: CompactionSettings, memorized: int, compacted: _Compacted) -> _MemoryCut:
    """Where the chat starts in the prompt when the memory has read its first `memorized` messages (`compacted`:
    where it would without the memory; `summaries`: with compaction). Messages it has read leave, never from the
    newest half of the room (with compaction: never a message sent in full); those it hasn't stay, as long as the
    chat takes `fits` tokens at most (the room, and what's kept for the memory and for lore that isn't there). Also
    what it should read: what the cut will drop once the chat is AHEAD tokens bigger (the cut reckoned as usual),
    and how far a batch may go."""
    count = len(messages)
    if not count:
        return _MemoryCut(compacted)
    memorized = min(max(memorized, 0), count)
    ahead = min(AHEAD, max(room, 0) // 4)
    cut = compacted.left_out
    if summaries is None:
        wanted = first_kept(costs, room - ahead)
        newest = count - 1  # (the newest half of the room: never out early)
        total = costs[newest]
        while newest > 0 and total + costs[newest - 1] <= room // 2:
            newest -= 1
            total += costs[newest]
        limit = max(wanted, newest)
        if memorized >= cut:
            start = max(cut, min(memorized, limit))
        else:  # behind: back to the first it hasn't read, as far as they fit
            start, size = cut, sum(costs[cut:])
            while start > memorized and size + costs[start - 1] <= fits:
                start -= 1
                size += costs[start]
        return _MemoryCut(_Compacted(left_out=start, full_from=start), wanted=wanted, limit=limit,
                          kept=max(0, cut - start), gap=max(0, start - memorized))

    found, _, full, as_if = _as_if_summarized(messages, costs, summaries, settings.keep_full)
    starts = [e.start for e in found]

    def exchange_at(index: int) -> int:
        """The exchange the message at `index` is in (len(found) past the last one)."""
        return next((k for k in range(len(found) - 1, -1, -1) if starts[k] <= index), 0) if index < count \
            else len(found)

    def short(k: int) -> int:
        return _summary_part(summaries[found[k].fingerprint], found[k]).tokens

    first = exchange_at(cut)
    to = exchange_at(compacted.full_from) if compacted.full_from < count else len(found)
    wanted_at = min(first_kept(as_if, room - ahead), len(found) - 1)
    limit_at = min(max(wanted_at, to), len(found) - 1)  # (never a message sent in full early)
    read = exchange_at(memorized)  # (one it has read part of: in)
    if read >= first:
        first = max(first, min(read, limit_at))
    else:  # behind: back to the first it hasn't read, as far as their summaries are written and fit
        size = sum(short(k) for k in range(first, to)) + sum(full[to:])
        while first > read and found[first - 1].fingerprint in summaries and size + short(first - 1) <= fits:
            first -= 1
            size += short(first)
    to = max(to, first)
    parts = [_summary_part(summaries[e.fingerprint], e) for e in found[first:to]]
    if parts:
        parts.insert(0, PromptPart(role='system', content=SUMMARIES_HEADER, kind='summary',
                                   source='Summaries: their heading'))
    start = found[first].start
    placed = _Compacted(left_out=start, full_from=found[to].start if to < len(found) else count, parts=parts,
                        summarized=sum(e.size for e in found[first:to]), sent=to - first,
                        missing=compacted.missing, wanted_from=compacted.wanted_from)
    return _MemoryCut(placed, wanted=found[wanted_at].start, limit=found[limit_at].start, kept=max(0, cut - start),
                      gap=max(0, start - memorized))


def first_kept(costs: list[int], room: int) -> int:
    """Index of the first message that goes in, given each message's cost and the room for the chat.

    The newest messages go in, and the last one always does. When some must be left out, the cut
    moves in steps of TRIM_STEP of the room, so it stays put for several replies in a row.
    """
    total = sum(costs)
    if total <= room or not costs:
        return 0
    step = max(1, int(room * TRIM_STEP))
    threshold = math.ceil((total - room) / step) * step  # leave out at least this much, from the start
    left_out = 0
    for index, cost in enumerate(costs):
        if left_out >= threshold:
            return min(index, len(costs) - 1)
        left_out += cost
    return len(costs) - 1


def _examples(dialogues: list[str], char: str) -> PromptPart:
    numbered = [f'[Example {i}]\n{text}' for i, text in enumerate(dialogues, 1)] if len(dialogues) > 1 else dialogues
    return PromptPart(role='system', content='\n\n'.join([EXAMPLES_TEXT.format(char=char), *numbered]),
                      kind='examples', source='Example dialogues')


def _lore_label(a: Activation) -> str:
    return f'Lore: {a.book.name} › {a.entry.title}'


def _lore_use(a: Activation, *, examples: bool = False, late: bool = False) -> LoreUse:
    """`late`: placed just before the last message (Settings › Lore books)."""
    entry = a.entry
    if late:
        placement = 'just before the last message'
    elif entry.position == AT_DEPTH:
        role = LORE_ROLES.get(entry.role or 0, 'system')
        where = 'after the last message' if entry.depth <= 0 else \
            f'{entry.depth} message{"s" if entry.depth > 1 else ""} from the end'
        placement = f'in the chat, {where}, as {role}'
    elif entry.position in (BEFORE_EXAMPLES, AFTER_EXAMPLES):
        side = 'before' if entry.position == BEFORE_EXAMPLES else 'after'
        placement = f'{side} the example dialogues' if examples else \
            'with the background (no example dialogues are sent)'
    else:
        note = BACKGROUND_NOTES.get(entry.position)
        placement = 'with the background' + (f' ({note})' if note else '')
    return LoreUse(book=a.book.name, entry=entry.title, uid=entry.uid, reason=a.reason, status=a.status,
                   placement=placement if a.status == 'used' else '', note=a.note, tokens=a.tokens,
                   level=a.level, by_meaning=a.meaning,
                   closeness=round(a.closeness, 2) if a.closeness is not None else None)


def lore_books_for(character: Character | None, persona: Persona | None,
                   store: JsonStore[LoreBook]) -> tuple[list[LoreBook], list[str]]:
    """The lore books in play (the character's, then the persona's, each once), and the names of missing ones."""
    refs = [*(character.lorebooks if character else []), *(persona.lorebooks if persona else [])]
    books, missing, seen = [], [], set()
    for ref in refs:
        if ref.id in seen:
            continue
        seen.add(ref.id)
        try:
            book = store.get(ref.id)
        except ValueError:  # a broken file: treated as missing
            book = None
        if book is None:
            missing.append(ref.name)
        else:
            books.append(book)
    return books, missing
