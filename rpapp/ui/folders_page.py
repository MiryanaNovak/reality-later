"""The list page of personas or characters in folders (rpapp/folders.py): only for keeping them in order, the
AI never knows of them.

    FolderPage(section).build()   # section: a ProfileSection with its `folders` (profile_page.py)

  - the folders, by name, each folding open onto its cards, then the cards in no folder;
  - New folder (beside Import and New) asks for its name; a folder's ⋮ menu renames or deletes it (what it
    holds stays, in no folder), or changes its icon: an emoji (one of EMOJI, or any other typed), a picture of
    yours (framed: the square shown), or the folder again;
  - a card's ⋮ menu puts it in a folder (or one made there), moves it to another, or takes it out; a copy
    goes in the same folder;
  - the search goes through them all, saying which folder each one found is in.

The folders open are kept while you go to an item and back (for the browser tab), and in a cookie (for the
device: opened.py). A closed folder's cards are built only as it's first opened: those you don't look at cost
nothing (a phone takes long to draw a hundred cards). folder_links() is the same, folded, for choosing one:
choose_persona(), the persona picker of a new chat, and of a chat's ⋮ › Change persona.
"""
from __future__ import annotations

import asyncio
import unicodedata
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

from nicegui import events, ui

from ..folders import EMOJI_MAX, NAME_MAX, Folder, FolderError, FolderStore, folder_emoji
from ..profiles import P, default_frame
from .form import error_text
from .frame_editor import ask_frame
from .list_view import Action, actions_menu, plural, render_card
from .media import serve_images
from .opened import Opened
from .widgets import Dialog, ask_name, confirm, file_picker, page_bar

if TYPE_CHECKING:
    from .profile_page import ProfileSection

# The emoji offered for a folder's icon (any other can be typed): the stories' kinds, more or less
EMOJI = ('🐉 🧙 🧝 🧛 🧜 🦄 🏰 👑 '
         '⚔️ 🛡️ 🔮 ✨ 📜 🗺️ ⚓ 🏴‍☠️ '
         '🚀 🤖 👽 🛸 🌌 🧪 ⚙️ 💻 '
         '👻 💀 🕯️ 🔪 🕵️ 🎃 🦇 🕸️ '
         '❤️ 💋 🌹 💍 🥀 🎭 🍷 ☕ '
         '🐺 🦊 🐱 🐾 🌙 ⭐ 🔥 🌸 '
         '🌊 🌲 🍄 🏝️ 🏫 🏙️ 🎮 📚').split()


def emoji_name(emoji: str) -> str:
    """What an emoji shows, in words (for screen readers): its first character's Unicode name."""
    return unicodedata.name(emoji[0], 'emoji').lower()


def picture_url(folders: FolderStore) -> Callable[[str], str]:
    """Where the browser gets the folders' pictures (served from here on)."""
    return serve_images(folders.media, folders.images)


def folder_icon(folder: Folder, folders: FolderStore, url: Callable[[str], str], *,
                size: Literal['', 'small', 'big'] = '') -> ui.element:
    """The folder's icon in its square: its picture, its emoji, or a folder (the default; also when its picture's
    file is gone). Only to look at: the folder's name says which it is."""
    with ui.element('div').classes(f'profile-thumb folder-icon {size}').props('aria-hidden=true') as square:
        if folder.picture and folders.images.path(folder.picture) is not None:
            picture = ui.element('img').mark('folder-picture')
            picture._props.update(src=url(folder.picture), alt='')
        elif folder.emoji:
            ui.label(folder.emoji).classes('folder-emoji').mark('folder-emoji')
        else:
            ui.icon('folder', size={'small': '20px', 'big': '36px'}.get(size, 'sm')).mark('folder-default')
    return square


