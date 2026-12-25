"""Editing the memory (the Memory page, ui/memories_page.py): a dialog for each thing it keeps.

Each asks for the thing as it should be and gives it back as a MemoryEdit's item (memory.py), or DELETE, or END (a
plotline: then how it ended, end_plotline()), or None (cancelled). The page keeps it as one of your edits, in the
memory's history, to undo.
"""
from __future__ import annotations

from typing import Any, Literal

from nicegui import ui

from ..fields import StateField
from ..memory import Acquaintance, Event, Person, Plotline, shown_value
from .form import keep_typed
from .widgets import Dialog

DELETE: Literal['delete'] = 'delete'
END: Literal['end'] = 'end'
NOT_KNOWN: Literal['not known'] = 'not known'
Edited = dict[str, Any] | Literal['delete', 'end', 'not known'] | None


async def _ask(title: str, marker: str, fill, *, can_delete: bool = False, can_end: bool = False,
               can_unset: bool = False, about: str = '') -> Edited:
    """A dialog: `fill()` puts its inputs in and returns a function that gives the item, or a problem (a str)."""
    with ui.context.client.layout, Dialog() as dialog, ui.card().classes('dialog-card').mark(marker):
        ui.label(title).classes('panel-title')
        if about:
            ui.label(about).classes('text-sm muted -mt-2')
        read = fill()
        problem = ui.label('').classes('text-sm text-negative').mark('memory-edit-problem')
        problem.set_visibility(False)

        def save() -> None:
            item = read()
            if isinstance(item, str):
                problem.set_text(item)
                problem.set_visibility(True)
                return
            dialog.submit(item)
        with ui.row().classes('w-full items-center gap-2'):
            if can_delete:
                ui.button('Delete', icon='delete_outline', on_click=lambda: dialog.submit(DELETE)) \
                    .props('flat no-caps color=negative').mark('memory-edit-delete')
            if can_end:
                ui.button('End it', icon='flag', on_click=lambda: dialog.submit(END)) \
                    .props('flat no-caps').mark('memory-edit-end')
            if can_unset:
                ui.button('Not known', on_click=lambda: dialog.submit(NOT_KNOWN)) \
                    .props('flat no-caps').mark('memory-edit-unset')
            ui.space()
            ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat')
            ui.button('Save', on_click=save).props('unelevated').mark('memory-edit-save')
    result = await dialog
    try:
        dialog.delete()
    except (ValueError, KeyError):  # (the tab was closed meanwhile)
        pass
    return result


def _text(label: str, value: str, marker: str, *, long: bool = False) -> Any:
    if long:
        return ui.textarea(label, value=value).props('autogrow dense').classes('w-full').mark(marker)
    return ui.input(label, value=value).props('dense').classes('w-full').mark(marker)


def _names(label: str, value: list[str], marker: str) -> Any:
    return keep_typed(ui.input_chips(label, value=list(value), new_value_mode='add-unique'), split=',') \
        .props('dense hint="Type one, then Enter"').classes('w-full').mark(marker)


def _clean(values: Any) -> list[str]:
    return list(dict.fromkeys(v.strip() for v in values or [] if isinstance(v, str) and v.strip()))


async def edit_field(field: StateField, value: Any, user: str) -> Edited:
    """Your persona's field, now: {"value": ...} (as its type has it), or NOT_KNOWN."""
    def fill():
        if field.type == 'number':
            box = ui.number(field.name, value=value if isinstance(value, int) else None, step=1, precision=0,
                            min=field.minimum, max=field.maximum).props('dense').classes('w-full') \
                .mark('memory-edit-value')
        elif field.type in ('yes/no', 'choice'):
            options = {True: 'Yes', False: 'No'} if field.type == 'yes/no' else {c: c for c in field.choices}
            box = ui.select(options, label=field.name, value=value if value in options else None) \
                .props('dense').classes('w-full').mark('memory-edit-value')
        else:
            box = _text(field.name, value if isinstance(value, str) else '', 'memory-edit-value', long=True)
            ui.label('Empty: none (nothing to tell). "Not known": the memory doesn\'t know yet.') \
                .classes('text-xs muted')

        def read():
            if field.type == 'text':
                return {'value': (box.value or '').strip()}
            typed = field.typed(box.value)
            return 'Choose a value, or "Not known".' if typed is None else {'value': typed}
        return read
    return await _ask(f'{user}: {field.name}', 'memory-edit-field', fill, can_unset=True,
                      about=f'Now: {shown_value(value)}. The messages read after this still come first.')


