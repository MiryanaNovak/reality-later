"""A character's tags, asked by kind (docs/card-catalogs.md, Card tags): its gender and the POV it's written for
(the app's own tags of those kinds, a tap each: tags.json), its franchise or `original` (one or the other), the
characters it is (their names, typed), then any other (typed); the app's own tags its name and summary mention,
offered. Asked so on the character editor's Identity (characters_page.py) and in the Publish popup
(sharing_page.py), both saving to the character (characters.py: Character.gender, .pov, .franchise, .original,
.character_names, .tags); cards and catalogs hold them as one list (TagValues.all()).

Each stays where it was put: a franchise in Franchise, a name in Character. An app's own gender or POV tag, or
`original`, typed in a field is taken to its toggle instead (as a character's tags are sorted when it's loaded).
At most MAX_CARD_TAGS in all."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from nicegui import background_tasks, ui

from .. import tags as known_tags
from ..characters import Character, ordered_tags
from ..publishing.catalog_format import MAX_CARD_TAGS, tag_key
from .tags_field import Local, TagsField

KINDS = ('gender', 'pov')  # (the rows of toggles: the app's own tags of those categories)


@dataclass
class TagValues:
    """A character's tags, by kind (as Character holds them)."""
    gender: list[str] = field(default_factory=list)
    pov: list[str] = field(default_factory=list)
    franchise: list[str] = field(default_factory=list)
    original: bool = False
    character_names: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)

    @classmethod
    def of(cls, character: Character) -> TagValues:
        return cls(list(character.gender), list(character.pov), list(character.franchise), character.original,
                   list(character.character_names), list(character.tags))

    def put(self, character: Character) -> None:
        character.gender, character.pov, character.franchise = list(self.gender), list(self.pov), list(self.franchise)
        character.original, character.character_names = self.original, list(self.character_names)
        character.tags = list(self.tags)

    def all(self) -> list[str]:
        """As one list, a card's (Character.all_tags())."""
        return ordered_tags(self.franchise, self.original, self.character_names, self.gender, self.pov, self.tags)