class FolderPage:
    def __init__(self, section: ProfileSection[P]) -> None:
        assert section.folders is not None
        self.section = section
        self.folders = section.folders
        self.noun = section.noun
        self.opened = Opened(f'rp_{section.noun}_folders')
        self.picture_url = picture_url(self.folders)

    def build(self) -> None:
        pages, collection = self.section.pages, self.section.collection
        new_dialog = pages.new_item_dialog()

        def new_folder_button() -> None:
            ui.button('New folder', icon='create_new_folder', on_click=lambda: self.new_folder(view.refresh)) \
                .props('outline aria-label="New folder"').mark('new-folder')

        page_bar(collection.title, actions=lambda: pages.buttons(lambda: view.refresh(), new_dialog,
                                                                 before_new=new_folder_button))
        with ui.column().classes('w-full gap-3'):
            search = ui.input(placeholder='Search').props('clearable outlined dense debounce=250') \
                .classes('w-full').mark(f'{self.noun}-search')
            with search.add_slot('prepend'):
                ui.icon('search')

            @ui.refreshable
            def view() -> None:
                self._view(search, view.refresh)

            search.on_value_change(view.refresh)
            view()

    # -- the folders and the cards ----------------------------------------------------------------------

    def _view(self, search: ui.input, refresh: Callable[[], None]) -> None:
        opened = self._open()
        items = self.section._list_items()
        folders = self.folders.list()
        known = {item.id for item in items}
        folder_of = {member: folder for folder in folders for member in folder.members if member in known}
        query = (search.value or '').strip().lower()
        search.set_visibility(len(items) >= 8 or bool(query))

        if query:  # (through them all, folders or not)
            text = self.section.collection.search or (lambda item: item.label)
            found = [item for item in items if query in text(item).lower()]
            if not found:
                with ui.column().classes('panel gap-1'):
                    ui.label(f'Nothing matches “{query}”').classes('panel-title')
                return
            self._grid(found, folder_of, refresh, with_folder=True)
            return
        if not items and not folders:
            with ui.column().classes('panel gap-1'):
                ui.label(f'No {self.noun}s yet').classes('panel-title')
                ui.label(self.section.collection.empty_text).classes('muted')
            return

        filled: set[str] = set()  # (the folders whose cards are built)
        for folder in folders:
            members = [item for item in items if folder_of.get(item.id) is folder]
            expansion = ui.expansion(value=folder.id in opened).classes('panel fold tree-group item-folder') \
                .mark(f'folder-{folder.id}')

            def fill(expansion: ui.expansion = expansion, members: list = members, folder_id: str = folder.id) -> None:
                """What the folder holds, built the first time it's open."""
                if folder_id in filled:
                    return
                filled.add(folder_id)
                with expansion:
                    if members:
                        self._grid(members, folder_of, refresh)
                    else:
                        ui.label(f'This folder is empty: put {self.noun}s in it from their ⋮ menu.') \
                            .classes('muted text-sm')

            def opened_or_closed(e: Any, folder_id: str = folder.id, fill: Callable[[], None] = fill) -> None:
                self._set_open(folder_id, e.value)
                if e.value:
                    fill()

            expansion.on_value_change(opened_or_closed)
            with expansion.add_slot('header'):
                with ui.row().classes('w-full items-center no-wrap gap-3 min-w-0'):
                    folder_icon(folder, self.folders, self.picture_url)
                    with ui.column().classes('gap-0 min-w-0 grow'):
                        ui.label(folder.name).classes('tree-group-title break-words')
                        ui.label(plural(len(members), self.noun) if members else 'Empty').classes('text-sm muted')
                    actions_menu(folder, [
                        Action('Rename', lambda f: self.rename_folder(f, refresh), marker='rename-folder'),
                        Action('Change icon', lambda f: self.change_icon(f, refresh), marker='folder-icon'),
                        Action('Delete', lambda f, n=len(members): self.delete_folder(f, n, refresh), danger=True,
                               marker='delete-folder'),
                    ])
            if expansion.value:
                fill()

        unfiled = [item for item in items if item.id not in folder_of]
        if unfiled:  # (under folders: as wide as theirs, for cards of the same size, in the same columns)
            self._grid(unfiled, folder_of, refresh, inset=bool(folders))

    def _grid(self, items: list, folder_of: dict[str, Folder], refresh: Callable[[], None], *,
              with_folder: bool = False, inset: bool = False) -> None:
        section = self.section
        with ui.element('div').classes('item-grid' + (' inset' if inset else '')):
            for item in items:
                folder = folder_of.get(item.id)
                row = section.card(item)
                if with_folder and folder is not None:
                    row.note = f'In {folder.name}'
                render_card(item, row, key=item.id, actions=self._actions(folder, refresh),
                            on_open=lambda i: ui.navigate.to(section.collection.item_path(i)))

    def _actions(self, folder: Folder | None, refresh: Callable[[], None]) -> list[Action]:
        """The card's ⋮ menu: the section's (Edit, Duplicate, Export...), with the folder's before Delete."""
        def take_out(item: Any) -> None:
            self._put(item.id, None)
            ui.notify(f'"{item.label}" is in no folder now')
            refresh()

        if folder is not None:
            extra = [Action('Move to another folder', lambda i: self.choose_folder(i, folder, refresh),
                            marker='move-to-folder'),
                     Action('Remove from folder', take_out, marker='remove-from-folder')]
        else:
            extra = [Action('Add to a folder', lambda i: self.choose_folder(i, None, refresh), marker='add-to-folder')]
        return self.section.pages.actions(
            refresh, extra=extra,
            duplicated=lambda item, copy: self._put(copy.id, folder.id) if folder is not None else None,
            deleted=lambda item: self.folders.forget([item.id]))

    def _put(self, member_id: str, folder_id: str | None) -> bool:
        try:
            self.folders.put(member_id, folder_id)
        except FolderError as e:
            ui.notify(str(e), type='warning')
            return False
        if folder_id:
            self._set_open(folder_id, True)  # (to see it there)
        return True

    # -- folders ------------------------------------------------------------------------------------------

    async def new_folder(self, refresh: Callable[[], None]) -> Folder | None:
        """Ask for the new folder's name, then make it (open, to fill)."""
        with ui.context.client.layout, Dialog() as dialog, ui.card().classes('dialog-card').mark('folder-dialog'):
            ui.label('New folder').classes('panel-title')
            name = ui.input('Name', placeholder='e.g. Fantasy').classes('w-full') \
                .props(f'autofocus maxlength={NAME_MAX}').mark('folder-name').on('keydown.enter', lambda: create())
            with ui.row().classes('w-full justify-end gap-2'):
                ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat')
                ui.button('Create', on_click=lambda: create()).mark('folder-create')

        def create() -> None:
            try:
                dialog.submit(self.folders.create(name.value or ''))
            except FolderError as e:
                name.error = str(e)

        name.on_value_change(lambda: setattr(name, 'error', None))
        folder = await dialog
        _delete(dialog)
        if isinstance(folder, Folder):
            self._set_open(folder.id, True)
            refresh()
            return folder
        return None

    async def rename_folder(self, folder: Folder, refresh: Callable[[], None]) -> None:
        name = await ask_name('Rename the folder', folder.name, max_length=NAME_MAX)
        if not name:
            return
        try:
            self.folders.rename(folder.id, name)
        except FolderError as e:
            ui.notify(error_text(e, location=False), type='warning')
            return
        refresh()

    async def delete_folder(self, folder: Folder, members: int, refresh: Callable[[], None]) -> None:
        kept = (f'Its {plural(members, self.noun)} {"stays" if members == 1 else "stay"}: in no folder any more.'
                if members else 'It\'s empty.')
        if not await confirm(f'Delete the folder "{folder.name}"?', kept, 'Delete'):
            return
        try:
            self.folders.delete(folder.id)
        except FolderError as e:
            ui.notify(str(e), type='warning')
        self._set_open(folder.id, False)
        ui.notify(f'Deleted the folder "{folder.name}"')
        refresh()

    async def choose_folder(self, item: Any, current: Folder | None, refresh: Callable[[], None]) -> None:
        """Which folder to put the item in (or a new one, named here)."""
        others = [f for f in self.folders.list() if current is None or f.id != current.id]
        with ui.context.client.layout, Dialog() as dialog, ui.card().classes('dialog-card').mark('folder-picker'):
            ui.label(f'Put "{item.label}" in a folder').classes('panel-title')
            if others:
                with ui.list().props('separator bordered').classes('w-full rounded-borders browse-list'):
                    for folder in others:
                        with ui.item(on_click=lambda f=folder: dialog.submit(f.id)).mark(f'pick-{folder.id}'):
                            with ui.item_section().props('avatar'):
                                folder_icon(folder, self.folders, self.picture_url, size='small')
                            ui.item_section(folder.name)
            else:
                ui.label(f'There\'s no {"other " if current else ""}folder yet: make one.').classes('muted')
            with ui.row().classes('w-full items-start no-wrap gap-2'):
                name = ui.input('New folder', placeholder='Its name').classes('grow') \
                    .props(f'dense outlined maxlength={NAME_MAX}').mark('picker-folder-name') \
                    .on('keydown.enter', lambda: create())
                ui.button('Create', on_click=lambda: create()).props('outline').classes('mt-1').mark('picker-create')
            with ui.row().classes('w-full justify-end'):
                ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat')

        def create() -> None:
            try:
                dialog.submit(self.folders.create(name.value or '').id)
            except FolderError as e:
                name.error = str(e)

        name.on_value_change(lambda: setattr(name, 'error', None))
        chosen = await dialog
        _delete(dialog)
        if isinstance(chosen, str) and self._put(item.id, chosen):
            folder = self.folders.get(chosen)
            ui.notify(f'"{item.label}" is in {folder.name if folder else "the folder"} now')
            refresh()

    async def change_icon(self, folder: Folder, refresh: Callable[[], None]) -> None:
        """The folder's icon: an emoji (one offered, or typed), a picture of yours (then framed), or the folder
        again. Each is used as soon as it's chosen."""
        async def picture_chosen(e: events.UploadEventArguments) -> None:
            try:
                name = await asyncio.to_thread(self.folders.add_picture, await e.file.read())
            except ValueError as err:
                ui.notify(str(err), type='negative')
                return
            dialog.submit(('picture', name))

        def typed_emoji() -> None:
            try:
                dialog.submit(('emoji', folder_emoji(typed.value or '')))
            except FolderError as e:
                typed.error = str(e)

        with ui.context.client.layout, Dialog() as dialog, \
                ui.card().classes('dialog-card').mark('folder-icon-dialog'):
            with ui.row().classes('w-full items-center no-wrap gap-3 min-w-0'):
                folder_icon(folder, self.folders, self.picture_url, size='big').mark('folder-icon-now')
                with ui.column().classes('gap-0 min-w-0'):
                    ui.label('Folder icon').classes('panel-title')
                    ui.label(folder.name).classes('muted break-words')
            ui.label('An emoji').classes('text-sm muted -mb-2')
            with ui.element('div').classes('emoji-grid'):
                for emoji in EMOJI:
                    ui.button(emoji, on_click=lambda e=emoji: dialog.submit(('emoji', e))) \
                        .props(f'flat dense no-caps aria-label="{emoji_name(emoji)}"') \
                        .classes('chosen' if emoji == folder.emoji else '').mark(f'emoji-{emoji}')
            with ui.row().classes('w-full items-start no-wrap gap-2'):
                typed = ui.input('Or another one', placeholder='Type or paste an emoji',
                                 value=folder.emoji if folder.emoji not in EMOJI else '') \
                    .props(f'dense outlined maxlength={EMOJI_MAX}').classes('grow').mark('emoji-typed') \
                    .on('keydown.enter', typed_emoji)
                ui.button('Use', on_click=typed_emoji).props('outline').classes('mt-1').mark('emoji-use')
            typed.on_value_change(lambda: setattr(typed, 'error', None))
            ui.label('Or a picture of yours').classes('text-sm muted -mb-2')
            picker = file_picker(picture_chosen, accept='image/*').mark('folder-picture-upload')
            ui.button('Choose a picture', icon='image').props('outline') \
                .on('click', js_handler=picker.js_open).mark('folder-picture-choose')
            with ui.row().classes('w-full items-center justify-between gap-2'):
                if folder.emoji or folder.picture:
                    ui.button('Use the folder icon', icon='folder', on_click=lambda: dialog.submit(('default', ''))) \
                        .props('flat').mark('folder-icon-default')
                else:
                    ui.element('div')
                ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat').mark('folder-icon-cancel')
        chosen = await dialog
        _delete(dialog)
        if not isinstance(chosen, tuple):
            return
        kind, value = chosen
        try:
            if kind == 'emoji':
                self.folders.set_emoji(folder.id, value)
            elif kind == 'default':
                self.folders.reset_icon(folder.id)
            elif not await self._frame_picture(folder, value):
                return
        except (FolderError, ValueError) as e:
            ui.notify(str(e), type='warning')
            return
        refresh()

    async def _frame_picture(self, folder: Folder, name: str) -> bool:
        """Which square of a picture just chosen is the folder's icon; then it is. False: none (Cancel)."""
        frame = await ask_frame(self.picture_url(name), default_frame(*self.folders.images.size(name)),
                                title='Frame the picture', hint='The square is the folder\'s icon.')
        if frame is None:
            self.folders.discard(name)
            return False
        self.folders.set_picture(folder.id, name, frame)
        return True

    # -- which folders are open ---------------------------------------------------------------------------

    def _open(self) -> set[str]:
        """The folders open on this browser tab's page (from the device's cookie, the first time)."""
        return self.opened.keys()

    def _set_open(self, folder_id: str, is_open: bool) -> None:
        self.opened.set(folder_id, is_open)


