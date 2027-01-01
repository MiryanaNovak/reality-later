"""Shared by the Personas and Characters sections: a grid of pictures, and an editor.

The editor always has:
  - Identity: the picture (framed: see frame_dialog), Title, Name, plus any fields the section adds,
  - the section's own panels,
  - Lorebooks: add, remove, open; missing books shown in red, with Relink when a same-named book exists.

A section subclasses ProfileSection and overrides what it needs:

    class CharactersSection(ProfileSection[Character]):
        def card_subtitle(self, character): ...      # the line under the title in the grid
        def card(self, character): ...               # or the whole card (start from super().card())
        def prepare_cards(self): ...                 # runs before the grid is drawn (to count things once)
        def identity_fields(self, character, form): ...  # extra fields next to the picture
        def panels(self, character, form): ...       # its own panels (description, scenario, ...)
        def last_panels(self, character, form): ...  # and after Lorebooks
        def search_text(self, character): ...        # what the search looks in

A section's panels are drawn with `with self.part(key, title, ...)`: always open, or, with `foldable`, each
folding away (all but Identity), open or not as last left on this device (opened.py; `fold_default`: those
open until then).

Deleting a profile used by conversations warns about them in the confirm dialog. A section given its
`folders` (rpapp/folders.py) lists its items in them: folders_page.py.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, ClassVar, Generic, Literal
from urllib.parse import quote

from nicegui import events, ui

from ..lorebooks import LoreBook
from ..profiles import Frame, P, ProfileStore, default_frame
from ..storage import JsonStore
from .collection_page import Collection, CollectionPage
from .form import Form
from .frame_editor import ask_frame
from .list_view import Row, initials, plural
from .media import serve_images
from .opened import Opened
from .widgets import Audience, MenuItems, file_picker, folding_panel, not_found, panel

# ?back= a page accepts (came_from): the Conversations page only, with the group to open, if any
BACK_TO_CONVERSATIONS = re.compile(r'/conversations(\?(character|persona)=[a-z0-9][a-z0-9-]{0,80})?')

if TYPE_CHECKING:
    from ..conversations import ConversationStore
    from ..folders import FolderStore


class ProfileSection(Generic[P]):
    identity_classes = 'profile-identity'  # (Identity's grid: beside its fields, identity_side())
    # Texts a subclass can change
    title_hint = 'Only shown in this app'
    name_hint = 'Used in the chat'
    lore_books_caption = 'Their entries can come into play in chats.'
    lore_books_short = 'Background for chats'  # (folded: the line under its title)
    lore_books_audience: Audience | None = None  # tag the Lorebooks panel "Sent to the AI"
    foldable = False                        # its panels fold away (see part())
    import_max_size: ClassVar[int] = 100_000_000  # bytes: a file Import takes at most
    open_imported: ClassVar[bool] = False  # once imported (Import), open its editor
    fold_default: ClassVar[set[str]] = set()  # those open until changed on a device

    def __init__(self, store: ProfileStore[P], lore_books: JsonStore[LoreBook], *,
                 title: str, noun: str, path: str, create: Callable[[str], P],
                 empty_text: str, title_placeholder: str = '',
                 conversations: ConversationStore | None = None,
                 conversation_field: Literal['character', 'persona'] = 'character',
                 import_file: Callable[[str, bytes], tuple[P, str]] | None = None, import_accept: str = '',
                 export_file: Callable[[P], tuple[bytes, str, str]] | None = None, edit_suffix: str = '') -> None:
        """
        :param title: page title, e.g. 'Characters'
        :param noun: one item in lower case, e.g. 'character'
        :param path: where the grid lives, e.g. '/characters'; an item opens at <path>/<id>
        :param create: makes a new, unsaved item from its title
        :param conversations: where conversations are, to warn before deleting a profile they use
        :param conversation_field: which side of a conversation these profiles are
        :param import_file: reads a file into a saved item (see Collection.import_file); None: no Import button
        :param import_accept: the files the Import button offers, e.g. '.png,.json'
        :param export_file: writes an item to a file (see Collection.export_file); None: no Export
        :param edit_suffix: where the editor is, after an item's own page (see Collection.edit_suffix)
        """
        self.store = store
        self.lore_books = lore_books
        self.noun = noun
        self.conversations = conversations
        self.conversation_field = conversation_field
        self.image_url = serve_images(path.strip('/'), store.images)
        self.image_path = f'/media/{path.strip("/")}/'  # (where image_url's are)
        self.collection = Collection(
            title=title, noun=noun, path=path, store=store,
            row=self.card,
            items=self._list_items,
            delete_warning=self._delete_warning,
            create=lambda label, kind: create(label or f'New {noun}'),
            layout='grid', importable=import_file is not None, exportable=export_file is not None,
            export_file=export_file,
            import_file=import_file, import_accept=import_accept or '.json,application/json',
            import_max_size=self.import_max_size, open_imported=self.open_imported,
            label_name='Title', name_placeholder=title_placeholder,
            search=lambda item: self.search_text(item),
            empty_text=empty_text,
            edit_suffix=edit_suffix,
        )
        self.pages = CollectionPage(self.collection)
        self.folders: FolderStore | None = None  # its folders (None: none, a plain grid)
        self.opened = Opened(f'rp_{noun}_sections', default=self.fold_default)  # (with `foldable`)

    # -- what subclasses override ------------------------------------------------------

    def card_subtitle(self, item: P) -> str:
        return item.name

    def search_text(self, item: P) -> str:
        return f'{item.title} {item.name} {item.description}'

    def prepare_cards(self) -> None:
        """Runs once before the grid is drawn: count things here rather than once per card."""

    def item_menu(self, item: P) -> MenuItems:
        """More of the editor page's ⋮ menu (before Delete)."""
        return ()

    def intro(self, item: P) -> None:
        """Under the page's title, before the panels: say what the parts are for."""

    def identity_fields(self, item: P, form: Form) -> None:
        """Extra fields under Title and Name."""

    def panels(self, item: P, form: Form) -> None:
        """The section's own panels, between Identity and Lorebooks."""

    def last_panels(self, item: P, form: Form) -> None:
        """The section's own panels after Lorebooks."""

    # -- pages -----------------------------------------------------------------------

    def list_page(self) -> None:
        if self.folders is None:
            self.pages.list_page()
        else:
            from .folders_page import FolderPage
            FolderPage(self).build()

    def _list_items(self) -> list[P]:
        items = self.store.list()
        self.prepare_cards()
        return items

    def _delete_warning(self, item: P) -> str:
        if self.conversations is None:
            return ''
        count = len(self.conversations.using(self.conversation_field, item.id))
        if not count:
            return ''
        return f'It is used by {plural(count, "conversation")}. They will be kept, with this {self.noun} shown as missing.'

    def card(self, item: P) -> Row:
        missing = item.missing_lorebooks(self.lore_books.exists)
        return Row(
            title=item.title,
            subtitle=self.card_subtitle(item),
            image=self.image_url(item.image) if self.store.images.path(item.image) else '',  # (gone: the initials)
            warning=f'{plural(len(missing), "lorebook")} missing' if missing else '',
        )

    def came_from(self, chat: str = '', back: str = '') -> tuple[str, str]:
        """Where a page opened from elsewhere goes back to: a chat (?chat=<its id>), or the Conversations page
        (?back=/conversations, with the group to open: ?character= or ?persona=). Anything else: nowhere ('').
        Returns (where, the query that says it, for the pages opened from that page)."""
        if chat and self.conversations is not None and self.conversations.exists(chat):
            return f'/conversations/{chat}', f'?chat={chat}'
        if back and BACK_TO_CONVERSATIONS.fullmatch(back):
            return back, f'?back={quote(back, safe="")}'
        return '', ''

    def edit_page(self, item_id: str, chat: str = '', back: str = '') -> None:
        """`chat`, `back`: opened from a chat, or the Conversations page (came_from): back goes back there; through
        the item's own page when its editor is apart (a character's page, then Edit), else straight there."""
        try:
            item = self.store.get(item_id)
        except ValueError:
            item = None
        if item is None:
            not_found(self.noun.capitalize(), self.collection.path)
            return
        where, query = self.came_from(chat, back)
        back = (f'{self.collection.item_path(item)}{query}' if self.collection.edit_suffix else where) if where \
            else None

        def changed() -> None:
            self.store.save_soon(item)
            title.text = item.title or 'Untitled'
            side_changed()  # (the initials follow the title while there's no picture; a preview, what it shows)

        title = self.pages.item_header(item, f'{self.noun.capitalize()}. Changes save automatically.',
                                       menu=self.item_menu(item), back=back)
        self.intro(item)
        form = Form(on_change=changed)

        with panel('Identity'):
            with ui.element('div').classes(self.identity_classes):
                with ui.column().classes('items-center gap-2 min-w-0'):
                    side_changed = self.identity_side(item)
                with ui.column().classes('gap-3 min-w-0'):
                    form.text(item, 'title', 'Title', hint=self.title_hint)
                    form.text(item, 'name', 'Name', hint=self.name_hint)
                    self.identity_fields(item, form)

        self.panels(item, form)

        missing = bool(item.missing_lorebooks(self.lore_books.exists))  # (open, to see which)
        with self.part('lore-books', 'Lorebooks', short=self.lore_books_short, about=self.lore_books_caption,
                       audience=self.lore_books_audience, opened=True if missing else None):
            self._lore_book_editor(item)

        self.last_panels(item, form)

    def identity_side(self, item: P) -> Callable[[], None]:
        """Beside the Identity fields: its picture, to change (a persona's). Returns what to do when a field
        changed."""
        picture = self._picture_editor(item)
        return lambda: None if item.image else picture.refresh()

    @contextmanager
    def part(self, key: str, title: str, *, short: str = '', about: str = '', audience: Audience | None = None,
             opened: bool | None = None) -> Iterator[None]:
        """One of the editor's panels. `about`: what it's for; `short`, the same in a few words, shown under its
        title when it's folded (`foldable`). `opened`: open (or not) whatever it was last time."""
        if not self.foldable:
            with panel(title, about or short, audience=audience):
                yield
            return
        is_open = self.opened.is_open(key) if opened is None else opened
        with folding_panel(title, short, opened=is_open, audience=audience, about=about) as expansion:
            expansion.mark(f'part-{key}')
            expansion.on_value_change(lambda e: self.opened.set(key, bool(e.value)))
            yield

    # -- for other pages ---------------------------------------------------------------

    def links(self, items: list[P], on_click: Callable[[P], Any] | None = None, *, current: str | None = None,
              captions: Callable[[P], Iterable[str]] | None = None) -> None:
        """A compact list of items with their picture. Clicking one opens its editor, or calls `on_click`.
        `current`: the id of the one chosen now (a chat's persona), marked so. `captions`: more lines under an
        item's name (its folder, when searched...)."""
        def clicked(item: P) -> Any:
            return on_click(item) if on_click else ui.navigate.to(self.collection.edit_path(item))

        with ui.list().props('separator bordered').classes('w-full rounded-borders'):
            for item in items:
                with ui.item(on_click=lambda i=item: clicked(i)).mark(f'link-{item.id}') as row:
                    with ui.item_section().props('avatar'):
                        with ui.element('div').classes('profile-thumb'):
                            if item.image:
                                ui.image(self.image_url(item.image)).props('ratio=1 fit=cover no-spinner') \
                                    .classes('w-full h-full')
                            else:
                                ui.label(initials(item.title))
                    with ui.item_section().classes('min-w-0'):
                        ui.item_label(item.title)
                        if item.name and item.name != item.title:
                            ui.item_label(item.name).props('caption')
                        for line in captions(item) if captions is not None else ():
                            ui.item_label(line).props('caption')
                    if item.id == current:
                        row.props('active aria-current=true')
                        with ui.item_section().props('side'):
                            ui.label('Current').classes('text-sm').mark('current')

    # -- shared parts of the editor ----------------------------------------------------

    def _picture_editor(self, item: P, *, shown: bool = True,
                        after: Callable[[], None] | None = None) -> ui.refreshable:
        """The picture (`shown`: else only its buttons, under a preview that shows it) and its buttons: add or
        change it, reframe it, remove it. `after`: called once it changed."""
        def changed() -> None:
            picture.refresh()
            if after is not None:
                after()

        async def handle_file(e: events.UploadEventArguments) -> None:
            try:
                self.store.set_picture(item, await e.file.read())
            except ValueError as err:
                ui.notify(str(err), type='negative')
                return
            self.store.save(item)  # right away, so the old picture's files can go
            changed()
            await reframe(new=True)

        async def reframe(new: bool = False) -> None:
            frame = await self.frame_dialog(item, new=new)
            if frame is not None:
                self.store.frame_picture(item, frame)
                self.store.save(item)
                changed()

        def remove() -> None:
            self.store.remove_picture(item)
            self.store.save(item)
            changed()

        picker = file_picker(handle_file, accept='image/*').mark('picture-upload')

        @ui.refreshable
        def picture() -> None:
            if shown:
                with ui.element('div').classes('profile-picture'):
                    if item.image:
                        ui.image(self.image_url(item.image)) \
                            .props(f'ratio=1 fit=cover alt="Picture of {item.title.replace(chr(34), "")}"') \
                            .classes('w-full h-full')
                    else:
                        ui.label(initials(item.title)).classes('grid-card-initials')
            with ui.row().classes('gap-1 justify-center'):
                ui.button('Change picture' if item.image else 'Add picture', icon='image').props('outline dense') \
                    .classes('px-2').on('click', js_handler=picker.js_open)
                if item.image:
                    ui.button(icon='crop', on_click=lambda: reframe()) \
                        .props('flat round dense aria-label="Reframe the picture"').tooltip('Reframe') \
                        .mark('reframe-picture')
                    ui.button(icon='delete_outline', on_click=remove) \
                        .props('flat round dense aria-label="Remove picture"').tooltip('Remove picture') \
                        .mark('remove-picture')

        picture()
        return picture

    async def frame_dialog(self, item: P, *, new: bool = False) -> Frame | None:
        """Ask which square of the picture to show; None if the dialog is closed without saving."""
        full = item.image_full or item.image
        if not full or self.store.images.path(full) is None:
            return None
        frame = item.image_frame or default_frame(*self.store.images.size(full))
        return await ask_frame(self.image_url(full), frame,
                               title='Frame the new picture' if new else 'Reframe the picture',
                               hint='The square is what shows everywhere; the whole picture is kept.',
                               cancel='Keep as it is' if new else 'Cancel')

    def _lore_book_editor(self, item: P) -> None:
        def save() -> None:
            self.store.save_soon(item)
            books.refresh()

        def add(book: LoreBook) -> None:
            item.add_lorebook(book.id, book.name)
            save()

        def remove(book_id: str) -> None:
            item.remove_lorebook(book_id)
            save()

        def relink(old_id: str, book: LoreBook) -> None:
            item.replace_lorebook(old_id, book.id, book.name)
            save()
            ui.notify(f'"{book.name}" is linked again', type='positive')

        @ui.refreshable
        def books() -> None:
            available = {book.id: book for book in self.lore_books.list()}
            by_name = {book.name: book for book in available.values()}

            # Keep the remembered names up to date while the books exist.
            renamed = False
            for ref in item.lorebooks:
                book = available.get(ref.id)
                if book and book.name != ref.name:
                    ref.name, renamed = book.name, True
            if renamed:
                self.store.save_soon(item)

            if item.lorebooks:
                with ui.list().props('separator bordered').classes('w-full rounded-borders'):
                    for ref in item.lorebooks:
                        book = available.get(ref.id)
                        with ui.item().mark(f'lorebook-{ref.id}'):
                            with ui.item_section().props('avatar'):
                                if book:
                                    ui.icon('auto_stories', color='primary')
                                else:
                                    ui.icon('error_outline', color='negative')
                            with ui.item_section().classes('min-w-0'):
                                if book:
                                    ui.item_label(book.name)
                                    ui.item_label(plural(len(book.entries), 'entry')).props('caption')
                                else:
                                    ui.item_label(f'Lorebook "{ref.name}" is missing').classes('text-negative')
                                    replacement = by_name.get(ref.name)
                                    ui.item_label(
                                        'A lorebook with this name exists: relink to use it.' if replacement else
                                        'It was deleted, or its file was renamed. Remove it, or import it again.'
                                    ).props('caption')
                            with ui.item_section().props('side'):
                                with ui.row().classes('no-wrap gap-0 items-center'):
                                    if book:
                                        ui.button(icon='open_in_new',
                                                  on_click=lambda b=book: ui.navigate.to(f'/lorebooks/{b.id}')) \
                                            .props('flat round dense aria-label="Open"').tooltip('Open')
                                    elif replacement := by_name.get(ref.name):
                                        ui.button('Relink', on_click=lambda r=ref, b=replacement: relink(r.id, b)) \
                                            .props('flat dense')
                                    ui.button(icon='close', on_click=lambda r=ref: remove(r.id)) \
                                        .props('flat round dense aria-label="Remove"').tooltip('Remove') \
                                        .mark('remove-lorebook')
            else:
                ui.label('No lorebooks yet.').classes('muted')

            choices = {book.id: book.name for book in available.values()
                       if not any(ref.id == book.id for ref in item.lorebooks)}
            if choices:
                ui.select(choices, label='Add a lorebook',
                          on_change=lambda e: add(available[e.value]) if e.value else None) \
                    .classes('w-full').props('outlined')
            elif not available:
                with ui.row().classes('items-center gap-1'):
                    ui.label('You have no lorebooks yet.').classes('text-sm muted')
                    ui.link('Create one', '/lorebooks').classes('text-sm')

        books()
