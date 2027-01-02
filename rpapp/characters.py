"""Characters: who you chat with.

    {
      "id": "seraphina-3f9a2c",
      "title": "Seraphina (forest guardian)",  <- only shown in this app
      "name": "Seraphina",                     <- used in the chat
      "tags": ["fantasy", "forest"],           <- only for you (and in its card): normalized as shared cards' are
      "summary": "...",                        <- what they're about, in a sentence or two, plain text
      "description": "...",                    <- as long as one likes: Markdown, basic HTML, its own pictures
      "scenario": "...",                       <- all the AI is told about them and the story
      "first_messages": ["...", "..."],        <- how a chat can open; at least one
      "example_dialogues": ["...", "..."],     <- short exchanges showing how they speak and act
      "image": "3f9a2c81d0b4e5a7.webp",        <- a file in data/characters/images/
      "lorebooks": [{"id": "Eldoria", "name": "Eldoria"}],
      "connection": {"id": "claude-1a2b3c", "name": "Claude"},   <- its chats' own, instead of Settings' (null:
      "prompt": {"preset": {"id": "noir-4d5e6f", "name": "Noir"}},   Settings'); "prompt": {"preset": null}: none
      "tracked": [{"name": "HP", "type": "number", ...}]   <- what its chats' memory keeps about you (fields.py;
    }                                                         none: the defaults)

Title, name, picture, description and lorebooks come from profiles.py,
shared with personas. The summary and the description are only for people,
never sent to the AI: descriptions.py. Which connection and prompt a chat uses:
chat_setup.py.

Version 1 had one text for people, the short one: it's the summary now (the
description starts empty).
"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .descriptions import pictures_in
from .fields import StateField
from .profiles import Profile, ProfileStore
from .publishing.catalog_format import normalize_tags, tag_key
from .settings import ConnectionRef, PromptChoice


class Reformatted(BaseModel):
    """A text as it was before it was reformatted (reformat.py), to undo it."""
    field: Literal['first_messages', 'example_dialogues']
    index: int
    before: str
    after: str  # (undone only while it's still this)


class Character(Profile):
    format_version: int = 2
    title: str = 'New character'
    # For people only: on its card in the list, and in its catalog entry when it's published (descriptions.py).
    # The description (Profile's) is the long one.
    summary: str = ''
    # Its tags, as asked (docs/card-catalogs.md, Card tags; ui/tag_rows.py): its gender and the POV it's written
    # for (the app's own tags of those kinds: tags.json), its franchise, or `original` (from none), the
    # characters it is (their names), then any other. Written as shared cards write tags (lowercase, dashes).
    # A card, a catalog: them all as one list (all_tags()); this app's own cards say which went where.
    gender: list[str] = Field(default_factory=list)
    pov: list[str] = Field(default_factory=list)
    franchise: list[str] = Field(default_factory=list)
    original: bool = False
    character_names: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    scenario: str = ''
    first_messages: list[str] = Field(default_factory=lambda: [''], min_length=1)
    # Each one a few lines like "{{user}}: ..." / "{{char}}: ...". Sent as examples of style, not as
    # events of the story; while the whole chat fits, by default (see prompts.py).
    example_dialogues: list[str] = Field(default_factory=list)
    # Its UUID as a shared card (rpapp/publishing/): given when it's first published, kept in the cards
    # exported, and read back on import, so that publishing it again, here or elsewhere, makes a new version
    # of the same card ('' until then).
    shared_uuid: str = ''
    # The connection and the prompt its chats use, instead of Settings › Chat's (None: those); a chat can have
    # its own still (chat_setup.py). Not in the cards exported: they're this app's, and this computer's.
    connection: ConnectionRef | None = None
    prompt: PromptChoice | None = None
    # Reformatting its first messages and example dialogues to your message format (reformat.py): the texts as
    # they were before the last time, to undo it; and, imported from a card, whether to offer it on its editor
    # (until it's done or declined). Not in the cards exported either.
    reformatted: list[Reformatted] = Field(default_factory=list)
    reformat_offer: bool = False
    # What the memory of its chats keeps about you ("Tracked about {{user}}": fields.py), in its cards exported
    # too. None: the default fields (Clothing, Condition, Carrying).
    tracked: list[StateField] = Field(default_factory=list)

    @model_validator(mode='before')
    @classmethod
    def _upgrade(cls, data: Any) -> Any:
        """Version 1's description was the short one: it's the summary now."""
        if isinstance(data, dict) and isinstance(data.get('format_version'), int) and data['format_version'] < 2 \
                and 'summary' not in data:
            data = {**data, 'summary': data.get('description') or '', 'description': '', 'format_version': 2}
        return data

    @field_validator('tags', 'gender', 'pov', 'franchise', 'character_names')
    @classmethod
    def _normalized(cls, tags: list[str]) -> list[str]:
        return list(normalize_tags(tags))

    @model_validator(mode='after')
    def _sorted(self) -> Character:
        """Saved before they were asked by kind (or imported from a card that says nothing of it): the app's own
        gender and POV tags, and `original`, where they belong (sort_tags())."""
        self.sort_tags()
        return self

    def sort_tags(self) -> None:
        """The app's own gender and POV tags, and `original`, moved from the other tags (and from franchise and
        names, where they don't belong either) to their fields (tags.kind_of()). (Written straight into the
        model: assigning would validate it again, and so call this again.)"""
        from .tags import kind_of
        fields = {attr: list(getattr(self, attr)) for attr in ('gender', 'pov', 'franchise', 'character_names',
                                                                'tags')}
        original = self.original
        for attr in ('tags', 'franchise', 'character_names'):
            kept = []
            for tag in fields[attr]:
                kind = kind_of(tag)
                if kind == 'original':
                    original = True
                elif kind:
                    if tag_key(tag) not in {tag_key(t) for t in fields[kind]}:
                        fields[kind].append(tag)
                else:
                    kept.append(tag)
            fields[attr] = kept
        if fields['franchise']:  # (from a franchise, or from none: not both)
            original = False
        self.__dict__.update(fields, original=original)

    def all_tags(self) -> list[str]:
        """Its tags as one list (a card's, a catalog's): ordered_tags()."""
        return ordered_tags(self.franchise, self.original, self.character_names, self.gender, self.pov, self.tags)

    def pictures(self) -> set[str]:
        """Its picture's files, and those its description and its greetings show."""
        return super().pictures() | pictures_in(self.description) | \
            {name for g in self.first_messages for name in pictures_in(g)}


