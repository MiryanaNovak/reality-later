"""The dialog showing one of the memory's requests (memory.MemoryRequest), from the Memory page or from the chat when an
update fails: what came of it (or why nothing did), the model's answer and its thinking as they came, and what it was
sent; each part to copy, and the whole to download as a JSON file (to try it elsewhere, or to show someone). With the
connection's "Keep what OpenRouter sends the provider": what the app sent and the provider got (upstream_view.py).
"""
from __future__ import annotations

import json
from collections.abc import Mapping

from nicegui import ui

from ..memory import MemoryRequest
from .list_view import plural
from .reply_view import FINISH
from .upstream_view import upstream_panel
from .widgets import Dialog, copy_block, folding_panel

ROLES = {'system': 'Instructions', 'user': 'What it was given: the story so far, the memory, the messages to read'}
PREFILL_IN = {'answer': 'Prefill: the start of its answer', 'thinking': 'Prefill: the start of its thinking'}


def messages_read(reading: list[str], positions: Mapping[str, int]) -> str:
    """'Messages 14–33', 'Message 5', or how many there were, when they aren't all in the chat anymore."""
    found = [positions[i] for i in reading if i in positions]
    if not reading:
        return 'No messages'
    if len(found) < len(reading):
        return plural(len(reading), 'message')
    first, last = min(found), max(found)
    return f'Messages {first}–{last}' if first != last else f'Message {first}'


def facts(request: MemoryRequest, *, when: bool = True) -> str:
    """One line: when (unless not `when`), through what, how long, how many tokens."""
    made = request.made_at.astimezone()  # (this computer's time zone)
    said = [f'{made.day} {made:%b %Y, %H:%M}' if when else '', request.connection]
    model = request.answered_by or request.model
    if model:
        said.append(model + (f' ({request.provider})' if request.provider else ''))
    if request.answered:
        said.append(f'{request.seconds:.1f} s' if request.seconds < 60 else
                    f'{int(request.seconds // 60)} min {round(request.seconds % 60):02d} s')
    usage = request.usage
    if usage is not None and (usage.prompt_tokens is not None or usage.completion_tokens is not None):
        read = f'{usage.prompt_tokens:,}' if usage.prompt_tokens is not None else '?'
        written = f'{usage.completion_tokens:,}' if usage.completion_tokens is not None else '?'
        said.append(f'{read} tokens read, {written} written'
                    + (f' ({usage.reasoning_tokens:,} thinking)' if usage.reasoning_tokens else ''))
    if request.max_tokens:
        said.append(f'max length {request.max_tokens:,} tokens')
    if request.temperature is not None:
        said.append(f'temperature {request.temperature:g}')
    return ' · '.join(s for s in said if s)


def outcome(request: MemoryRequest) -> str:
    """What came of it, in a few words (see problem for what went wrong)."""
    if request.problem:
        return f'Not used: {request.problem}'
    return f'Memory updated: {request.outcome}.' if request.outcome else 'Memory checked: nothing new to keep.'


def show_memory_request(request: MemoryRequest | None, *, positions: Mapping[str, int]) -> None:
    """`positions`: where each message is in the chat (its id: from 1), to say which ones it read."""
    with ui.context.client.layout, Dialog() as dialog, \
            ui.card().classes('dialog-card prompt-card').mark('memory-request-dialog'):
        with ui.row().classes('w-full items-center no-wrap'):
            with ui.row().classes('items-baseline gap-x-2 gap-y-0 min-w-0').mark('memory-request-title'):
                ui.label('Memory request').classes('panel-title')
                if request is not None:  # (in pieces that don't break: 'Messages 9–' then '10' on a phone)
                    ui.label(f'· {messages_read(request.reading, positions)}').classes('panel-title whitespace-nowrap')
                    if request.batches > 1:
                        ui.label(f'(batch {request.batch} of {request.batches})').classes('muted whitespace-nowrap')
            ui.space()
            ui.button(icon='close', on_click=dialog.close).props('flat round dense aria-label="Close"') \
                .mark('memory-request-close')
        if request is None:
            ui.label('It isn\'t kept anymore: a chat keeps the memory\'s last requests only, and deleting messages '
                     'deletes those that read them.').classes('muted').mark('memory-request-none')
        else:
            with ui.column().classes('w-full gap-3 prompt-parts'):
                _request(request)
            with ui.row().classes('w-full justify-end'):
                ui.button('Download', icon='download', on_click=lambda: _download(request)).props('flat no-caps') \
                    .mark('memory-request-download')
    dialog.on_value_change(lambda e: _delete(dialog) if not e.value else None)
    dialog.open()


