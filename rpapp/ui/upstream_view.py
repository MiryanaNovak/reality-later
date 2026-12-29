"""In a reply's Details, and a memory request's: what the app sent OpenRouter, and what OpenRouter sent the provider
(connections.Reply.sent, .upstream), with the connection's "Keep what OpenRouter sends the provider" on.

Side by side on a wide screen, one under the other on a narrow one: the app's request, then what each provider tried
got (after a fallback, more than one), each with a button to copy it whole. The settings come first, readable at a
glance; the long parts (the messages, mostly) are folded away, with their size, and shown when opened.
"""
from __future__ import annotations

import json
from typing import Any

from nicegui import ui

from ..connections import UpstreamBody
from .widgets import folding_panel

LONG = 1200  # characters: a part longer than this is folded away


def upstream_panel(sent: dict[str, Any] | None, upstream: list[UpstreamBody], *, marker: str) -> None:
    """The folding panel, if there's anything to show: what was sent, and what each provider got."""
    if sent is None and not upstream:
        return
    providers = [u.provider or 'a provider' for u in upstream]
    caption = ('Tried ' + ', then '.join(providers)) if len(providers) > 1 else \
        f'Passed on to {providers[0]}' if providers else 'OpenRouter said nothing about it'
    with folding_panel('What the provider got', caption) as fold:
        fold.mark(marker)
        ui.label('What the app sent OpenRouter, and what OpenRouter says it sent the provider: settings renamed or '
                 'dropped, messages combined... Not what the provider then did with it.').classes('text-sm muted')
        if not upstream:
            ui.label('OpenRouter didn\'t say what it passed on: the request may have failed before it got that far.') \
                .classes('text-sm').mark(f'{marker}-none')
        with ui.element('div').classes('upstream-bodies w-full'):
            if sent is not None:
                body_view('Sent to OpenRouter', sent, f'{marker}-sent')
            for index, up in enumerate(upstream):
                tried = f' (tried {_nth(index + 1)})' if len(upstream) > 1 else ''
                body_view(f'What {up.provider or "the provider"} got{tried}', up.body, f'{marker}-upstream')


def body_view(title: str, body: Any, marker: str) -> None:
    """One request's body: its title and a copy button, its short parts as JSON, its long ones folded away."""
    whole = _json(body)
    with ui.column().classes('w-full gap-1 min-w-0').mark(marker):
        with ui.row().classes('w-full items-center no-wrap gap-1'):
            ui.label(title).classes('prompt-role')
            ui.space()
            ui.button(icon='content_copy').props('flat round dense size=sm aria-label="Copy"').tooltip('Copy it whole') \
                .on('click', js_handler=f'() => window.rpCopy({json.dumps(whole)})').mark(f'{marker}-copy')
        if not isinstance(body, dict):
            _long_or_short(None, body, marker)
            return
        short = {k: v for k, v in body.items() if len(_json(v)) <= LONG}
        if short:
            ui.label(_json(short)).classes('prompt-text rp-code upstream-json').mark(f'{marker}-settings')
        for key, value in body.items():
            if key not in short:
                _long_or_short(key, value, marker)


def size(value: Any) -> str:
    """'14 items · 52,310 characters' (or keys; for a text, its characters alone)."""
    characters = f'{len(value) if isinstance(value, str) else len(_json(value)):,} characters'
    if isinstance(value, list):
        return f'{len(value)} item{"" if len(value) == 1 else "s"} · {characters}'
    if isinstance(value, dict):
        return f'{len(value)} key{"" if len(value) == 1 else "s"} · {characters}'
    return characters


def _long_or_short(key: str | None, value: Any, marker: str) -> None:
    """A long part folded away (shown when first opened), or a short one as it is."""
    text = value if isinstance(value, str) else _json(value)
    if len(text) <= LONG:
        ui.label(text).classes('prompt-text rp-code upstream-json')
        return
    shown = {'done': False}
    with ui.expansion(f'"{key}"' if key is not None else 'All of it', caption=size(value)) \
            .classes('upstream-part w-full').props('dense').mark(f'{marker}-part') as part:
        holder = ui.column().classes('w-full gap-0')

    def show(opened: bool) -> None:
        if opened and not shown['done']:
            shown['done'] = True
            with holder:
                ui.label(text).classes('prompt-text rp-code upstream-json').mark(f'{marker}-part-text')
    part.on_value_change(lambda e: show(bool(e.value)))


def _json(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False)


def _nth(n: int) -> str:
    return {1: 'first', 2: 'second', 3: 'third'}.get(n, f'{n}th')
