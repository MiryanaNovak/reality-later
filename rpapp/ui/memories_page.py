"""The Memory page of a chat: what the AI keeps of its story (memory.py), to see.

    /conversations/<conversation id>/memories

Your persona's state (the fields the character's card names, or the defaults: fields.py), the characters met, the
open plotlines, the people and the events, as the memory has them now, each to edit (or delete; plotlines to end,
and new ones to add: ui/memory_editor.py), and your persona's state when the chat starts, yours to set over the
card's (memory.py); then the updates, the newest first, your edits among them: which messages each read, what it
changed, and what in its answer couldn't be used; your edits, to undo (or redo). The last updates may not be in
effect yet (read ahead, or their messages back in the prompt): said so. Your edits count right away. Not while an
update is being written. Then the requests to the model, the last ones kept, answered or not, each to see in full
(ui/memory_request_view.py): what it was sent, its thinking and its answer.
"""
from __future__ import annotations

from itertools import groupby

from nicegui import ui

from ..conversations import Conversation, ConversationStore
from ..days import current_day
from ..fields import DEFAULT_FIELDS, StateField, starts
from ..memory import (
    KEEP_REQUESTS,
    Acquaintance,
    Event,
    Memory,
    MemoryEdit,
    MemoryRequest,
    MemoryState,
    MemoryStep,
    Person,
    Plotline,
    apply_changes,
    apply_edit,
    edit_applies,
    shown_value,
)
from ..replies import Replies
from .list_view import plural
from .memory_editor import (
    DELETE,
    END,
    NOT_KNOWN,
    edit_event,
    edit_field,
    edit_met,
    edit_person,
    edit_plotline,
    end_plotline,
)
from .memory_request_view import facts, messages_read, outcome, show_memory_request
from .widgets import page_header


