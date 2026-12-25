"""What the memory keeps about you (memory.py): the fields of your persona's state, as a character's card defines them
("Tracked about {{user}}", on the character's editor; carried in exported cards: cards.py), or the defaults.

A field has a name, a type, an instruction for the AI ({{user}} for your persona's name), and its value when a chat
starts (None: not known; a chat's Memory page can set its own: memory.Memory.start). A number may have limits: the
memory's answers are brought back within them. A field in the status line: replies end with a line of those
fields' values (the prompt's Status line, or STATUS_INSTRUCTION: prompts.py), so the exact values are always in
the recent messages; the memory takes them from the last one it reads (last_status()).

    {"name": "HP", "type": "number", "instruction": "0 to the max; changes in fights", "start": 20,
     "minimum": 0, "maximum": 20, "status": true}
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field

from .macros import fill

FieldType = Literal['text', 'number', 'yes/no', 'choice']
TYPE_NAMES: dict[str, str] = {'text': 'Text', 'number': 'Number', 'yes/no': 'Yes or no', 'choice': 'One of a list'}
MAX_FIELDS = 20      # a card's, at most (more are left out: an imported card's too)
MAX_NAME = 40        # characters
MAX_INSTRUCTION = 600
MAX_CHOICES = 20

# Asked for at the end of the prompt when the character has fields in the status line (prompts.py): the prompt's
# Status line, or this. {{status}}: those fields, as the line should give them.
STATUS_INSTRUCTION = 'End your reply with a status line, alone on its last line: [{{status}}], each value as it ' \
                     'stands at the end of your reply. Take the values from the last status line in the chat (or, ' \
                     'before there is one, from what the story has established), and change one only when your ' \
                     'reply changes it.'
_STATUS = re.compile(r'\{\{\s*status\s*\}\}', re.IGNORECASE)


def slug(name: str) -> str:
    return re.sub(r'\W+', '_', name.strip().lower()).strip('_') or 'field'


class StateField(BaseModel):
    """A value kept about {{user}}: its name, its type, what goes in it (`instruction`, {{user}} for your persona's
    name), its value when a chat starts, a number's limits, and whether replies give it in their status line."""
    name: str
    type: FieldType = 'text'
    instruction: str = ''
    choices: list[str] = Field(default_factory=list)  # for a choice
    start: str | int | bool | None = None             # when a chat starts (None: not known)
    minimum: int | None = None                        # a number's limits (None: none)
    maximum: int | None = None
    status: bool = False                              # in the status line replies end with

    @property
    def key(self) -> str:
        """The field in the answer: its name, in lower case, words joined by _."""
        return slug(self.name)

    @property
    def typed_start(self) -> str | int | bool | None:
        """Its value when a chat starts, if it's one of its type (None: not known)."""
        return self.typed(self.start)

    def typed(self, value: Any) -> str | int | bool | None:
        """`value` as one of the field's (a number within its limits; a choice among its choices), or None if it
        can't be."""
        if value is None or isinstance(value, str) and not value.strip() and self.type != 'text':
            return None
        if self.type == 'text':
            return value.strip() if isinstance(value, str) else None
        if self.type == 'number':
            if isinstance(value, bool):
                return None
            if isinstance(value, str):
                found = re.search(r'-?\d+', value.replace(',', ''))
                if not found:
                    return None
                value = int(found[0])
            return self.clamp(int(value)) if isinstance(value, int | float) else None
        if self.type == 'yes/no':
            if isinstance(value, bool):
                return value
            said = str(value).strip().lower()
            return True if said in ('yes', 'true', 'y', 'on') else False if said in ('no', 'false', 'n', 'off') \
                else None
        said = str(value).strip().lower()
        return next((c for c in self.choices if c.strip().lower() == said), None) \
            or next((c for c in self.choices if said.startswith(c.strip().lower()) and c.strip()), None)

    def clamp(self, value: int) -> int:
        if self.minimum is not None:
            value = max(value, self.minimum)
        if self.maximum is not None:
            value = min(value, self.maximum)
        return value

    def limits(self) -> str:
        """'from 0 to 20', 'at least 0', 'at most 20', or ''."""
        low, high = self.minimum, self.maximum
        return f'from {low} to {high}' if low is not None and high is not None else f'at least {low}' \
            if low is not None else f'at most {high}' if high is not None else ''


DEFAULT_FIELDS: tuple[StateField, ...] = (
    StateField(name='Clothing', instruction='the clothes {user} currently wears, as last established. Ignore '
                                            'temporary adjustments, such as loosening clothing for an examination.'),
    StateField(name='Condition', instruction='{user}\'s current injuries, illnesses, curses, exhaustion and other '
                                             'lasting physical or magical effects. Exclude passing restraints, moods '
                                             'and individual treatments such as taking a pill or receiving an '
                                             'injection. Use an empty string when the last previously recorded '
                                             'condition has ended.'),
    StateField(name='Carrying', instruction='the items {user} currently has on them or carries, as last established, '
                                            'such as weapons, tools, money, documents and keepsakes. Ignore items '
                                            'only handled in passing, such as a cup at a meal. Use an empty string '
                                            'when {user} has nothing on them.'),
)