def folder_links(section: ProfileSection[P], on_click: Callable[[P], Any], *, current: str | None = None) -> None:
    """The section's items to choose from: each folder (folded, but for the one holding `current`, the id of the one
    chosen now: marked so) with its own, then those in none."""
    items = section.store.list()
    folders = section.folders.list() if section.folders is not None else []
    url = picture_url(section.folders) if section.folders is not None else str
    known = {item.id for item in items}
    filed: set[str] = set()
    with ui.column().classes('w-full gap-2'):
        for folder in folders:
            members = [item for item in items if item.id in folder.members and item.id in known]
            filed |= {item.id for item in members}
            if not members:
                continue
            with ui.expansion(value=current in {item.id for item in members}) \
                    .classes('w-full picker-folder').mark(f'picker-folder-{folder.id}') as expansion:
                with expansion.add_slot('header'):
                    with ui.item_section().props('avatar'):
                        folder_icon(folder, section.folders, url, size='small')
                    with ui.item_section():
                        ui.item_label(folder.name)
                        ui.item_label(plural(len(members), section.noun)).props('caption')
                section.links(members, on_click=on_click, current=current)
        unfiled = [item for item in items if item.id not in filed]
        if unfiled:
            section.links(unfiled, on_click=on_click, current=current)


async def choose_persona(personas: ProfileSection[P], *, title: str, current: str | None = None,
                         note: str = '') -> P | str | None:
    """Which persona to be (a new chat's, or another for a chat: `current`, the one it has), in a dialog: the persona
    chosen, 'create' (there's none yet: Create a persona), or None (Cancel). `note`: a line under the question."""
    with ui.context.client.layout, Dialog() as dialog, \
            ui.card().classes('dialog-card').mark('persona-picker'):
        ui.label(title).classes('panel-title')
        if personas.store.list():
            ui.label('Who will you be? Choose a persona.').classes('muted')
            if note:
                ui.label(note).classes('muted text-sm').mark('persona-picker-note')
            with ui.column().classes('w-full browse-list'):
                folder_links(personas, on_click=dialog.submit, current=current)  # (in their folders, if any)
        else:
            ui.label('You need a persona first: who you are in the chat.').classes('muted')
            ui.button('Create a persona', icon='face', on_click=lambda: dialog.submit('create'))
        with ui.row().classes('w-full justify-end'):
            ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat')
    choice = await dialog
    try:
        dialog.delete()
    except (ValueError, KeyError):  # the browser tab was closed meanwhile
        return None
    return choice


def _delete(dialog: ui.dialog) -> None:
    try:
        dialog.delete()
    except (ValueError, KeyError):  # (the browser tab was closed meanwhile)
        pass
