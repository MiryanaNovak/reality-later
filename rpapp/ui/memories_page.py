"""The Memory page of a chat: what the AI keeps of its story (memory.py), to see.

    /conversations/<conversation id>/memories

Your persona's state, the characters met, the open plotlines, the people and the events, as the memory's last update
left them, and your persona's state when the chat starts, yours to set (the only thing to edit here: memory.py); then the updates, the newest first: which messages each read, what it changed, and what in its answer
couldn't be used. The last ones may not be in effect yet (read ahead, or their messages back in the prompt): said
so. Then the requests to the model, the last ones kept, answered or not, each to see in full
(ui/memory_request_view.py): what it was sent, its thinking and its answer.
"""
from __future__ import annotations

from itertools import groupby

from nicegui import ui

from ..conversations import Conversation, ConversationStore
from ..days import current_day
from ..memory import (
    DEFAULT_FIELDS,
    KEEP_REQUESTS,
    Memory,
    MemoryRequest,
    MemoryState,
    apply_changes,
    shown_value,
)
from ..replies import Replies
from .list_view import plural
from .memory_request_view import facts, messages_read, outcome, show_memory_request
from .widgets import page_header


class MemoriesPage:
    def __init__(self, conversation: Conversation, *, store: ConversationStore, replies: Replies,
                 char_name: str, user_name: str = 'You') -> None:
        self.conversation = conversation
        self.store = store
        self.replies = replies
        self.char_name = char_name
        self.user_name = user_name
        self.chat_path = f'/conversations/{conversation.id}'

    def build(self) -> None:
        c = self.conversation
        page_header('Memory', subtitle=f'What the AI keeps of "{c.title}"', back=self.chat_path)
        settings = self.replies.current_settings()
        if not settings.memory.enabled:
            ui.label('The memory is off: Settings › Memory turns it on.').classes('muted').mark('memory-off')
        if self.replies.remembering(c.id):
            ui.label('The memory is being updated: what it reads shows here once it\'s done.') \
                .classes('muted').mark('memory-busy')
        memory = self.store.memories.get(c.id)
        requests = self.store.memory_requests_of(c.id)
        self.positions = {m.id: i for i, m in enumerate(c.messages, start=1)}
        if not memory.steps:
            ui.label('Nothing kept yet. The memory reads the messages as they leave the prompt, about 15 at a time, '
                     'just before the prompt has to drop them: nothing has to leave yet.') \
                .classes('muted').mark('memory-empty')
            self._start(memory)
            self._requests(requests)
            return
        ids = [m.id for m in c.messages]
        ahead = len(memory.steps) - memory.in_effect(ids, self.replies.messages_left_out(c))
        read = ids.index(memory.read_until) + 1 if memory.read_until in ids else 0
        ui.label(f'Written from the messages as they leave the prompt: {plural(read, "message")} read so far, '
                 f'up to day {current_day(c.messages[:read])}. Replies get it as it was where their prompt\'s '
                 f'chat starts.').classes('muted -mt-2').mark('memory-intro')
        self._state()
        self._start(memory)
        state = memory.now()
        self._met(state)
        self._plotlines(state)
        self._people(state)
        self._events(state)
        self._updates(memory, ids, ahead, {r.id: r for r in requests})
        self._requests(requests)

    @ui.refreshable_method
    def _state(self) -> None:
        """Your persona's state now (as of every update, from the start: refreshed as you change the start)."""
        state = self.store.memories.get(self.conversation.id).now()
        with ui.column().classes('panel gap-1').mark('memory-state'):
            ui.label(self.user_name).classes('panel-title')
            for field in DEFAULT_FIELDS:
                with ui.row().classes('gap-2 no-wrap items-baseline'):
                    ui.label(field.name).classes('text-sm text-weight-medium')
                    ui.label(shown_value(state.state.get(field.key))).classes('text-sm') \
                        .mark(f'memory-field-{field.key}')

    def _start(self, memory: Memory) -> None:
        """Your persona's state when the chat starts: yours to set (Memory.start). The memory goes on from it, and
        replies have it from the first one."""
        with ui.column().classes('panel gap-1').mark('memory-start'):
            ui.label('When the chat starts').classes('panel-title')
            ui.label(f'How {self.user_name} starts this chat: the memory goes on from it, and replies have it from '
                     f'the first one. Empty: not known.').classes('text-sm muted')

            def keep(key: str, value: str | None) -> None:
                saved = self.store.memories.get(self.conversation.id)  # (again: an update may have come meanwhile)
                if (value or '').strip():
                    saved.start[key] = value.strip()
                else:
                    saved.start.pop(key, None)
                self.store.memories.save(saved)
                if saved.steps:
                    self._state.refresh()

            for field in DEFAULT_FIELDS:
                ui.textarea(field.name, value=str(memory.start.get(field.key, '')),
                            on_change=lambda e, key=field.key: keep(key, e.value)) \
                    .props('autogrow dense stack-label placeholder="Not known"').classes('w-full') \
                    .mark(f'memory-start-{field.key}')

    def _met(self, state: MemoryState) -> None:
        with ui.column().classes('panel gap-1').mark('memory-met'):
            ui.label('Characters met').classes('panel-title')
            if not state.met:
                ui.label('No one yet.').classes('text-sm muted')
            for met in state.met:
                with ui.row().classes('gap-2 items-baseline').mark('memory-acquaintance'):
                    ui.label(met.name).classes('text-sm text-weight-medium')
                    ui.label(met.who).classes('text-sm')

    def _plotlines(self, state: MemoryState) -> None:
        with ui.column().classes('panel gap-2').mark('memory-plotlines'):
            ui.label('Open plotlines').classes('panel-title')
            if not state.plotlines:
                ui.label('None yet.').classes('text-sm muted')
            for plotline in state.plotlines:
                with ui.column().classes('gap-0').mark(f'memory-plotline-{plotline.id}'):
                    ui.label(plotline.title).classes('text-weight-medium')
                    ui.label(plotline.status).classes('text-sm')
                    if plotline.involves:
                        ui.label('With ' + ', '.join(plotline.involves)).classes('text-xs muted')

    def _people(self, state: MemoryState) -> None:
        with ui.column().classes('panel gap-2').mark('memory-people'):
            ui.label('People').classes('panel-title')
            if not state.people:
                ui.label('No one yet.').classes('text-sm muted')
            for person in state.people:
                with ui.column().classes('gap-0').mark(f'memory-person-{person.id}'):
                    ui.label(person.name).classes('text-weight-medium')
                    others = [k for k in person.keys if k.casefold() != person.name.casefold()]
                    if others:
                        ui.label('Also: ' + ', '.join(others)).classes('text-xs muted')
                    ui.label(person.text).classes('text-sm')

    def _events(self, state: MemoryState) -> None:
        with ui.column().classes('panel gap-2').mark('memory-events'):
            ui.label('Events').classes('panel-title')
            if not state.events:
                ui.label('None yet.').classes('text-sm muted')
            by_day = sorted(state.events, key=lambda e: (-e.day, e.id))  # (the latest day first, each in order)
            for day, events in groupby(by_day, key=lambda e: e.day):  # (before day 1: day 0, the last)
                ui.label(f'Day {day}' if day > 0 else 'Before day 1').classes('text-xs muted text-weight-medium mt-1')
                for event in events:
                    with ui.column().classes('gap-0').mark(f'memory-event-{event.id}'):
                        ui.label(event.title).classes('text-weight-medium')
                        if day <= 0 and event.when:
                            ui.label(event.when).classes('text-xs muted')
                        ui.label(event.text).classes('text-sm')

    def _updates(self, memory: Memory, ids: list[str], ahead: int, requests: dict[str, MemoryRequest]) -> None:
        ui.label('Updates').classes('section-title mt-4')
        ahead_text = '' if not ahead else \
            ' The last one is still in the prompt: in effect once its messages leave it.' if ahead == 1 else \
            f' The last {ahead} are still in the prompt: in effect once their messages leave it.'
        ui.label('The newest first. Deleting messages undoes the updates that read them.' + ahead_text) \
            .classes('text-sm muted -mt-2').mark('memory-ahead')
        before = [MemoryState()]  # (the memory before each: what its summary compares with)
        for step in memory.steps[:-1]:
            before.append(apply_changes(before[-1], step.changes))
        for number in reversed(range(len(memory.steps))):
            step = memory.steps[number]
            first = ids.index(step.first) + 1 if step.first in ids else '?'
            last = ids.index(step.last) + 1 if step.last in ids else '?'
            with ui.column().classes('panel gap-1').mark(f'memory-step-{number}'):
                with ui.row().classes('w-full items-center gap-2'):
                    ui.label(f'Messages {first}–{last}' if first != last else f'Message {first}') \
                        .classes('text-weight-medium')
                    if number >= len(memory.steps) - ahead:
                        ui.badge('Read ahead').props('color=primary rounded outline').mark('memory-read-ahead')
                    ui.space()
                    ui.label(step.created_at.astimezone().strftime('%d %b, %H:%M')).classes('text-xs muted')
                ui.label(step.changes.summary(before[number]) or 'Nothing new to keep.').classes('text-sm')
                for note in step.notes:
                    ui.label(note).classes('text-xs text-negative').mark('memory-note')
                if (request := requests.get(step.request)) is not None:
                    with ui.row().classes('w-full justify-end -mb-1'):
                        ui.button('Request', icon='receipt_long',
                                  on_click=lambda r=request: show_memory_request(r, positions=self.positions)) \
                            .props('flat dense no-caps').mark(f'memory-step-request-{number}')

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
