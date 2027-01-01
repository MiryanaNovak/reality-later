"""A field of tags (a card's, a character's, those to hide), written one way as they're typed, with the tags to
offer for what's typed in a menu under it (rpapp/tags.py): the app's own, with what each means, and those of the
catalogs on this computer, with how many cards have them.

What's typed becomes a tag on Enter, a comma, or when the field is left (as keep_typed() in form.py), and is
written as tags are (`Call of Duty` → `call-of-duty`). The menu is drawn over the page (Quasar's QMenu, outside
the dialog it's in), so a dialog doesn't grow and shrink as tags are offered; it doesn't take the focus, so
typing goes on. A tag offered is added by a tap; the field keeps its focus (the press is prevented: on a phone,
the keyboard stays), so nothing half-typed is added with it."""
from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from nicegui import background_tasks, ui

from .. import tags as known_tags
from ..publishing.catalog_format import MAX_CARD_TAGS, normalize_tags, tag_key
from .form import merged_values

Local = Callable[[], Awaitable[list[tuple[str, int]]] | list[tuple[str, int]]]

KEEP_FOCUS = '(e) => e.preventDefault()'  # (a press on a tag offered: the field keeps its focus)
# The menu of tags offered: opened and closed by the app only (not by a click on the field), as wide as the field
# at least, right under it, without taking the focus (or giving it back when it closes: it never had it).
MENU = 'no-parent-event no-focus no-refocus fit anchor="bottom left" self="top left" :offset="[0, 2]"'


class TagsField:
    """`local`: the tags on this computer, (tag, cards) (asked once, when something is first typed).
    `on_change`: called with the tags when they change. The field's element: `chips` (marked `marker`), the
    tags offered under it `marker`-suggestions, each `marker`-suggestion-<tag>."""

    def __init__(self, label: str, value: Iterable[str] = (), *, local: Local | None = None,
                 on_change: Callable[[list[str]], Any] | None = None, limit: int = MAX_CARD_TAGS,
                 marker: str = 'tags', placeholder: str = '', hint: str = '',
                 taken: Callable[[], Iterable[str]] | None = None) -> None:
        """`hint`: said under the field (and under the tags offered, so they're right under what's typed).
        `taken`: the tags not to offer (default: the field's own)."""
        self.limit, self.marker, self._local, self._on_change = limit, marker, local, on_change
        self._taken = taken
        self._known: list[tuple[str, int]] | None = None
        self._typed = ''
        self._last = list(normalize_tags(value, limit=limit))
        with ui.column().classes('w-full gap-0 tags-field'):
            with ui.element('div').classes('w-full'):  # (what the menu is placed under: the field alone)
                self.chips = ui.input_chips(label, value=list(self._last), new_value_mode='add-unique') \
                    .props('outlined dense clearable hide-bottom-space').classes('w-full').mark(marker)
                if placeholder:
                    self.chips.props['placeholder'] = placeholder
                self._offered = ui.menu().props(MENU).classes('tag-suggestions').mark(f'{marker}-suggestions')
            if hint:
                ui.label(hint).classes('tags-field-hint')
        self.chips.on('input-value', self._input)
        self.chips.on('focusout', self._leave, args=[])
        self.chips.on_value_change(self._changed)

    @property
    def value(self) -> list[str]:
        return list(self._last)

    def set_value(self, tags: Iterable[str]) -> None:
        self.chips.value = list(normalize_tags(tags, limit=self.limit))

    def add(self, tag: str) -> None:
        self.chips.value = merged_values(self.chips.value, [tag])

    def remove(self, tag: str) -> None:
        """Remove a tag, however it's spelled here ('callofduty' for 'call-of-duty')."""
        key = tag_key(tag)
        self.chips.value = [t for t in self.chips.value or [] if tag_key(t) != key]

    def has(self, tag: str) -> bool:
        key = tag_key(tag)
        return any(tag_key(t) == key for t in self._last)

    async def local_tags(self) -> list[tuple[str, int]]:
        return await self._local_tags()

    async def suggestions(self, typed: str) -> list[known_tags.Suggestion]:
        taken = list(self._taken()) if self._taken else self._last
        local = await self._local_tags()  # (thousands, perhaps: looked through off the event loop)
        return await asyncio.to_thread(known_tags.suggest, typed, local=local, taken=taken)

    async def _local_tags(self) -> list[tuple[str, int]]:
        if self._known is None:
            got = self._local() if self._local else []
            self._known = list(await got if inspect.isawaitable(got) else got)
        return self._known

    def _input(self, e: Any) -> None:
        # (not async: what's typed is known at once, before the field is left, Publish pressed...)
        self._typed = e.args if isinstance(e.args, str) else ''
        if ',' in self._typed:  # ("fantasy, elf": each a tag, as soon as the comma is typed)
            done, _, rest = self._typed.rpartition(',')
            self._typed = rest
            self.chips.value = merged_values(self.chips.value, [done], ',')
            self.chips.run_method('updateInputValue', rest.lstrip())
        background_tasks.create(self._offer(self._typed), name='tags offered')

    def _leave(self) -> None:
        text, self._typed = self._typed, ''
        if text.strip():
            self.chips.value = merged_values(self.chips.value, [text], ',')
        self._close()

    def _close(self) -> None:
        self._offered.close()
        self._offered.clear()

    def _changed(self, e: Any) -> None:
        tags = list(normalize_tags(merged_values([], e.value or [], ','), limit=self.limit))
        if list(e.value or []) != tags:
            self.chips.value = tags  # (written one way: this comes back here)
            return
        if tags != self._last:
            self._last = tags
            if self._on_change:
                result = self._on_change(list(tags))
                if inspect.isawaitable(result):
                    background_tasks.create(result, name='tags changed')

    def _pick(self, tag: str) -> None:
        self._typed = ''
        self.chips.run_method('updateInputValue', '')
        self.add(tag)
        self._close()

    async def _offer(self, typed: str) -> None:
        found = await self.suggestions(typed) if typed.strip() else []
        if typed != self._typed or self._offered.is_deleted:  # (typed on since, or gone)
            return
        if not found:
            self._close()
            return
        self._offered.clear()
        with self._offered:
            for s in found:
                about = s.hint or (f'{s.count} character{"s" if s.count != 1 else ""} here' if s.count else '')
                with ui.element('div').classes('tag-suggestion').mark(f'{self.marker}-suggestion-{s.tag}') \
                        .on('mousedown', js_handler=KEEP_FOCUS) \
                        .on('click', lambda tag=s.tag: self._pick(tag)):
                    ui.label(f'Did you mean {s.tag}?' if s.near else s.tag).classes('tag-suggestion-tag')
                    if about:
                        ui.label(about).classes('tag-suggestion-about')
        self._offered.open()