async def edit_met(met: Acquaintance | None) -> Edited:
    """A character met: {"name", "who"}."""
    def fill():
        name = _text('Name', met.name if met else '', 'memory-edit-name')
        who = _text('Who they are to you', met.who if met else '', 'memory-edit-who', long=True)

        def read():
            if not (name.value or '').strip():
                return 'Give a name.'
            return {'name': name.value.strip(), 'who': (who.value or '').strip()}
        return read
    return await _ask('Character met' if met else 'A character met', 'memory-edit-met', fill, can_delete=bool(met))


async def edit_plotline(plotline: Plotline | None) -> Edited:
    """An open plotline: {"title", "status", "involves"}, or END."""
    def fill():
        title = _text('Title', plotline.title if plotline else '', 'memory-edit-title')
        status = _text('Where it stands', plotline.status if plotline else '', 'memory-edit-status', long=True)
        involves = _names('Who\'s involved', plotline.involves if plotline else [], 'memory-edit-involves')

        def read():
            if not (title.value or '').strip():
                return 'Give it a title.'
            return {'title': title.value.strip(), 'status': (status.value or '').strip(),
                    'involves': _clean(involves.value)}
        return read
    return await _ask('Open plotline' if plotline else 'A new plotline', 'memory-edit-plotline', fill,
                      can_delete=bool(plotline), can_end=bool(plotline),
                      about='"End it" makes it an event, as when the memory ends one; Delete forgets it.'
                      if plotline else '')


async def end_plotline(plotline: Plotline, day: int) -> Edited:
    """How it ended: {"ending", "day", "when"} (an event: '<title>: how it ended')."""
    def fill():
        ending = _text('How it ended', '', 'memory-edit-ending', long=True)
        when = _day_inputs(day, '')

        def read():
            if not (ending.value or '').strip():
                return 'Say how it ended.'
            return {'ending': ending.value.strip(), **when()}
        return read
    return await _ask(f'End "{plotline.title}"', 'memory-edit-ending-dialog', fill,
                      about='It becomes an event: "' + plotline.title + ': how it ended".')


async def edit_person(person: Person | None) -> Edited:
    """A person: {"name", "keys", "text"} (keys: their name first, then their other names)."""
    def fill():
        name = _text('Name', person.name if person else '', 'memory-edit-name')
        others = [k for k in person.keys if k.casefold() != person.name.casefold()] if person else []
        keys = _names('Other names and titles', others, 'memory-edit-keys')
        text = _text('What\'s known of them', person.text if person else '', 'memory-edit-text', long=True)

        def read():
            if not (name.value or '').strip():
                return 'Give a name.'
            named = name.value.strip()
            return {'name': named, 'keys': _clean([named, *keys.value]), 'text': (text.value or '').strip()}
        return read
    return await _ask('Person' if person else 'A new person', 'memory-edit-person', fill, can_delete=bool(person),
                      about='Replies get them when their names come up in the chat, or by meaning.')


async def edit_event(event: Event | None, day: int) -> Edited:
    """An event: {"day", "when", "title", "text"} (day 0: before day 1, `when` says when)."""
    def fill():
        title = _text('Title', event.title if event else '', 'memory-edit-title')
        text = _text('What happened', event.text if event else '', 'memory-edit-text', long=True)
        when = _day_inputs(event.day if event else day, event.when if event else '')

        def read():
            if not (title.value or '').strip():
                return 'Give it a title.'
            return {'title': title.value.strip(), 'text': (text.value or '').strip(), **when()}
        return read
    return await _ask('Event' if event else 'A new event', 'memory-edit-event', fill, can_delete=bool(event))


def _day_inputs(day: int, when: str):
    """The day (0: before day 1, then when); gives a function returning {"day", "when"}."""
    with ui.row().classes('w-full items-start gap-3 no-wrap'):
        number = ui.number('Day', value=max(day, 0), min=0, step=1, precision=0).props('dense') \
            .classes('w-24').mark('memory-edit-day')
        before = ui.input('When, before day 1', value=when).props('dense').classes('grow') \
            .mark('memory-edit-when')
        before.props['placeholder'] = 'e.g. two weeks before'
    before.bind_visibility_from(number, 'value', backward=lambda v: not v)
    ui.label('Day 0: before the story\'s first day.').classes('text-xs muted -mt-2')

    def read() -> dict[str, Any]:
        days = max(int(number.value or 0), 0)
        return {'day': days, 'when': (before.value or '').strip() if days == 0 else ''}
    return read
