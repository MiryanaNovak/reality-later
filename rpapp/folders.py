"""Folders of personas, and of characters, to keep them in order: nothing else (the AI never knows of them).
In data/persona-folders.json and data/character-folders.json:

    {"id": "persona-folders", "format_version": 1,
     "folders": [{"id": "fantasy-3f9a2c", "name": "Fantasy", "members": ["mira-abc51b", "wren-77e0d2"]},
                 {"id": "space-77e0d2", "name": "Space", "members": [], "emoji": "🚀"},
                 {"id": "court-1b2c3d", "name": "Court", "members": [], "picture": "3f9a2c81d0b4e5a7.webp"}]}

    folders = FolderStore(data_dir, 'personas', exists=PersonaStore(data_dir).exists)

One is in one folder at most, or in none; folders hold no folders. Deleting a folder keeps what it holds:
just in no folder any more. The folders say what they hold (the personas' and characters' own files don't
change), so one deleted meanwhile is simply left out (and forgotten at the next change).

A folder's icon is a folder (in the accent color), or an emoji, or a picture of yours: a square of it, framed
as a persona's is (PICTURE_SIZE pixels at most), in data/persona-folder-pictures/ or data/character-folder-pictures/
(made with the first one). A picture no folder shows any more is deleted.

Kept apart from the personas' and characters' folders, where every file is one of them.
"""
from __future__ import annotations

import unicodedata
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import AliasChoices, BaseModel, Field

from .images import ImageStore
from .storage import JsonStore, StoredModel, new_id

if TYPE_CHECKING:
    from .profiles import Frame

Kind = Literal['personas', 'characters']
FILES: dict[str, str] = {'personas': 'persona-folders', 'characters': 'character-folders'}  # (their ids, and names)
PICTURES: dict[str, str] = {'personas': 'persona-folder-pictures', 'characters': 'character-folder-pictures'}
NAME_MAX = 80  # characters
EMOJI_MAX = 32  # code points: one emoji, however it's made (👩🏽‍❤️‍💋‍👨🏻 is 10)
PICTURE_SIZE = 256  # pixels: the square of a folder's picture (shown at 40 at most: sharp on any screen)


class Folder(BaseModel):
    id: str
    name: str
    # Their ids, in no particular order ("personas" in the first version's files: read the same)
    members: list[str] = Field(default_factory=list, validation_alias=AliasChoices('members', 'personas'))
    # Its icon: an emoji, or a picture (its file name), or neither: a folder. Never both.
    emoji: str = ''
    picture: str = ''


class Folders(StoredModel):
    id: str = FILES['personas']
    name: str = Field('', exclude=True)  # from StoredModel; unused
    folders: list[Folder] = Field(default_factory=list)


class FolderError(ValueError):
    """A folder name that can't be used, or a folder that's gone: the message says which."""


def folder_name(name: str) -> str:
    """The name as kept: spaces at the ends removed, runs of spaces made one. FolderError if it's empty."""
    name = ' '.join(name.split())
    if not name:
        raise FolderError('Give the folder a name.')
    if len(name) > NAME_MAX:
        raise FolderError(f'The name is too long: {NAME_MAX} characters at most.')
    return name


_ZWJ = '\u200d'


def _extends(char: str) -> bool:
    """Whether the character belongs to the one before it: a combining mark (as the emoji style ️ and the keycap
    ⃣), a skin tone, a tag (a region's flag)."""
    point = ord(char)
    return (unicodedata.category(char) in ('Mn', 'Me', 'Mc') or 0x1F3FB <= point <= 0x1F3FF
            or 0xE0020 <= point <= 0xE007F)


def _regional(char: str) -> bool:
    return 0x1F1E6 <= ord(char) <= 0x1F1FF  # (two make a country's flag)


def first_symbol(text: str) -> str:
    """The first symbol as it's seen: one emoji with all it's made of (🇫🇷, 1️⃣, 👨‍👩‍👧, 🧙🏽‍♀️), or one letter
    with its accents."""
    if not text:
        return ''
    end = 2 if len(text) > 1 and _regional(text[0]) and _regional(text[1]) else 1
    while end < len(text):
        if _extends(text[end]):
            end += 1
        elif text[end] == _ZWJ and end + 1 < len(text):
            end += 2
        else:
            break
    return text[:end]


def folder_emoji(text: str) -> str:
    """One emoji for a folder's icon (or any one symbol: a letter will do), spaces around it removed. FolderError
    if there's none, or more than one."""
    text = text.strip()
    if not text:
        raise FolderError('Choose an emoji, or type one.')
    if first_symbol(text) != text or len(text) > EMOJI_MAX:
        raise FolderError('Just one emoji.')
    if unicodedata.category(text[0])[0] in 'CZ':  # (control characters, invisible ones)
        raise FolderError('That isn\'t an emoji.')
    return text