class MemoriesPage:
    def __init__(self, conversation: Conversation, *, store: ConversationStore, replies: Replies,
                 char_name: str, user_name: str = 'You', fields: tuple[StateField, ...] = DEFAULT_FIELDS) -> None:
        self.conversation = conversation
        self.fields = fields                # (the character's: fields.fields_of())
        self.defaults = starts(fields)      # (their values when a chat starts, as the card says)
        self.store = store
        self.replies = replies
        self.char_name = char_name
        self.user_name = user_name
        self.chat_path = f'/conversations/{conversation.id}'

    def build(self) -> None:
        page_header('Memory', subtitle=f'What the AI keeps of "{self.conversation.title}"', back=self.chat_path)
        self._content()

    @ui.refreshable_method
    def _content(self) -> None:
        c = self.conversation
        settings = self.replies.current_settings()
        if not settings.memory.enabled:
            ui.label('The memory is off: Settings › Memory turns it on.').classes('muted').mark('memory-off')
        if self.replies.remembering(c.id):
            ui.label('The memory is being updated: what it reads shows here once it\'s done.') \
                .classes('muted').mark('memory-busy')
        memory = self.store.memories.get(c.id)
        if memory.paused is not None and settings.memory.enabled:
            paused = memory.paused
            with ui.column().classes('gap-0').mark('memory-paused'):
                why = 'you stopped its last update' if paused.stopped else 'its last update failed'
                ui.label(f'The memory is paused: {why}, and no update starts by itself until you press Retry, at the '
                         f'bottom of the chat.') \
                    .classes('muted' if paused.stopped else 'text-negative')
                if paused.error:
                    ui.label(paused.error).classes('text-sm muted')
        requests = self.store.memory_requests_of(c.id)
        self.positions = {m.id: i for i, m in enumerate(c.messages, start=1)}
        self.today = current_day(c.messages)  # (a new event's, or an ending's, to start with)
        ids = [m.id for m in c.messages]
        if not memory.steps:
            ui.label('Nothing read yet. The memory reads the messages as they leave the prompt, about 15 at a time, '
                     'just before the prompt has to drop them: nothing has to leave yet. Replies get what\'s here '
                     'from the first one: add what they should know.').classes('muted').mark('memory-empty')
        else:
            read = ids.index(memory.read_until) + 1 if memory.read_until in ids else 0
            ui.label(f'Written from the messages as they leave the prompt: {plural(read, "message")} read so far, '
                     f'up to day {current_day(c.messages[:read])}. Replies get it as it was where their prompt\'s '
                     f'chat starts, with your edits.').classes('muted -mt-2').mark('memory-intro')
        if memory.steps or memory.edits:
            self._state()
        self._start(memory)
        state = memory.now(self.defaults)
        self._met(state)
        self._plotlines(state)
        self._people(state)
        self._events(state)
        if memory.steps or memory.edits:
            ahead = len(memory.steps) - memory.in_effect(ids, self.replies.messages_left_out(c))
            self._updates(memory, ids, ahead, {r.id: r for r in requests})
        self._requests(requests)

    # -- your edits ----------------------------------------------------------------------

    def _save_edit(self, edit: MemoryEdit) -> None:
        """Keep one of your edits (not while an update is being written: it would be written over what you saw)."""
        cid = self.conversation.id
        if self.replies.remembering(cid):
            ui.notify('The memory is being updated: edit it once that\'s done.', type='warning')
            return
        saved = self.store.memories.get(cid)
        saved.edit(edit)
        self.store.memories.save(saved)
        self._edited()

    def _edited(self) -> None:
        if self.replies.vectors is not None:  # (changed people and events: vectorized again)
            self.replies.vectors.soon('memories', self.conversation.id)
        self._content.refresh()

    def _new_id(self, attr: str) -> int:
        """A new plotline's, person's or event's id: one never used (memory.MemoryEdit)."""
        return getattr(self.store.memories.get(self.conversation.id).now(self.defaults), attr) + 1

    async def _edit_field(self, field: StateField, value: object) -> None:
        got = await edit_field(field, value, self.user_name)
        if got is None:
            return
        item = None if got == NOT_KNOWN else got
        shown = shown_value(None if item is None else item['value'])
        self._save_edit(MemoryEdit(kind='state', target=field.key, item=item, title=f'{field.name}: {shown}'))

    async def _edit_met(self, met: Acquaintance | None) -> None:
        got = await edit_met(met)
        if got is None:
            return
        if got == DELETE:
            edit = MemoryEdit(kind='met', target=met.name, title=f'Character met: {met.name} deleted')
        elif met is None:
            edit = MemoryEdit(kind='met', target=got['name'], item=got, new=True,
                              title=f'Character met: {got["name"]} added')
        else:
            renamed = f'{met.name} → {got["name"]}' if got['name'] != met.name else met.name
            edit = MemoryEdit(kind='met', target=met.name, item=got, title=f'Character met: {renamed} changed')
        self._save_edit(edit)

    async def _edit_plotline(self, plotline: Plotline | None) -> None:
        got = await edit_plotline(plotline)
        if got is None:
            return
        if got == END:
            ending = await end_plotline(plotline, self.today)
            if not isinstance(ending, dict):
                return
            edit = MemoryEdit(kind='ending', target=str(plotline.id), item=ending,
                              new_id=self._new_id('last_event_id'), title=f'Plotline "{plotline.title}" ended')
        elif got == DELETE:
            edit = MemoryEdit(kind='plotline', target=str(plotline.id), title=f'Plotline "{plotline.title}" deleted')
        elif plotline is None:
            edit = MemoryEdit(kind='plotline', target=str(self._new_id('last_plotline_id')), item=got, new=True,
                              title=f'Plotline "{got["title"]}" added')
        else:
            edit = MemoryEdit(kind='plotline', target=str(plotline.id), item=got,
                              title=f'Plotline "{got["title"]}" changed')
        self._save_edit(edit)

    async def _edit_person(self, person: Person | None) -> None:
        got = await edit_person(person)
        if got is None:
            return
        if got == DELETE:
            edit = MemoryEdit(kind='person', target=str(person.id), title=f'{person.name} deleted')
        elif person is None:
            edit = MemoryEdit(kind='person', target=str(self._new_id('last_person_id')), item=got, new=True,
                              title=f'{got["name"]} added')
        else:
            edit = MemoryEdit(kind='person', target=str(person.id), item=got, title=f'{got["name"]} changed')
        self._save_edit(edit)

    async def _edit_event(self, event: Event | None) -> None:
        got = await edit_event(event, self.today)
        if got is None:
            return
        if got == DELETE:
            edit = MemoryEdit(kind='event', target=str(event.id), title=f'Event "{event.title}" deleted')
        elif event is None:
            edit = MemoryEdit(kind='event', target=str(self._new_id('last_event_id')), item=got, new=True,
                              title=f'Event "{got["title"]}" added')
        else:
            edit = MemoryEdit(kind='event', target=str(event.id), item=got, title=f'Event "{got["title"]}" changed')
        self._save_edit(edit)

    def _undo(self, index: int) -> None:
        """Undo one of your edits (or redo it)."""
        cid = self.conversation.id
        if self.replies.remembering(cid):
            ui.notify('The memory is being updated: undo it once that\'s done.', type='warning')
            return
        saved = self.store.memories.get(cid)
        saved.edits[index].undone = not saved.edits[index].undone
        self.store.memories.save(saved)
        self._edited()

    @staticmethod
    def _title_row(title: str, add=None, marker: str = '') -> None:
        """A panel's title, with its Add button."""
        with ui.row().classes('w-full items-center gap-2'):
            ui.label(title).classes('panel-title')
            ui.space()
            if add is not None:
                ui.button('Add', icon='add', on_click=add).props('flat dense no-caps').mark(f'memory-add-{marker}')

    @staticmethod
    def _edit_button(on_click, marker: str) -> None:
        ui.button(icon='edit', on_click=on_click).props('flat round dense size=sm aria-label="Edit"') \
            .tooltip('Edit').classes('shrink-0').mark(marker)

    @ui.refreshable_method
    def _state(self) -> None:
        """Your persona's state now (as of every update, from the start: refreshed as you change the start)."""
        state = self.store.memories.get(self.conversation.id).now(self.defaults)
        with ui.column().classes('panel gap-1').mark('memory-state'):
            ui.label(self.user_name).classes('panel-title')
            for field in self.fields:
                value = state.state.get(field.key)
                with ui.row().classes('w-full gap-2 no-wrap items-center'):
                    ui.label(field.name).classes('text-sm text-weight-medium')
                    ui.label(shown_value(value)).classes('text-sm col').mark(f'memory-field-{field.key}')
                    self._edit_button(lambda f=field, v=value: self._edit_field(f, v), f'memory-edit-field-{field.key}')

    def _start(self, memory: Memory) -> None:
        """Your persona's state when the chat starts: yours to set (Memory.start), over the card's (fields.py). The
        memory goes on from it, and replies have it from the first one."""
        from_card = any(f.typed_start is not None for f in self.fields)
        with ui.column().classes('panel gap-1').mark('memory-start'):
            ui.label('When the chat starts').classes('panel-title')
            ui.label(f'How {self.user_name} starts this chat: the memory goes on from it, and replies have it from '
                     f'the first one. Empty: ' + ('as the character\'s card says, if it does; else not known.'
                                                 if from_card else 'not known.')).classes('text-sm muted')

            def keep(field: StateField, value: object) -> None:
                saved = self.store.memories.get(self.conversation.id)  # (again: an update may have come meanwhile)
                typed = field.typed(value) if value not in (None, '') else None
                if typed is None or typed == '':
                    saved.start.pop(field.key, None)
                else:
                    saved.start[field.key] = typed
                self.store.memories.save(saved)
                if saved.steps or saved.edits:
                    self._state.refresh()

            for field in self.fields:
                self._start_input(field, memory.start.get(field.key), keep)

    def _start_input(self, field: StateField, value: object, keep) -> None:
        """One field's starting value, as its type has it: a text, a number within its limits, yes or no, one of its
        choices. Empty: the card's (shown in the placeholder), or not known."""
        card = field.typed_start
        unset = 'Not known' if card is None else f'As the card says: {shown_card(card)}'
        marker = f'memory-start-{field.key}'
        if field.type == 'number':
            ui.number(field.name, value=value if isinstance(value, int) else None, step=1, precision=0,
                      min=field.minimum, max=field.maximum, placeholder=unset,
                      on_change=lambda e: keep(field, None if e.value is None else int(e.value))) \
                .props('dense stack-label clearable').classes('w-full').mark(marker)
        elif field.type in ('yes/no', 'choice'):
            options = {'': unset, **({True: 'Yes', False: 'No'} if field.type == 'yes/no'
                                     else {c: c for c in field.choices})}
            ui.select(options, label=field.name, value=value if value in options else '',
                      on_change=lambda e: keep(field, e.value)) \
                .props('dense stack-label').classes('w-full').mark(marker)
        else:
            text = ui.textarea(field.name, value=str(value or ''), on_change=lambda e: keep(field, e.value)) \
                .props('autogrow dense stack-label').classes('w-full').mark(marker)
            text.props['placeholder'] = unset

    def _met(self, state: MemoryState) -> None:
        with ui.column().classes('panel gap-1').mark('memory-met'):
            self._title_row('Characters met', lambda: self._edit_met(None), 'met')
            if not state.met:
                ui.label('No one yet.').classes('text-sm muted')
            for number, met in enumerate(state.met):
                with ui.row().classes('w-full gap-2 items-center no-wrap').mark('memory-acquaintance'):
                    with ui.row().classes('gap-2 items-baseline col'):
                        ui.label(met.name).classes('text-sm text-weight-medium')
                        ui.label(met.who).classes('text-sm')
                    self._edit_button(lambda m=met: self._edit_met(m), f'memory-edit-met-{number}')

    def _plotlines(self, state: MemoryState) -> None:
        with ui.column().classes('panel gap-2').mark('memory-plotlines'):
            self._title_row('Open plotlines', lambda: self._edit_plotline(None), 'plotline')
            if not state.plotlines:
                ui.label('None yet.').classes('text-sm muted')
            for plotline in state.plotlines:
                with ui.row().classes('w-full gap-2 items-start no-wrap').mark(f'memory-plotline-{plotline.id}'):
                    with ui.column().classes('gap-0 col'):
                        ui.label(plotline.title).classes('text-weight-medium')
                        ui.label(plotline.status).classes('text-sm')
                        if plotline.involves:
                            ui.label('With ' + ', '.join(plotline.involves)).classes('text-xs muted')
                    self._edit_button(lambda p=plotline: self._edit_plotline(p), f'memory-edit-plotline-{plotline.id}')

    def _people(self, state: MemoryState) -> None:
        with ui.column().classes('panel gap-2').mark('memory-people'):
            self._title_row('People', lambda: self._edit_person(None), 'person')
            if not state.people:
                ui.label('No one yet.').classes('text-sm muted')
            for person in state.people:
                with ui.row().classes('w-full gap-2 items-start no-wrap').mark(f'memory-person-{person.id}'):
                    with ui.column().classes('gap-0 col'):
                        ui.label(person.name).classes('text-weight-medium')
                        others = [k for k in person.keys if k.casefold() != person.name.casefold()]
                        if others:
                            ui.label('Also: ' + ', '.join(others)).classes('text-xs muted')
                        ui.label(person.text).classes('text-sm')
                    self._edit_button(lambda p=person: self._edit_person(p), f'memory-edit-person-{person.id}')

    def _events(self, state: MemoryState) -> None:
        with ui.column().classes('panel gap-2').mark('memory-events'):
            self._title_row('Events', lambda: self._edit_event(None), 'event')
            if not state.events:
                ui.label('None yet.').classes('text-sm muted')
            by_day = sorted(state.events, key=lambda e: (-e.day, e.id))  # (the latest day first, each in order)
            for day, events in groupby(by_day, key=lambda e: e.day):  # (before day 1: day 0, the last)
                ui.label(f'Day {day}' if day > 0 else 'Before day 1').classes('text-xs muted text-weight-medium mt-1')
                for event in events:
                    with ui.row().classes('w-full gap-2 items-start no-wrap').mark(f'memory-event-{event.id}'):
                        with ui.column().classes('gap-0 col'):
                            ui.label(event.title).classes('text-weight-medium')
                            if day <= 0 and event.when:
                                ui.label(event.when).classes('text-xs muted')
                            ui.label(event.text).classes('text-sm')
                        self._edit_button(lambda e=event: self._edit_event(e), f'memory-edit-event-{event.id}')

    def _updates(self, memory: Memory, ids: list[str], ahead: int, requests: dict[str, MemoryRequest]) -> None:
        """The updates and your edits, the newest first."""
        ui.label('Updates').classes('section-title mt-4')
        ahead_text = '' if not ahead else \
            ' The last one is still in the prompt: in effect once its messages leave it.' if ahead == 1 else \
            f' The last {ahead} are still in the prompt: in effect once their messages leave it.'
        ui.label('The newest first, your edits among them (they count right away). Deleting messages undoes the '
                 'updates that read them.' + ahead_text).classes('text-sm muted -mt-2').mark('memory-ahead')
        entries: list = []  # (each with the memory before it: what an update's summary compares with)
        state = MemoryState(state=memory.started(self.defaults))
        waiting = sorted(enumerate(memory.edits), key=lambda e: e[1].after)
        for number, step in enumerate(memory.steps):
            while waiting and waiting[0][1].after <= number:
                index, edit = waiting.pop(0)
                entries.append((index, edit, state))
                state = apply_edit(state, edit)
            entries.append((number, step, state))
            state = apply_changes(state, step.changes)
        for index, edit in waiting:
            entries.append((index, edit, state))
            state = apply_edit(state, edit)
        for number, entry, before in reversed(entries):
            if isinstance(entry, MemoryEdit):
                self._edit_entry(number, entry, before)
            else:
                self._step_entry(number, entry, before, ids, ahead, len(memory.steps), requests)

    def _step_entry(self, number: int, step: MemoryStep, before: MemoryState, ids: list[str], ahead: int,
                    steps: int, requests: dict[str, MemoryRequest]) -> None:
        first = ids.index(step.first) + 1 if step.first in ids else '?'
        last = ids.index(step.last) + 1 if step.last in ids else '?'
        with ui.column().classes('panel gap-1').mark(f'memory-step-{number}'):
            with ui.row().classes('w-full items-center gap-2'):
                ui.label(f'Messages {first}–{last}' if first != last else f'Message {first}') \
                    .classes('text-weight-medium')
                if number >= steps - ahead:
                    ui.badge('Read ahead').props('color=primary rounded outline').mark('memory-read-ahead')
                ui.space()
                ui.label(step.created_at.astimezone().strftime('%d %b, %H:%M')).classes('text-xs muted')
            ui.label(step.changes.summary(before, self.fields) or 'Nothing new to keep.').classes('text-sm')
            for note in step.notes:
                ui.label(note).classes('text-xs text-negative').mark('memory-note')
            if (request := requests.get(step.request)) is not None:
                with ui.row().classes('w-full justify-end -mb-1'):
                    ui.button('Request', icon='receipt_long',
                              on_click=lambda r=request: show_memory_request(r, positions=self.positions)) \
                        .props('flat dense no-caps').mark(f'memory-step-request-{number}')

    def _edit_entry(self, index: int, edit: MemoryEdit, before: MemoryState) -> None:
        with ui.column().classes('panel gap-1' + (' memory-undone' if edit.undone else '')) \
                .mark(f'memory-edit-{index}'):
            with ui.row().classes('w-full items-center gap-2'):
                ui.label('Your edit').classes('text-weight-medium')
                if edit.undone:
                    ui.badge('Undone').props('color=grey rounded outline').mark('memory-edit-undone')
                ui.space()
                ui.label(edit.created_at.astimezone().strftime('%d %b, %H:%M')).classes('text-xs muted')
            ui.label(edit.title).classes('text-sm' + (' muted' if edit.undone else ''))
            if not edit.undone and not edit_applies(before, edit):
                ui.label('It no longer applies: what it changed isn\'t there anymore (the update that wrote it was '
                         'undone, say).').classes('text-xs text-negative').mark('memory-edit-gone')
            with ui.row().classes('w-full justify-end -mb-1'):
                ui.button('Redo' if edit.undone else 'Undo', icon='redo' if edit.undone else 'undo',
                          on_click=lambda: self._undo(index)).props('flat dense no-caps') \
                    .mark(f'memory-edit-undo-{index}')

    def _requests(self, requests: list[MemoryRequest]) -> None:
        """The last requests to the model, answered or not: each to see in full."""
        if not requests:
            return
        ui.label('Requests to the model').classes('section-title mt-4')
        ui.label(f'The newest first: what each was sent, the model\'s thinking and its answer (a chat keeps the last '
                 f'{KEEP_REQUESTS}).').classes('text-sm muted -mt-2').mark('memory-requests')
        for number, request in enumerate(requests):
            with ui.column().classes('panel gap-1').mark(f'memory-request-{number}'):
                with ui.row().classes('w-full items-center gap-2'):
                    label = messages_read(request.reading, self.positions)
                    if request.batches > 1:
                        label += f' (batch {request.batch} of {request.batches})'
                    ui.label(label).classes('text-weight-medium')
                    ui.space()
                    made = request.made_at.astimezone()
                    ui.label(made.strftime('%d %b, %H:%M')).classes('text-xs muted')
                ui.label(outcome(request)).classes('text-sm' + (' text-negative' if request.problem else ''))
                with ui.row().classes('w-full items-center no-wrap gap-2'):
                    ui.label(facts(request, when=False)).classes('text-xs muted min-w-0 col')
                    ui.button('Details', icon='receipt_long',
                              on_click=lambda r=request: show_memory_request(r, positions=self.positions)) \
                        .props('flat dense no-caps').classes('shrink-0').mark(f'memory-request-details-{number}')


def shown_card(value: object) -> str:
    """A card's starting value, as said: yes or no; the rest as it is."""
    return 'yes' if value is True else 'no' if value is False else str(value)