def from_card(raw: Any) -> list[StateField]:
    """The fields a card carries (extensions.reality_later.tracked: cards.py), those that read: names and texts
    clipped, MAX_FIELDS at most, a name once. A card from elsewhere may hold anything."""
    found: list[StateField] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get('name'), str) or not item['name'].strip():
            continue
        kind = item.get('type') if item.get('type') in TYPE_NAMES else 'text'
        choices = [c.strip()[:MAX_NAME] for c in item.get('choices') or [] if isinstance(c, str) and c.strip()] \
            if isinstance(item.get('choices'), list) else []

        def whole(value: Any) -> int | None:
            return int(value) if isinstance(value, int | float) and not isinstance(value, bool) \
                and abs(value) < 10 ** 12 else None
        field = StateField(name=item['name'].strip()[:MAX_NAME], type=kind,
                           instruction=item['instruction'][:MAX_INSTRUCTION] if isinstance(item.get('instruction'), str)
                           else '', choices=list(dict.fromkeys(choices))[:MAX_CHOICES],
                           minimum=whole(item.get('minimum')), maximum=whole(item.get('maximum')),
                           status=item.get('status') is True)
        if field.minimum is not None and field.maximum is not None and field.minimum > field.maximum:
            field.minimum, field.maximum = field.maximum, field.minimum
        start = item.get('start')
        field.start = field.typed(start[:MAX_INSTRUCTION] if isinstance(start, str) else start) \
            if isinstance(start, str | int | float | bool) else None
        if field.key not in seen and len(found) < MAX_FIELDS:
            seen.add(field.key)
            found.append(field)
    return found


def to_card(fields: Iterable[StateField]) -> list[dict]:
    """The fields as a card carries them (from_card(), the other way)."""
    def one(field: StateField) -> dict:
        data: dict[str, Any] = {'name': field.name.strip(), 'type': field.type, 'instruction': field.instruction}
        if field.type == 'choice':
            data['choices'] = list(field.choices)
        if field.typed_start is not None:
            data['start'] = field.typed_start
        if field.type == 'number':
            data.update({k: v for k, v in (('minimum', field.minimum), ('maximum', field.maximum)) if v is not None})
        if field.status:
            data['status'] = True
        return data
    return [one(f) for f in fields if f.name.strip()]


def fields_of(character: Any) -> tuple[StateField, ...]:
    """The fields a character's chats keep: its card's (those named, the first of each key, MAX_FIELDS at most), or
    the defaults. (`character`: a Character, or None.)"""
    seen: set[str] = set()
    found: list[StateField] = []
    for field in getattr(character, 'tracked', None) or []:
        if field.name.strip() and field.key not in seen:
            seen.add(field.key)
            found.append(field)
    return tuple(found[:MAX_FIELDS]) or DEFAULT_FIELDS


def starts(fields: Iterable[StateField]) -> dict[str, Any]:
    """The fields' values when a chat starts, by key (those known)."""
    return {f.key: f.typed_start for f in fields if f.typed_start is not None}


def instruction_of(field: StateField, user: str, char: str = '', pronouns: Sequence[str] | None = None) -> str:
    """Its instruction, with your persona's name for {{user}} (or {user}, as the defaults have it), the character's
    for {{char}}, your pronouns for theirs."""
    return fill(re.sub(r'(?<!\{)\{user\}(?!\})', '{{user}}', field.instruction), user=user, char=char,
                pronouns=pronouns)


def status_fields(fields: Iterable[StateField]) -> list[StateField]:
    return [f for f in fields if f.status]


def status_line(fields: Sequence[StateField]) -> str:
    """The status line's shape, for {{status}}: 'HP: … · Gold: … · Cursed: yes or no · Form: human or wolf'."""
    def value(field: StateField) -> str:
        if field.type == 'yes/no':
            return 'yes or no'
        if field.type == 'choice' and field.choices:
            return ' or '.join(c for c in field.choices if c.strip())
        return '…'
    return ' · '.join(f'{f.name}: {value(f)}' for f in fields)


def status_instruction(template: str, fields: Sequence[StateField]) -> str:
    """The status line's instruction: `template` (the prompt's, as sent; STATUS_INSTRUCTION if empty), its
    {{status}} filled for these fields (those in the status line)."""
    return _STATUS.sub(lambda _: status_line(fields), template.strip() or STATUS_INSTRUCTION)


def last_status(texts: Sequence[str], fields: Sequence[StateField]) -> dict[str, Any]:
    """The values of the fields in the status line (`fields`), from the last status line in these messages (the
    AI's, oldest first): the last line of a message that gives one or more of them as "Name: value" ("Name value"
    in [brackets] too). {} if there's none."""
    wanted = status_fields(fields)
    if not wanted:
        return {}
    for text in reversed(texts):
        lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
        if not lines:
            continue
        line = lines[-1]
        bracketed = line.startswith('[') and line.endswith(']')
        found: dict[str, Any] = {}
        for field in wanted:
            pattern = rf'(?<!\w){re.escape(field.name.strip())}\s*{"[:=]?" if bracketed else "[:=]"}\s*([^·|\[\]\n;]+)'
            match = re.search(pattern, line, re.IGNORECASE)
            if match:
                value = field.typed(match[1].strip().rstrip(',.').strip())
                if value is not None:
                    found[field.key] = value
        if found:
            return found
    return {}
