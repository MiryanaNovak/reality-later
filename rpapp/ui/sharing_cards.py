"""The cards of the sharing pages (sharing_page.py): a creator's (Discover, Following), a character's (Following, a
creator's catalog, My publications), and their tags.

A tag: a click searches for it, as if typed in the page's search field; a right click, or a long press on a phone,
opens a small menu: what it means, when it's one of the app's own tags (phones have no hover: it's where their
users read it), and Block this tag. The long press has its own touch handler: an iPhone doesn't fire the right
click event for it, as Android does. The menu is made only when it's opened: a page of cards holds hundreds of
tags."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from nicegui import ui

from .. import tags as known_tags
from ..descriptions import card_line
from .list_view import NO_BUBBLE, initials, plural
from .widgets import time_ago

MAX_TAGS_SHOWN = 5
HOLD = 550  # milliseconds: a long press

# A long press: after HOLD, the menu (the press doesn't also search: its click is prevented when it ends); a move
# (a scroll) or an early end cancels it.
HOLD_START = ('(e) => { const el = e.currentTarget; el._rpHeld = false; clearTimeout(el._rpHold); '
              f'el._rpHold = setTimeout(() => {{ el._rpHeld = true; emit(); }}, {HOLD}); }}')
HOLD_END = ('(e) => { const el = e.currentTarget; clearTimeout(el._rpHold); '
            'if (el._rpHeld) { e.preventDefault(); e.stopPropagation(); el._rpHeld = false; } }')
HOLD_MOVE = '(e) => clearTimeout(e.currentTarget._rpHold)'
RIGHT_CLICK = '(e) => { e.preventDefault(); e.stopPropagation(); emit(); }'


@dataclass(frozen=True, slots=True)
class TagActions:
    """What a tag does: search for it (as if typed), block it (the filters' blocked tags)."""
    search: Callable[[str], Any]
    block: Callable[[str], Any]


def tag_chip(tag: str, actions: TagActions, *, marker: str) -> ui.chip:
    chip = ui.chip(f'#{tag}').props('outline dense clickable').classes('shared-tag').mark(marker)
    chip.on('click', lambda: actions.search(tag)).on('click.stop', js_handler=NO_BUBBLE)
    holder: dict[str, ui.menu | None] = {'menu': None}

    def open_menu() -> None:
        menu = holder['menu']
        if menu is None:
            with chip:
                menu = holder['menu'] = ui.menu().props('no-parent-event').mark(f'{marker}-menu')
            with menu:
                if meaning := known_tags.hint(tag):
                    ui.label(meaning).classes('tag-menu-hint').mark('tag-menu-hint')
                ui.menu_item(f'Search for #{tag}', lambda: actions.search(tag)).mark('menu-search-this-tag')
                ui.menu_item('Block this tag', lambda: actions.block(tag)).mark('menu-block-this-tag')
        menu.open()

    chip.on('contextmenu', open_menu, js_handler=RIGHT_CLICK)
    chip.on('touchstart', open_menu, js_handler=HOLD_START)
    chip.on('touchend', js_handler=HOLD_END)
    chip.on('touchmove', js_handler=HOLD_MOVE)
    return chip


def tag_chips(tags: Sequence[str], actions: TagActions, *, marker: str, limit: int = MAX_TAGS_SHOWN) -> None:
    """The first `limit` tags, then how many more ('+12')."""
    if not tags:
        return
    with ui.row().classes('gap-1 items-center shared-tags').mark(f'{marker}-tags'):
        for t in tags[:limit]:
            tag_chip(t, actions, marker=f'{marker}-tag-{t}')
        if len(tags) > limit:
            ui.label(f'+{len(tags) - limit}').classes('text-xs muted').mark(f'{marker}-more-tags')


def published_text(seconds: int) -> str:
    """'published 3 days ago' ('' when not known)."""
    from datetime import datetime, timezone
    return f'published {time_ago(datetime.fromtimestamp(seconds, timezone.utc))}' if seconds > 0 else ''


def creator_card(*, key: str, name: str, total: int, latest: int, tags: Sequence[str], actions: TagActions,
                 on_open: Callable[[], Any], note: str = '', dimmed: bool = False) -> ui.element:
    """A creator: their name, how many characters they've published (their total, whatever the search and the
    filters), when they last published, the tags they use most. `note`: a line under it ('hidden by your
    filters')."""
    with ui.element('div').classes('creator-card' + (' opacity-60' if dimmed else '')) \
            .props('tabindex=0 role=link').mark(f'creator-{key}') as card:
        card.on('click', on_open).on('keydown.enter', on_open)
        with ui.row().classes('w-full items-center no-wrap gap-3'):
            ui.label(initials(name or '?')).classes('creator-initials')
            with ui.column().classes('gap-0 min-w-0'):
                ui.label(name or 'Unknown name').classes('creator-card-name').mark('creator-name')
                said = ' · '.join(x for x in (plural(total, 'character'), published_text(latest)) if x)
                ui.label(said).classes('text-sm muted').mark('creator-counts')
        if note:
            ui.label(note).classes('text-xs muted').mark('creator-note')
        tag_chips(tags, actions, marker=f'creator-{key}')
    return card


@dataclass(frozen=True, slots=True)
class CharacterState:
    """Where a character stands for you: its words, its icon, and whether it's a nudge (a newer version)."""
    text: str
    icon: str
    strong: bool = False


NOT_ADDED = CharacterState('Not added', 'radio_button_unchecked')
DOWNLOADING = CharacterState('Downloading…', 'downloading')
ADDED = CharacterState('Added', 'check_circle')
NEWER = CharacterState('Newer version', 'update', strong=True)
YOURS = CharacterState('Yours', 'person')


def character_card(*, key: str, title: str, picture: str, summary: str, tags: Sequence[str],
                   state: CharacterState | None, actions: TagActions, on_open: Callable[[], Any],
                   creator: tuple[str, Callable[[], Any]] | None = None, badge: str = '',
                   warning: str = '', menu: Sequence[tuple[str, Callable[[], Any], bool]] = ()) -> ui.element:
    """A character: its picture (square), its name, its creator (a link to their catalog), where it stands for you,
    its summary's first line (the rest: on its page), its tags (the first five) at the bottom. As a character's
    card on the Characters page (theme.py): as wide, its height fixed by the golden ratio, the summary filling the
    room left, cut with "…" (rpFitCards). `badge`: New, Updated, Edited since published. `menu`: a ⋮ menu's items
    (label, handler, danger). (Not its rating: NSFW ones show only to those who chose to see them.)"""
    with ui.element('div').classes('character-card golden').props('tabindex=0 role=link') \
            .mark(f'character-{key}') as card:
        card.on('click', on_open).on('keydown.enter', on_open)
        with ui.element('div').classes('grid-card-image'):
            if picture:
                image = ui.element('img').classes('grid-card-picture').mark('character-picture')
                image._props.update(src=picture, alt=title, loading='lazy', decoding='async')
            else:
                ui.label(initials(title)).classes('grid-card-initials')
        with ui.column().classes('character-card-text gap-1 p-3 pt-2 min-w-0 w-full'):
            with ui.row().classes('w-full items-start no-wrap gap-1'):
                name_label = ui.label(title).classes('character-card-name grow')
                name_label.props['title'] = title  # (in full, when it's cut)
                if menu:
                    with ui.button(icon='more_vert').props('flat round dense size=sm aria-label="Actions"') \
                            .classes('-mt-1 -mr-2').on('click.stop', js_handler=NO_BUBBLE).mark('character-menu'), \
                            ui.menu():
                        for label, handler, danger in menu:
                            ui.menu_item(label, handler).classes('text-negative' if danger else '') \
                                .mark(f'menu-{label.lower().replace(" ", "-")}')
            if creator is not None:
                name, open_creator = creator
                with ui.row().classes('items-center no-wrap gap-1 card-link').props('tabindex=0 role=link') \
                        .on('click', open_creator).on('click.stop', js_handler=NO_BUBBLE) \
                        .on('keydown.enter', open_creator).on('keydown.enter.stop', js_handler=NO_BUBBLE) \
                        .mark('character-creator'):
                    ui.label(name or 'Unknown creator').classes('truncate')
            if state is not None or badge:  # (nothing to say: no room taken)
                with ui.row().classes('items-center gap-x-2 gap-y-0 text-xs').mark('character-state'):
                    if state is not None:
                        with ui.row().classes('items-center no-wrap gap-1' + (' text-primary text-weight-medium'
                                                                              if state.strong else ' muted')):
                            ui.icon(state.icon, size='1.1em')
                            ui.label(state.text).mark(f'state-{state.text.rstrip("…").lower().replace(" ", "-")}')
                    if badge:
                        ui.label(badge).classes('character-badge').mark(f'badge-{badge.lower().replace(" ", "-")}')
            if warning:
                with ui.row().classes('items-center no-wrap gap-1 text-negative text-xs'):
                    ui.icon('error_outline', size='1.1em')
                    ui.label(warning)
            with ui.element('div').classes('grid-card-body character-card-body'):  # (the room left: tags under it)
                if line := card_line(summary)[:600]:  # (its first line: the rest on its page)
                    ui.label(line).classes('character-card-summary grid-card-text')
            tag_chips(tags, actions, marker=f'character-{key}')
    return card