class TagRows:
    """The rows, marked `prefix`-tag-rows: `prefix`-tags-gender and -pov (each toggle `prefix`-tag-<tag>),
    `prefix`-franchise, `prefix`-tag-original, `prefix`-character-name, `prefix`-tags (the others), and the tags
    `texts()` mention (name, summary) offered, `prefix`-offered-<tag>. `on_change`: called with the values as they
    change. `local`: the tags of the catalogs on this computer, offered as they're typed."""

    def __init__(self, values: TagValues, *, prefix: str, local: Local | None = None,
                 on_change: Callable[[TagValues], Any] | None = None,
                 texts: Callable[[], tuple[str, str]] | None = None, watch: Iterable[ui.element] = ()) -> None:
        self.values = TagValues(**{k: (list(v) if isinstance(v, list) else v) for k, v in values.__dict__.items()})
        self._on_change, self._texts, self._prefix = on_change, texts, prefix
        self._toggles: dict[str, ui.chip] = {}
        self._said = texts() if texts else ('', '')
        self._local: list[tuple[str, int]] = []  # (the catalogs' tags: offered too, once known)
        with ui.column().classes('w-full gap-2 tag-rows').mark(f'{prefix}-tag-rows'):
            ui.label('Tags').classes('text-sm muted')
            ui.label('They let people find your character, and hide it when it isn\'t for them. None is required: '
                     'add those that fit.').classes('text-sm muted -mt-2')
            for kind in KINDS:
                category = known_tags.category(kind)
                chosen = {tag_key(t) for t in getattr(self.values, kind)}
                with ui.row().classes('w-full items-start no-wrap gap-2').mark(f'{prefix}-tags-{kind}'):
                    ui.label(category.name).classes('tag-row-name pt-1')
                    with ui.row().classes('gap-1 min-w-0'):
                        for k in category.tags:
                            self._toggle(k.tag, k.tag, k.hint, tag_key(k.tag) in chosen, prefix)
            self.franchise = TagsField('Franchise', self.values.franchise, local=local, marker=f'{prefix}-franchise',
                                       on_change=lambda tags: self._typed('franchise', self.franchise, tags),
                                       hint='Game, show or book it is from (e.g. call-of-duty)', taken=self.values.all)
            with ui.row().classes('w-full items-center gap-2 -mt-1'):
                original = known_tags.known('original')
                self._toggle('original', 'original', original.hint if original else '', self.values.original, prefix)
                ui.label('if it\'s not from any franchise').classes('text-sm muted')
            self.names = TagsField('Character name', self.values.character_names, local=local,
                                   marker=f'{prefix}-character-name',
                                   on_change=lambda tags: self._typed('character_names', self.names, tags),
                                   hint='Name of the character (e.g. simon-ghost-riley)', taken=self.values.all)
            self._offered_here = ui.element('div').classes('w-full')
            with self._offered_here:
                self.offered()
            self.others = TagsField('Tags', self.values.tags, local=local, marker=f'{prefix}-tags',
                                    on_change=lambda tags: self._typed('tags', self.others, tags),
                                    hint=f'Any other: its genre, setting, tropes... Enter after each, or commas '
                                         f'between them. {MAX_CARD_TAGS} at most in all.', taken=self.values.all)
        for element in watch:
            element.on('blur', self.offered.refresh)
        if texts is not None and not watch:  # (the editor: its name and summary looked at as they change)
            ui.timer(1.0, self._look_at_texts)
        if texts is not None and local is not None:
            background_tasks.create(self._know_local(), name='tags of the catalogs')

    async def _know_local(self) -> None:
        self._local = await self.others.local_tags()
        if self._local:
            self.offered.refresh()

    # -- the rows ---------------------------------------------------------------------------------------------

    def _toggle(self, tag: str, label: str, about: str, selected: bool, prefix: str) -> None:
        chip = ui.chip(label, selectable=True, selected=selected,
                       on_selection_change=lambda e, t=tag: self._toggled(t, e.sender)) \
            .props('dense').classes('tag-toggle').mark(f'{prefix}-tag-{tag}')
        _paint(chip)
        if about:
            chip.tooltip(about)
        self._toggles[tag_key(tag)] = chip

    def _toggled(self, tag: str, chip: ui.chip) -> None:
        _paint(chip)
        kind = known_tags.kind_of(tag)
        if kind == 'original':
            if chip.selected == self.values.original:
                return
            self.values.original = chip.selected
            if chip.selected and self.values.franchise:  # (from none: no franchise)
                self.franchise.set_value([])
        else:
            tags = getattr(self.values, kind)
            has = any(tag_key(t) == tag_key(tag) for t in tags)
            if chip.selected == has:
                return
            if chip.selected and len(self.values.all()) >= MAX_CARD_TAGS:
                ui.notify(f'{MAX_CARD_TAGS} tags at most.', type='warning')
                self._select(tag, False)
                return
            setattr(self.values, kind, [*tags, tag] if chip.selected else
                    [t for t in tags if tag_key(t) != tag_key(tag)])
        self._changed()

    def _select(self, tag: str, selected: bool) -> None:
        chip = self._toggles.get(tag_key(tag))
        if chip is not None and chip.selected != selected:
            chip.selected = selected  # (its handler follows: the values with it)
            _paint(chip)

    def _typed(self, attr: str, field: TagsField, tags: list[str]) -> None:
        """A field's tags changed: an app's own gender or POV tag, or `original`, to its toggle instead; past
        MAX_CARD_TAGS in all, as it was."""
        kept = []
        for tag in tags:
            if known_tags.kind_of(tag):
                self._select(tag, True)
            else:
                kept.append(tag)
        if kept != tags:
            field.set_value(kept)  # (this comes back here, with those kept)
            return
        before = getattr(self.values, attr)
        setattr(self.values, attr, list(kept))
        if len(self.values.all()) > MAX_CARD_TAGS:
            setattr(self.values, attr, before)
            ui.notify(f'{MAX_CARD_TAGS} tags at most.', type='warning')
            field.set_value(before)
            return
        if attr == 'franchise' and kept and self.values.original:  # (from a franchise: not `original`)
            self._select('original', False)
        self._changed()

    def _changed(self) -> None:
        self.offered.refresh()
        if self._on_change is not None:
            self._on_change(self.values)

    # -- the tags the name and summary mention ----------------------------------------------------------------

    @ui.refreshable_method
    def offered(self) -> None:
        if self._texts is None:
            return
        prefix = self._prefix
        found = known_tags.in_text(*self._texts(), local=self._local, taken=self.values.all())
        if not found:
            return
        with ui.row().classes('w-full items-center gap-1').mark(f'{prefix}-tags-offered'):
            ui.label('Its name and summary mention:').classes('text-sm muted mr-1')
            for s in found:
                chip = ui.chip(s.tag, icon='add', on_click=lambda t=s.tag: self._take(t)) \
                    .props('dense outline clickable').mark(f'{prefix}-offered-{s.tag}')
                if s.hint:
                    chip.tooltip(s.hint)

    def _take(self, tag: str) -> None:
        if known_tags.kind_of(tag):
            self._select(tag, True)
        else:
            self.others.add(tag)

    def _look_at_texts(self) -> None:
        said = self._texts() if self._texts else ('', '')
        if said != self._said:
            self._said = said
            self.offered.refresh()


def _paint(chip: ui.chip) -> None:
    """Filled when chosen (Quasar's own outline wins over any style: the props then)."""
    if chip.selected:
        chip.props(remove='outline').props('text-color=white')
    else:
        chip.props(remove='text-color').props('outline')
