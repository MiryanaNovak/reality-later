"""A reusable list or grid: one row (or card) per item, a ⋮ menu of actions each, optional search.

It knows nothing about where items come from. You give it:
  - items():  returns the items to show (called again on every refresh),
  - row(item): how an item looks (a Row),
  - actions:   what the ⋮ menu offers.

    view = ListView(
        items=store.list,
        key=lambda c: c.id,
        row=lambda c: Row(title=c.name, subtitle=c.model, icon='hub'),
        on_open=lambda c: ui.navigate.to(f'/connections/{c.id}'),
        actions=[Action('Delete', delete, danger=True)],
        search=lambda c: c.name,
    )
    ...
    view.refresh()   # after the items changed

With layout='grid', items show as square picture cards (Row.image, or the
title's initials when there's no picture) instead of rows. Built to stay quick
with a few hundred of them, on phones too: each picture a plain <img>, loaded
as it comes near the screen (Quasar's picture costs a phone about three times
as long to draw, for the same look); each ⋮ menu built only as it's opened; and
the cards off screen left undrawn by the browser (content-visibility, theme.py).

CollectionPage (collection_page.py) builds on this for whole "list of saved
objects" pages; the lorebook page uses it directly for its entries.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any, Generic, Literal, TypeVar

from nicegui import ui

T = TypeVar('T')

# For buttons and links inside a clickable row or card: stop the click there, in the browser,
# so it doesn't also open the item. (Their own handler is a separate, normal 'click' listener.)
NO_BUBBLE = '() => {}'


@dataclass
class Link:
    """A clickable text or button inside a row or card (it doesn't open the item)."""
    label: str
    handler: Callable[[], Any]  # may be async
    icon: str = ''
    marker: str = ''            # for tests
    hint: str = ''              # what it is, in words: a tooltip, and for screen readers (a count: "3 conversations")
    icon_only: bool = False     # a button: its icon alone (its label: its tooltip, and for screen readers)


@dataclass
class Row:
    """How one item appears in a ListView (as a row, or as a card in a grid)."""
    title: str
    subtitle: str = ''
    icon: str = ''
    icon_color: str = 'primary'
    icon_tooltip: str = ''
    side: str = ''          # short text on the right, hidden on phones (lists only)
    dimmed: bool = False    # e.g. a disabled entry
    image: str = ''         # picture URL (grid cards; in lists only with `thumb`)
    thumb: bool = False     # lists: show the picture, or initials, as a small thumbnail
    thumb_label: str = ''   # whose initials the thumbnail shows without a picture; default: the title
    thumb_link: Callable[[], Any] | None = None  # the thumbnail opens something else than the item (its owner's page)
    thumb_link_label: str = ''  # what it opens, said to screen readers
    note: str = ''          # an extra small line, e.g. where the item is used
    warning: str = ''       # a problem to point out, shown in red
    link: Link | None = None    # a clickable line under the title
    body: str = ''          # grid cards: a text under the title (in full; with `golden`, as much as fits, then …)
    button: Link | None = None  # grid cards: a button at the bottom (on the right)
    count: Link | None = None   # grid cards: beside it, on the left, small: an icon and a number (its `hint` says what)
    golden: bool = False    # grid cards: all as high, whatever they hold (the golden ratio's: see theme.py)


@dataclass
class Action(Generic[T]):
    """One entry of a row's ⋮ menu. `label` can depend on the item (e.g. Enable / Disable)."""
    label: str | Callable[[T], str]
    handler: Callable[[T], Any]  # may be async
    danger: bool = False
    marker: str = ''             # for tests; defaults to the label

    def text(self, item: T) -> str:
        return self.label(item) if callable(self.label) else self.label


class ListView(Generic[T]):
    def __init__(self, *,
                 items: Callable[[], Sequence[T]],
                 key: Callable[[T], str],
                 row: Callable[[T], Row],
                 on_open: Callable[[T], Any] | None = None,
                 actions: Sequence[Action[T]] = (),
                 search: Callable[[T], str] | None = None,
                 empty_title: str = 'Nothing here yet',
                 empty_text: str = '',
                 search_from: int = 8,
                 page_size: int = 100,
                 layout: Literal['list', 'grid'] = 'list') -> None:
        """
        :param search: text to search in for each item; the search box shows once there are `search_from` items
        :param page_size: rows shown at first; a "Show more" button reveals the next ones
        :param layout: 'list' for rows, 'grid' for picture cards
        """
        self._items, self._key, self._row, self._on_open = items, key, row, on_open
        self._actions, self._search = list(actions), search
        self._empty_title, self._empty_text = empty_title, empty_text
        self._search_from, self._page_size = search_from, page_size
        self._limit = page_size
        self._layout = layout

        with ui.column().classes('w-full gap-3'):
            self.search_box = ui.input(placeholder='Search').props('clearable outlined dense debounce=250') \
                .classes('w-full')
            with self.search_box.add_slot('prepend'):
                ui.icon('search')
            self.search_box.on_value_change(self._search_changed)
            self._render()

    def refresh(self) -> None:
        self._render.refresh()

    def _search_changed(self) -> None:
        self._limit = self._page_size
        self.refresh()

    def _show_more(self) -> None:
        self._limit += self._page_size
        self.refresh()

    @ui.refreshable_method
    def _render(self) -> None:
        items = list(self._items())
        query = (self.search_box.value or '').strip().lower()
        self.search_box.set_visibility(self._search is not None and (len(items) >= self._search_from or bool(query)))
        if query and self._search:
            items = [item for item in items if query in self._search(item).lower()]

        if not items:
            with ui.column().classes('panel gap-1'):
                if query:
                    ui.label(f'Nothing matches “{query}”').classes('panel-title')
                else:
                    ui.label(self._empty_title).classes('panel-title')
                    if self._empty_text:
                        ui.label(self._empty_text).classes('muted')
            return

        if self._layout == 'grid':
            with ui.element('div').classes('item-grid'):
                for item in items[:self._limit]:
                    self._render_card(item)
        else:
            with ui.list().props('separator').classes('panel item-list'):
                for item in items[:self._limit]:
                    self._render_row(item)
        if len(items) > self._limit:
            with ui.row().classes('w-full items-center justify-between'):
                ui.label(f'Showing {self._limit} of {len(items)}').classes('text-sm muted')
                ui.button('Show more', on_click=self._show_more).props('flat')

    def _render_row(self, item: T) -> None:
        render_row(item, self._row(item), key=self._key(item), on_open=self._on_open, actions=self._actions)

    def _render_card(self, item: T) -> None:
        render_card(item, self._row(item), key=self._key(item), on_open=self._on_open, actions=self._actions)


# -- drawing one item; also used by TreeView ------------------------------------------------

def render_row(item: T, row: Row, *, key: str, on_open: Callable[[T], Any] | None = None,
               actions: Sequence[Action[T]] = (), lazy_menu: bool = False) -> ui.item:
    """A row. `lazy_menu`: its ⋮ menu built as it's opened (actions_menu), for long lists."""
    open_item = (lambda: on_open(item)) if on_open else None
    with ui.item(on_click=open_item).mark(f'row-{key}').classes('opacity-60' if row.dimmed else '') as element:
        element.props['data-key'] = key  # (its place on the screen as it's opened, noted: theme.py, tree_view.py)
        if row.thumb:
            with ui.item_section().props('avatar'):
                picture = thumbnail(row.thumb_label or row.title, row.image)
                if row.thumb_link:
                    thumb_link(picture, row.thumb_link, row.thumb_link_label)
        elif row.icon:
            with ui.item_section().props('avatar'):
                icon = ui.icon(row.icon, color=row.icon_color)
                if row.icon_tooltip:
                    icon.tooltip(row.icon_tooltip)
        with ui.item_section().classes('min-w-0'):
            ui.item_label(row.title).classes('break-words')
            if row.subtitle:
                ui.item_label(row.subtitle).props('caption lines=2').classes('break-words')
            if row.link:
                _link(row.link)
            if row.note:
                ui.item_label(row.note).props('caption').classes('row-note')
            if row.warning:
                ui.item_label(row.warning).props('caption').classes('text-negative')
        if row.side:
            with ui.item_section().props('side').classes('gt-xs'):
                ui.label(row.side).classes('text-sm muted')
        if actions:
            with ui.item_section().props('side'):
                actions_menu(item, actions, lazy=lazy_menu)
    return element


def render_card(item: T, row: Row, *, key: str, on_open: Callable[[T], Any] | None = None,
                actions: Sequence[Action[T]] = ()) -> ui.element:
    """A picture card. `row.golden`: of a fixed height, whatever it holds: under the picture, the golden ratio
    times its height; its title on two lines at most, its body cut with … where the card ends (theme.py's
    rpFitCards), its button at the bottom."""
    classes = 'grid-card' + (' golden' if row.golden else '') + (' opacity-60' if row.dimmed else '')
    with ui.element('div').classes(classes).mark(f'row-{key}').props('tabindex=0') as card:
        if on_open:
            card.on('click', lambda: on_open(item))
            card.on('keydown.enter', lambda: on_open(item))
        with ui.element('div').classes('grid-card-image'):
            if row.image:
                picture = ui.element('img').classes('grid-card-picture')
                picture._props.update(src=row.image, alt=row.title, loading='lazy', decoding='async')
            else:
                ui.label(initials(row.title)).classes('grid-card-initials')
        with ui.element('div').classes('grid-card-under') if row.golden else nullcontext():
            _card_text(item, row, actions)
    return card


def _card_text(item: T, row: Row, actions: Sequence[Action[T]]) -> None:
    """What's under a card's picture."""
    with ui.row().classes('w-full items-start no-wrap gap-0 pl-3 pr-1 pt-2 grid-card-head'):
        with ui.column().classes('min-w-0 grow gap-0'):
            title = ui.label(row.title).classes('grid-card-title')
            if row.golden:
                title.props['title'] = row.title  # (in full, when it's cut)
            if row.subtitle:
                ui.label(row.subtitle).classes('text-sm muted truncate w-full')
            if row.link:
                _link(row.link)
            if row.note:
                ui.label(row.note).classes('text-xs muted truncate w-full row-note')
            if row.warning:
                with ui.row().classes('items-center no-wrap gap-1 text-negative text-xs mt-1'):
                    ui.icon('error_outline', size='1.1em')
                    ui.label(row.warning)
        if actions:
            actions_menu(item, actions, lazy=True)
    if row.golden:  # (the room left, even empty: the button stays at the bottom)
        with ui.element('div').classes('grid-card-body'):
            if row.body:
                ui.label(row.body).classes('grid-card-text')
    elif row.body:
        ui.label(row.body).classes('grid-card-body')
    if row.button or row.count:
        with ui.row().classes('grid-card-foot items-center no-wrap gap-2'):
            if row.count:
                _link(row.count, classes='card-count')
            if row.button:
                _button(row.button)
    else:
        ui.element('div').classes('pb-2')


def _button(link: Link) -> None:
    """A card's button: its label and icon, as wide as the card; or its icon alone, on the right."""
    marker = link.marker or f'button-{slug(link.label)}'
    if link.icon_only:
        ui.button(icon=link.icon, on_click=link.handler) \
            .props(f'outline dense aria-label="{link.label}"').classes('grid-card-icon-button ml-auto') \
            .on('click.stop', js_handler=NO_BUBBLE).tooltip(link.label).mark(marker)
    else:
        ui.button(link.label, icon=link.icon or None, on_click=link.handler).props('outline dense') \
            .classes('grow').on('click.stop', js_handler=NO_BUBBLE).mark(marker)


def actions_menu(item: T, actions: Sequence[Action[T]], *, lazy: bool = False) -> None:
    """The item's ⋮ button and menu. `lazy`: the menu is built as it's opened, each time (with what its actions
    say then), not with the page: a grid of a hundred cards would carry hundreds of menu items otherwise."""
    if not lazy:
        with ui.button(icon='more_vert').props('flat round dense aria-label="Actions"') \
                .on('click.stop', js_handler=NO_BUBBLE):
            with ui.menu():
                _menu_items(item, actions)
        return

    menu: ui.menu | None = None

    def toggle() -> None:
        nonlocal menu
        if menu is not None and menu.value:
            menu.close()
            return
        if menu is None:
            with button:
                menu = ui.menu().props('no-parent-event')  # (opened from here, once it has its items)
        menu.clear()
        with menu:
            _menu_items(item, actions)
        menu.open()

    button = ui.button(icon='more_vert', on_click=toggle) \
        .props('flat round dense aria-label="Actions" aria-haspopup=menu') \
        .on('click.stop', js_handler=NO_BUBBLE).mark('actions')


def _menu_items(item: T, actions: Sequence[Action[T]]) -> None:
    for action in actions:
        text = action.text(item)
        ui.menu_item(text, lambda a=action: a.handler(item)) \
            .mark(f'menu-{action.marker or slug(text)}') \
            .classes('text-negative' if action.danger else '')


def thumbnail(title: str, image: str = '') -> ui.element:
    """A small square picture, or the title's initials when there's none. A plain <img>, loaded as it comes near
    the screen: light to draw by the hundred (a long list, a long chat's avatars), as the cards' pictures."""
    with ui.element('div').classes('profile-thumb') as box:
        if image:
            picture = ui.element('img').classes('thumb-picture')
            picture._props.update(src=image, alt='', loading='lazy', decoding='async')  # (the title says whose)
        else:
            ui.label(initials(title))
    return box


def thumb_link(picture: ui.element, handler: Callable[[], Any], label: str) -> ui.element:
    """A thumbnail that opens something of its own (`label`: what, for screen readers), inside a row or a header that
    opens something else: a click on it stays its own."""
    return picture.classes('thumb-link').props(f'role=link tabindex=0 aria-label="{label}"') \
        .on('click', handler).on('click.stop', js_handler=NO_BUBBLE) \
        .on('keydown.enter', handler).on('keydown.enter.stop', js_handler=NO_BUBBLE).mark('thumb-link')


def _link(link: Link, *, classes: str = '') -> None:
    with ui.row().classes(f'items-center no-wrap gap-1 card-link {classes}') \
            .on('click', link.handler).on('click.stop', js_handler=NO_BUBBLE) \
            .on('keydown.enter', link.handler).on('keydown.enter.stop', js_handler=NO_BUBBLE) \
            .props('tabindex=0 role=link').mark(link.marker or f'link-{slug(link.label)}') as row:
        if link.hint:
            row.props(f'aria-label="{link.hint}" title="{link.hint}"')
        if link.icon:
            ui.icon(link.icon, size='1.05em')
        ui.label(link.label)


def initials(title: str) -> str:
    """'Captain Hale' -> 'CH', 'Mira' -> 'MI', 'Wren (sci-fi)' -> 'WR', 'Mira, wandering healer' -> 'MI'."""
    main = re.split(r'[(,\[]', title)[0]
    words = [w for w in re.split(r'[^\w]+', main) if w] or [w for w in re.split(r'[^\w]+', title) if w]
    if not words:
        return '?'
    return (words[0][0] + words[-1][0] if len(words) > 1 else words[0][:2]).upper()


def plural(n: int, word: str) -> str:
    """plural(1, 'entry') -> '1 entry', plural(4, 'entry') -> '4 entries', plural(2, 'book') -> '2 books'."""
    if n == 1:
        return f'{n} {word}'
    return f'{n} {word[:-1]}ies' if word.endswith('y') and word[-2:-1] not in 'aeiou' else f'{n} {word}s'


def slug(text: str) -> str:
    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')
