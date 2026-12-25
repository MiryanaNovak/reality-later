"""The character editor's "Tracked about {{user}}": what the memory of its chats keeps about your persona (fields.py).

Each field: its name, its type (a text, a number, yes or no, one of a list), what goes in it (for the AI), its value
when a chat starts, a number's limits, a list's choices, and whether replies give it in their status line. None: the
default fields (Clothing, Condition, Carrying), which "Start from the defaults" copies here to change.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from typing import Any

from nicegui import ui

from ..characters import Character
from ..fields import (
    DEFAULT_FIELDS,
    MAX_CHOICES,
    MAX_FIELDS,
    MAX_INSTRUCTION,
    MAX_NAME,
    TYPE_NAMES,
    StateField,
    status_line,
)
from .form import Form, keep_typed
from .widgets import confirm

ABOUT = ('What the memory of its chats keeps about {{user}}, and how replies end. Each field has a name, a type and '
         'what goes in it, said for the AI. The memory keeps each one up to date from the messages it reads, and '
         'replies get them all, in the memory\'s section of the prompt. A field "in the status line": every reply '
         'ends with a line of those fields\' values, which the memory then takes as they are. None here: the default '
         'ones (Clothing, Condition, Carrying). In the character\'s card when you export or publish it.')
SHORT = 'What the memory keeps about you'
PLACEHOLDERS = {
    'text': 'e.g. the spells {{user}} knows, as last established',
    'number': 'e.g. {{user}}\'s hit points: 20 when unhurt, lower with each wound, back up with rest or healing',
    'yes/no': 'e.g. whether {{user}} is under the witch\'s curse',
    'choice': 'e.g. the form {{user}} is in: human, or wolf on full-moon nights',
}


def tracked_editor(character: Character, form: Form) -> None:
    """The fields, each to edit or delete; then Add a field (and, with none, Start from the defaults)."""
    def saved() -> None:
        if form.on_change:
            form.on_change()

    def changed() -> None:  # (a field added, deleted, moved, or its type changed: redrawn)
        saved()
        fields.refresh()

    def add() -> None:
        character.tracked = [*character.tracked, StateField(name=f'Field {len(character.tracked) + 1}')]
        changed()

    def from_defaults() -> None:
        character.tracked = [f.model_copy(update={'instruction': re.sub(r'(?<!\{)\{user\}(?!\})', '{{user}}',
                                                                        f.instruction)}) for f in DEFAULT_FIELDS]
        changed()

    async def remove(index: int) -> None:
        field = character.tracked[index]
        if field.instruction.strip() and not await confirm(f'Delete "{field.name}"?',
                                                           'Chats will stop keeping it.', 'Delete'):
            return
        character.tracked = [f for i, f in enumerate(character.tracked) if i != index]
        changed()

    def move_up(index: int) -> None:
        tracked = list(character.tracked)
        tracked[index - 1], tracked[index] = tracked[index], tracked[index - 1]
        character.tracked = tracked
        changed()

    @ui.refreshable
    def notes() -> None:
        """Names given twice; the status line replies end with. (Redrawn as names and switches change.)"""
        tracked = [f for f in character.tracked if f.name.strip()]
        twice = [key for key, n in Counter(f.key for f in tracked).items() if n > 1]
        if twice:
            names = ', '.join(dict.fromkeys(f'"{f.name}"' for f in tracked if f.key in twice))
            ui.label(f'Fields with the same name ({names}): only the first is kept.') \
                .classes('text-sm text-negative').mark('tracked-twice')
        if in_status := [f for f in tracked if f.status]:
            ui.label(f'Replies end with: [{status_line(in_status)}]').classes('text-sm muted') \
                .mark('tracked-status-line')

    def edited() -> None:  # (a name, a text, a value...: saved, the notes redrawn)
        saved()
        notes.refresh()

    @ui.refreshable
    def fields() -> None:
        tracked = character.tracked
        if not tracked:
            ui.label('None: its chats keep the default fields, Clothing, Condition and Carrying.') \
                .classes('text-sm muted').mark('tracked-none')
        for index, field in enumerate(tracked):
            _field(field, index, edited, changed, remove, move_up)
        notes()
        with ui.row().classes('gap-2'):
            if len(tracked) < MAX_FIELDS:
                ui.button('Add a field', icon='add', on_click=add).props('outline').mark('tracked-add')
            if not tracked:
                ui.button('Start from the defaults', icon='content_copy', on_click=from_defaults) \
                    .props('flat no-caps').mark('tracked-defaults')

    fields()


def _field(field: StateField, index: int, edited: Callable[[], None], changed: Callable[[], None],
           remove: Callable[[int], Any], move_up: Callable[[int], None]) -> None:
    """One field: name, type, what goes in it, its choices, its value when a chat starts, its limits, the status
    line. `edited`: after a change that keeps its look; `changed`, after one that changes it (its type)."""
    with ui.column().classes('w-full gap-2 tracked-field').mark(f'tracked-{index}'):
        with ui.row().classes('w-full items-start gap-2 no-wrap'):
            def named(e: Any) -> None:
                field.name = (e.value or '').strip()[:MAX_NAME]
                edited()
            ui.input('Name', value=field.name, on_change=named).props(f'dense maxlength={MAX_NAME}') \
                .classes('grow').mark('tracked-name')

            def typed(e: Any) -> None:
                field.type = e.value
                field.start = field.typed(field.start)
                changed()
            ui.select(TYPE_NAMES, label='Type', value=field.type, on_change=typed).props('dense') \
                .classes('w-40').mark('tracked-type')
            if index > 0:
                ui.button(icon='arrow_upward', on_click=lambda: move_up(index)) \
                    .props('flat round dense aria-label="Move up"').tooltip('Move up').mark('tracked-up')
            ui.button(icon='delete_outline', on_click=lambda: remove(index)) \
                .props('flat round dense aria-label="Delete the field"').tooltip('Delete the field') \
                .mark('tracked-delete')

        def instructed(e: Any) -> None:
            field.instruction = e.value or ''
            edited()
        instruction = ui.textarea('What goes in it', value=field.instruction, on_change=instructed) \
            .props(f'autogrow dense maxlength={MAX_INSTRUCTION}').classes('w-full').mark('tracked-instruction')
        instruction.props['placeholder'] = PLACEHOLDERS[field.type]
        start: Any = None
        if field.type == 'choice':
            def chosen(e: Any) -> None:
                field.choices = list(dict.fromkeys(c.strip()[:MAX_NAME] for c in e.value or [] if c.strip()))
                field.choices = field.choices[:MAX_CHOICES]
                field.start = field.typed(field.start)
                start.set_options(_options(field), value=field.start if field.start is not None else '')
                edited()
            keep_typed(ui.input_chips('Choices', value=list(field.choices), new_value_mode='add-unique',
                                      on_change=chosen), split=',') \
                .props('dense hint="Type one, then Enter"').classes('w-full').mark('tracked-choices')
        with ui.row().classes('w-full items-center gap-3'):
            start = _start(field, edited)
            if field.type == 'number':
                for attr, label in (('minimum', 'At least'), ('maximum', 'At most')):
                    def limit(e: Any, attr: str = attr) -> None:
                        setattr(field, attr, None if e.value is None else int(e.value))
                        start.props[{'minimum': 'min', 'maximum': 'max'}[attr]] = getattr(field, attr)
                        start.update()
                        edited()
                    ui.number(label, value=getattr(field, attr), step=1, precision=0, placeholder='No limit',
                              on_change=limit).props('dense clearable').classes('w-28').mark(f'tracked-{attr}')

            def in_status(e: Any) -> None:
                field.status = bool(e.value)
                edited()
            ui.switch('In the status line', value=field.status, on_change=in_status).mark('tracked-status')


def _options(field: StateField) -> dict[Any, str]:
    return {'': 'Not known', **({True: 'Yes', False: 'No'} if field.type == 'yes/no'
                                else {c: c for c in field.choices})}


def _start(field: StateField, edited: Callable[[], None]) -> Any:
    """Its value when a chat starts (a chat's Memory page can set its own): empty, not known."""
    def started(value: Any) -> None:
        field.start = field.typed(value) if value not in (None, '') else None
        edited()
    if field.type == 'number':
        return ui.number('When a chat starts', value=field.start if isinstance(field.start, int) else None, step=1,
                         precision=0, min=field.minimum, max=field.maximum, placeholder='Not known',
                         on_change=lambda e: started(None if e.value is None else int(e.value))) \
            .props('dense clearable').classes('w-40').mark('tracked-start')
    if field.type in ('yes/no', 'choice'):
        options = _options(field)
        return ui.select(options, label='When a chat starts', value=field.start if field.start in options else '',
                         on_change=lambda e: started(e.value)).props('dense').classes('w-40').mark('tracked-start')
    text = ui.input('When a chat starts', value=field.start if isinstance(field.start, str) else '',
                    on_change=lambda e: started(e.value)).props('dense').classes('grow').mark('tracked-start')
    text.props['placeholder'] = 'Not known'
    return text