def _request(request: MemoryRequest) -> None:
    ui.label(facts(request)).classes('text-sm muted').mark('memory-request-facts')
    ui.label(outcome(request)).classes('text-sm ' + ('text-negative' if request.problem else 'text-weight-medium')) \
        .mark('memory-request-outcome')
    for note in request.notes:
        ui.label(note).classes('text-xs text-negative').mark('memory-request-note')
    if request.finish_reason == 'length':
        if 'cut off' not in request.problem:  # (else: said just above)
            ui.label('The answer was cut off: it reached the max length.').classes('text-sm text-negative') \
                .mark('memory-request-cut-off')
    elif request.finish_reason and request.finish_reason != 'stop':
        ui.label(FINISH.get(request.finish_reason, f'It ended with "{request.finish_reason}".')).classes('text-sm')
    if not request.shape_enforced and not request.shape_refused:
        ui.label('The answer wasn\'t held to its shape (Settings › Memory): it was checked instead.') \
            .classes('text-xs muted').mark('memory-request-not-enforced')
    if request.shape_refused:
        ui.label('The server wouldn\'t hold the answer to its shape, so it was asked again without, and the answer '
                 f'was checked instead. It said: {request.shape_refused}').classes('text-xs muted') \
            .mark('memory-request-shape-refused')

    answer, thinking = request.answer.strip(), request.reasoning.strip()
    with folding_panel('Its answer', f'{len(request.answer):,} characters' if answer else
                       'Empty' if request.answered else 'None came', opened=bool(answer)):
        if answer:
            copy_block('As it came', request.answer, 'memory-request-answer', code=answer[:1] in '{`')
        else:
            ui.label('Nothing: no answer came.' if not request.answered else 'Nothing: it wrote no answer.') \
                .classes('text-sm muted').mark('memory-request-no-answer')
    with folding_panel('Its thinking', f'{len(request.reasoning):,} characters' if thinking else '',
                       opened=bool(thinking) and not answer):
        if thinking:
            copy_block('As the model showed it', request.reasoning, 'memory-request-thinking')
        else:
            ui.label('None shown: it didn\'t think, or its provider doesn\'t show it.').classes('text-sm muted') \
                .mark('memory-request-no-thinking')
    with folding_panel('What it was sent', plural(len(request.messages), 'message')):
        for index, message in enumerate(request.messages):
            prefill = message.role == 'assistant' and index == len(request.messages) - 1
            copy_block(PREFILL_IN.get(request.prefill_in, 'Prefill') if prefill else
                       ROLES.get(message.role, message.role.capitalize()), message.content,
                       'memory-request-prefill' if prefill else f'memory-request-{message.role}')
        if request.shape:
            copy_block('The answer\'s shape (a JSON schema)', json.dumps(request.shape, indent=2, ensure_ascii=False),
                       'memory-request-shape', code=True)
    upstream_panel(request.sent, request.upstream, marker='memory-request-upstream')


def _download(request: MemoryRequest) -> None:
    text = json.dumps(request.model_dump(mode='json'), indent=2, ensure_ascii=False) + '\n'
    ui.download.content(text.encode('utf-8'), f'memory-request-{request.id}.json', 'application/json')


def _delete(dialog: ui.dialog) -> None:
    try:
        dialog.delete()
    except ValueError:  # (the page is already gone)
        pass