class FolderStore:
    def __init__(self, data_dir: str | Path, kind: Kind, *, exists: Callable[[str], bool] | None = None) -> None:
        """`kind`: what the folders hold. `exists`: whether one of them still exists (its store's exists), to
        forget those deleted."""
        self._id = FILES[kind]
        self._store = JsonStore(Path(data_dir), Folders.model_validate)
        self.path = self._store.path_for(self._id)
        self._exists = exists
        self.media = PICTURES[kind]  # (the pictures' folder: their address too, /media/<this>/<file name>)
        self.images = ImageStore(Path(data_dir) / self.media, create=False)

    def _load(self) -> Folders:
        try:
            return self._store.get(self._id) or Folders(id=self._id)
        except ValueError:  # (a damaged file: no folders, until it's written again)
            return Folders(id=self._id)

    def _save(self, data: Folders) -> None:
        if self._exists is not None:  # (those deleted since: forgotten)
            for folder in data.folders:
                folder.members = [m for m in folder.members if self._exists(m)]
        self._store.save(data)

    # --- reading ------------------------------------------------------------------------------------

    def list(self) -> list[Folder]:
        """The folders, by name."""
        return sorted(self._load().folders, key=lambda f: (f.name.casefold(), f.id))

    def get(self, folder_id: str) -> Folder | None:
        return next((f for f in self._load().folders if f.id == folder_id), None)

    def folder_of(self, member_id: str) -> Folder | None:
        return next((f for f in self.list() if member_id in f.members), None)

    def by_member(self) -> dict[str, Folder]:
        """Each one in a folder, with its folder."""
        return {member_id: folder for folder in self.list() for member_id in folder.members}

    # --- changing -----------------------------------------------------------------------------------

    def create(self, name: str) -> Folder:
        """A new, empty folder. FolderError if the name is empty, too long, or another folder's."""
        name = folder_name(name)
        data = self._load()
        self._check_free(data, name)
        folder = Folder(id=new_id(name), name=name)
        data.folders.append(folder)
        self._save(data)
        return folder

    def rename(self, folder_id: str, name: str) -> Folder:
        name = folder_name(name)
        data = self._load()
        folder = self._find(data, folder_id)
        self._check_free(data, name, but=folder_id)
        folder.name = name
        self._save(data)
        return folder

    def delete(self, folder_id: str) -> int:
        """The folder goes; what it holds stays, in no folder. How many it held (that still exist)."""
        data = self._load()
        folder = self._find(data, folder_id)
        held = len([p for p in folder.members if self._exists is None or self._exists(p)])
        data.folders = [f for f in data.folders if f.id != folder_id]
        self._save(data)
        self._release(data, folder.picture)
        return held

    # --- the icon ------------------------------------------------------------------------------------

    def set_emoji(self, folder_id: str, emoji: str) -> Folder:
        """The folder's icon: this emoji (folder_emoji: FolderError if it isn't one)."""
        return self._set_icon(folder_id, emoji=folder_emoji(emoji))

    def add_picture(self, data: bytes) -> str:
        """An uploaded picture, kept whole (shrunk) to be framed: its file name, for set_picture(), or discard()
        if it isn't used. ValueError if it isn't a picture."""
        return self.images.add(data)

    def set_picture(self, folder_id: str, name: str, frame: Frame) -> Folder:
        """The folder's icon: the square `frame` of the picture `name` (add_picture's), which then goes (the square
        is kept: PICTURE_SIZE pixels at most). ValueError if the picture is gone."""
        square = self.images.crop(name, frame.box(*self.images.size(name)), size=PICTURE_SIZE)
        try:
            return self._set_icon(folder_id, picture=square)
        except FolderError:
            self.discard(square)
            raise
        finally:
            if name != square:
                self.discard(name)

    def discard(self, name: str) -> None:
        """A picture's file, unless a folder shows it (add_picture's, not used after all)."""
        self._release(self._load(), name)

    def reset_icon(self, folder_id: str) -> Folder:
        """The folder's icon: a folder again."""
        return self._set_icon(folder_id)

    def _set_icon(self, folder_id: str, *, emoji: str = '', picture: str = '') -> Folder:
        data = self._load()
        folder = self._find(data, folder_id)
        old = folder.picture
        folder.emoji, folder.picture = emoji, picture
        self._save(data)
        self._release(data, old)
        return folder

    def _release(self, data: Folders, *names: str) -> None:
        """Delete these pictures' files, but those a folder shows (the same picture, for two folders)."""
        shown = {f.picture for f in data.folders}
        for name in names:
            if name and name not in shown:
                self.images.delete(name)

    def put(self, member_id: str, folder_id: str | None) -> None:
        """Put one in this folder (out of any other), or in none (None)."""
        data = self._load()
        target = self._find(data, folder_id) if folder_id else None
        for folder in data.folders:
            folder.members = [p for p in folder.members if p != member_id]
        if target is not None:
            target.members.append(member_id)
        self._save(data)

    def forget(self, member_ids: Iterable[str]) -> None:
        """Those deleted: out of their folders."""
        gone = set(member_ids)
        data = self._load()
        if any(gone & set(f.members) for f in data.folders):
            for folder in data.folders:
                folder.members = [p for p in folder.members if p not in gone]
            self._save(data)

    @staticmethod
    def _find(data: Folders, folder_id: str) -> Folder:
        folder = next((f for f in data.folders if f.id == folder_id), None)
        if folder is None:
            raise FolderError('This folder was deleted meanwhile.')
        return folder

    @staticmethod
    def _check_free(data: Folders, name: str, *, but: str = '') -> None:
        taken = next((f for f in data.folders if f.name.casefold() == name.casefold() and f.id != but), None)
        if taken is not None:
            raise FolderError(f'There\'s already a folder named "{taken.name}".')