def ordered_tags(franchise: Iterable[str], original: bool, names: Iterable[str], gender: Iterable[str],
                 pov: Iterable[str], others: Iterable[str]) -> list[str]:
    """A character's tags as one list (a card's, a catalog's), the telling ones first (a card shows the first
    five): its franchise (or `original`), the characters it is, its gender, its POV, then the others."""
    seen: set[str] = set()
    out = []
    for tag in (*franchise, *(['original'] if original else []), *names, *gender, *pov, *others):
        if tag_key(tag) not in seen:
            seen.add(tag_key(tag))
            out.append(tag)
    return out


def new_character(title: str) -> Character:
    return Character(title=title, name=title, created_at=datetime.now(timezone.utc))


class CharacterStore(ProfileStore[Character]):
    """Characters in <data_dir>/characters/, their pictures in <data_dir>/characters/images/."""

    def __init__(self, data_dir: str | Path) -> None:
        super().__init__(Path(data_dir) / 'characters', Character)

    def duplicate(self, item: Character, label: str | None = None) -> Character:
        """A copy is a character of its own: published, it's another card, not a new version of the
        original's (no shared UUID)."""
        if not item.shared_uuid:
            return super().duplicate(item, label)
        return super().duplicate(item.model_copy(update={'shared_uuid': ''}), label or f'{item.label} (copy)')
