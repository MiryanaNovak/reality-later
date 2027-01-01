"""The Characters section, built on the shared profile page (profile_page.py).

    /characters                 their folders (folders_page.py), each folding open onto its characters' cards,
                                then the characters in none. Each card is as high as the others, whatever
                                it holds (the golden ratio's: theme.py): its summary cut to fit; at the
                                bottom, its conversations' count (an icon and a number, a link to them) and
                                New chat (an icon: whose persona picker shows the personas' folders);
                                Import reads a character card (PNG, JSON or CharX, V1 to V3: see cards.py)
                                and opens the new character's editor; Export (in each character's ⋮ menu)
                                writes one as a PNG (V2)
    /characters/<character id>  one character, to look at: its picture, title, tags and summary, whether it's
                                published or downloaded (sharing_page.py), its description as it shows,
                                and its conversations (conversations_page.py), with New chat; Edit opens
                                its editor. A card opens it
    /characters/<id>/edit       its editor (the cards' ⋮ › Edit, New, Duplicate): its card as it shows, on
                                the Characters page or in a catalog (a toggle, kept on this device; nothing
                                in it clickable), under it its picture's buttons; beside it its title, name,
                                summary and tags. Then, each folding away (open or not as last left on this
                                device), its description, scenario, first messages, example dialogues, what
                                the memory keeps about you (tracked_editor.py), lorebooks, and the
                                connection and prompt its chats use (chat_settings.py); each part says
                                whether the AI gets it. Its ⋮ menu: Publish (sharing_page.py), when sharing
                                can run here

The summary is plain text, as much as a shared card's catalog entry holds; the description, Markdown with
basic HTML and pictures of its own (descriptions.py): written, or seen as it shows (Write, Preview). Too big
a card to be published (its pictures, mostly) is said at the top of the page.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import weakref
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nicegui import Client, events, ui

from ..cards import (IMPORT_MAX_BYTES, Card, card_data, card_png, card_png_size, megabytes, read_card, save_card,
                     store_book, store_pictures)
from ..characters import Character, CharacterStore, new_character
from ..conversations import ConversationStore
from ..descriptions import (MAX_SUMMARY_BYTES, PICTURE_SPAN, card_line, has_pictures, inlining_growth,
                            pictures_in, utf8_size, with_inlined_pictures, with_picture_urls)
from ..folders import FolderStore
from ..lorebooks import LoreBook
from ..personas import Persona
from ..publishing.catalog_format import MAX_CARD_TAGS, MAX_FILE_BYTES, normalize_tags
from ..reformat import KINDS, Kind, default_rules, to_reformat
from ..safe_html import description_html
from ..storage import JsonStore
from .collection_page import safe_file_name
from .form import Form, merged_values, text_stats
from .tags_field import TagsField
from .list_view import Action, Link, Row, initials, plural, render_card
from .opened import Chosen
from .sharing_cards import NOT_ADDED, TagActions, character_card
from .chat_page import MARKDOWN as CHAT_MARKDOWN
from .chat_page import message_html
from .chat_settings import ChatChoices, character_panel, new_chat_settings
from .folders_page import choose_persona
from .profile_page import ProfileSection
from .reformat_view import review, undo
from .tracked_editor import ABOUT as TRACKED_ABOUT
from .tracked_editor import SHORT as TRACKED_SHORT
from .tracked_editor import tracked_editor
from .widgets import (MarkdownView, MenuItems, audience_legend, browser_languages, confirm, file_picker,
                      not_found, page_bar, panel)

if TYPE_CHECKING:
    from .sharing_page import SharingSection

log = logging.getLogger(__name__)

MACROS_HINT = 'Write {{char}} for the character\'s name and {{user}} for yours; {{sub}}, {{obj}}, {{poss}}, ' \
              '{{poss_p}} and {{ref}} for your persona\'s pronouns (she, her, her, hers, herself).'
DESCRIPTION_MARKDOWN = ['break-on-newline', 'fenced-code-blocks', 'tables', 'strike']
# Links in a description open in a new tab (the app stays where it is)
NEW_TAB = ('(e) => { const a = e.target.closest("a[href]"); if (a) { e.preventDefault(); '
           'window.open(a.href, "_blank", "noopener,noreferrer"); } }')
SUMMARY_TOO_LONG = (f'Too long: {MAX_SUMMARY_BYTES // 1024} KB at most, as shared characters hold (about '
                    f'{MAX_SUMMARY_BYTES // 1000},000 letters; fewer in scripts like Chinese or Japanese). Shorten '
                    f'it, or move the rest to the Description.')


class CharactersSection(ProfileSection[Character]):
    title_hint = 'Not sent to the AI: how the character is listed in this app'
    identity_classes = 'profile-identity card-identity'  # (its card's preview beside the fields: wider)
    name_hint = 'Sent to the AI: the character\'s name in the chat. {{char}} stands for it.'
    lore_books_caption = ('Background the AI gets only when it matters: an entry is sent when one of its keywords '
                          'comes up in a chat with this character (or every time, for entries set so).')
    lore_books_short = 'Background the AI gets when it matters'
    lore_books_audience = 'ai'
    foldable = True
    import_max_size = IMPORT_MAX_BYTES  # (cards from other apps can be big: cards.py)
    open_imported = True  # (a card imported from a file, with Import: its editor opens. Not one downloaded.)
    fold_default = {'description', 'scenario', 'first-messages'}

    def __init__(self, store: CharacterStore, lore_books: JsonStore[LoreBook],
                 conversations: ConversationStore, personas: ProfileSection[Persona], *,
                 sharing: SharingSection | None = None) -> None:
        super().__init__(
            store, lore_books, title='Characters', noun='character', path='/characters', create=new_character,
            title_placeholder='e.g. Seraphina, forest guardian',
            empty_text='A character is who you chat with: a name, a picture, a summary and a description for '
                       'you, a scenario telling the AI who they are and what the story is, and how the chat opens.',
            conversations=conversations, conversation_field='character',
            import_file=self.import_upload, import_accept='.png,.json,.charx,image/png,application/json',
            export_file=self.export_card, edit_suffix='/edit',
        )
        self.conversations: ConversationStore = conversations
        self.personas = personas
        self.sharing = sharing  # publishing them as shared cards (None, or its .sharing None: not here)
        self.chat_choices: ChatChoices | None = None  # the connections and prompts (build_root's; None: no panel)
        # A character's conversations, listed on its page (conversations_page.py's character_list; build_root's)
        self.conversation_list: Callable[[Character], Any] | None = None
        self.folders = FolderStore(store.folder.parent, 'characters', exists=store.exists)
        self._counts: Counter[str] = Counter()
        # On each page open on an editor: what redraws its first messages and its example dialogues
        self._redraws: weakref.WeakKeyDictionary[Client, dict[str, Callable[[], None]]] = weakref.WeakKeyDictionary()

    # -- importing a character card --------------------------------------------------------

    def import_card(self, file_name: str, content: bytes, *,
                    languages: Iterable[str] | None = None) -> tuple[Character, str]:
        """A SillyTavern-style character card (PNG, JSON or CharX; V1 to V3), saved as a new character.
        `languages`: the user's, best first (the browser's if not given)."""
        card = read_card(file_name, content, languages=browser_languages() if languages is None else list(languages))
        return self._imported(card)

    async def import_upload(self, file_name: str, content: bytes) -> tuple[Character, str]:
        """Import (the button): a card of up to IMPORT_MAX_BYTES (cards from other apps can carry a lot), read and
        its pictures stored in a worker thread, so that the app goes on meanwhile; then saved, as import_card."""
        languages = browser_languages()

        def prepare() -> Card:
            card = read_card(file_name, content, languages=languages, limit=IMPORT_MAX_BYTES)
            store_pictures(card, self.store)
            return card

        return self._imported(await asyncio.to_thread(prepare))

    def _imported(self, card: Card) -> tuple[Character, str]:
        """The card saved (save_card), and what to say about it."""
        imported = save_card(card, self.store, self.lore_books)
        imported.character.reformat_offer = True  # (its editor offers to reformat its texts: _reformat_offer)
        self.store.save(imported.character)
        said = f'Imported "{imported.character.title}" ({card.version} card)'
        if imported.book is not None:
            said += (f', linked to your lorebook "{imported.book.name}", which has the same entries'
                     if imported.book_reused else f', with its lorebook "{imported.book.name}"')
        return imported.character, said + '.'

    def export_card(self, character: Character) -> tuple[bytes, str, str]:
        """The character as a V2 character card in a PNG, with their picture, lorebooks, and their description's
        and greetings' pictures written into it (see cards.py)."""
        content = card_png(self._card(character), self._picture(character), initials=initials(character.title))
        return content, f'{safe_file_name(character.title)}.png', 'image/png'

    def card_size(self, character: Character) -> int:
        """The size of the card file Export (and publishing) makes, in bytes, without making it (its description's
        pictures aren't even read: their files' sizes are enough)."""
        def size(name: str) -> int | None:
            path = self.store.images.path(name)
            try:
                return path.stat().st_size if path is not None else None
            except OSError:
                return None
        return card_png_size(self._card(character, inlined=False), self._picture(character),
                             initials=initials(character.title),
                             growth=sum(inlining_growth(text.strip(), size)
                                        for text in (character.description, *character.first_messages)))

    def _card(self, character: Character, *, inlined: bool = True) -> dict:
        books = [book for ref in character.lorebooks if (book := self._lore_book(ref.id)) is not None]
        return card_data(character, books, pictures=(lambda text: with_inlined_pictures(text, self._picture_file))
                         if inlined else None)

    def _picture(self, character: Character) -> bytes | None:
        whole = character.image_full or character.image  # the whole picture, not the framed square
        return self._picture_file(whole) if whole else None

    def _picture_file(self, name: str) -> bytes | None:
        path = self.store.images.path(name)
        try:
            return path.read_bytes() if path is not None else None
        except OSError:
            return None

    # -- publishing it as a shared card -----------------------------------------------------

    def item_menu(self, character: Character) -> MenuItems:
        if self.sharing is None or self.sharing.sharing is None:
            return ()
        return [('Publish', lambda: self.publish(character), False)]

    def import_shared(self, file_name: str, content: bytes, languages: Iterable[str],
                      replace: str = '') -> tuple[str, str, str]:
        """A shared card downloaded (publishing/sharing.py's importer): added as a new character, like Import; or
        (`replace`: a character's id, one downloaded from that card before) its new version, in that character's
        place (_replaced()). Its card's fingerprint then, to tell whether it's edited since."""
        old = self._existing(replace) if replace else None
        if old is not None:
            said = self._replaced(old, read_card(file_name, content, languages=list(languages)))
            return old.id, said, self.card_fingerprint(old)
        character, said = self.import_card(file_name, content, languages=languages)
        if replace:
            said += ' (the character it was to replace is gone: it\'s a new one)'
        return character.id, said, self.card_fingerprint(character)

    def _existing(self, character_id: str) -> Character | None:
        try:
            return self.store.get(character_id) if self.store.exists(character_id) else None
        except ValueError:  # (a damaged file: not replaced)
            return None

    # What a card's new version replaces in the character it was downloaded as: all the card holds
    REPLACED = ('title', 'name', 'summary', 'description', 'scenario', 'first_messages', 'example_dialogues', 'tags',
                'tracked', 'image', 'image_full', 'image_frame', 'shared_uuid')

    def _replaced(self, character: Character, card: Card) -> str:
        """A card's new version, in the character it was downloaded as: what the card holds (REPLACED) replaced;
        kept, what's this computer's: its id (its conversations, its folder), its connection and prompt, the
        lorebooks you linked. The card's lorebook: linked in place of its previous version's (one of the same
        name: also named "Name (title)" when added), which stays in Lorebooks. What to say about it."""
        store_pictures(card, self.store)
        before = set(character.pictures())
        new = card.character
        for field in self.REPLACED:
            setattr(character, field, getattr(new, field))
        character.reformatted, character.reformat_offer = [], True  # (new texts: reformatting offered again)
        said = f'Replaced "{character.title}" by its new version ({card.version} card)'
        if card.book is not None:
            name = card.book.name
            book, reused = store_book(card.book, character.title, self.lore_books)
            previous = next((ref for ref in character.lorebooks if ref.id != book.id and (
                (current := self._lore_book(ref.id)) is not None and
                (current.name == name or current.name.startswith(f'{name} (')))), None)
            if previous is not None:
                character.replace_lorebook(previous.id, book.id, book.name)
                said += f', its lorebook "{book.name}" in place of "{previous.name}" (still in your Lorebooks)'
            elif any(ref.id == book.id for ref in character.lorebooks):
                said += f', with its lorebook "{book.name}" as it was'
            else:
                character.add_lorebook(book.id, book.name)
                said += f', with its lorebook "{book.name}"' + (' (one you had)' if reused else '')
        self.store.save(character)
        for picture in before - set(character.pictures()):  # (the previous version's, if nothing else uses them)
            self.store.release_image(picture)
        return said + '.'

    async def publish(self, character: Character) -> None:
        """The card file is the one Export makes (with the card's UUID in it); the character is saved with that
        UUID when it's first published."""
        await self.sharing.publish_dialog(character, lambda c: self.export_card(c)[0], self.store.save,
                                          fingerprint=self.card_fingerprint,
                                          framed=lambda c: self._picture_file(c.image) if c.image else None)

    def card_fingerprint(self, character: Character) -> str:
        """What its card holds, as a fingerprint: the card's data (its lorebooks in it) and its picture (by
        its file's name, made from its content). Kept when it's published (sharing_page.py), to tell whether
        it changed since: unlike the card's file, it doesn't change when the app's libraries draw or compress
        the PNG differently."""
        books = [book for ref in character.lorebooks if (book := self._lore_book(ref.id)) is not None]
        whole = character.image_full or character.image
        held = {'card': card_data(character, books), 'picture': whole or '',
                'initials': '' if whole else initials(character.title)}
        return hashlib.sha256(json.dumps(held, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()

    def _lore_book(self, book_id: str) -> LoreBook | None:
        try:
            return self.lore_books.get(book_id)
        except ValueError:  # a damaged file: left out
            return None

    # -- the grid ------------------------------------------------------------------------

    def prepare_cards(self) -> None:
        self._counts = self.conversations.count_by('character')

    def card(self, character: Character) -> Row:
        row = super().card(character)
        count = self._counts.get(character.id, 0)
        row.subtitle = ''
        if count:  # (at the bottom, small, beside New chat: the line under the title left to the summary)
            row.count = Link(str(count), icon='forum', marker='conversations-link', hint=plural(count, 'conversation'),
                             handler=lambda: ui.navigate.to(f'/conversations?character={character.id}'))
        row.body = card_line(character.summary)  # (its first line: the rest on its page)
        row.golden = True  # (all as high: the summary cut where the card ends)
        row.button = Link('New chat', icon='add_comment', marker='new-chat', icon_only=True,
                          handler=lambda: self.new_chat(character))
        return row

    async def new_chat(self, character: Character) -> None:
        """Ask which persona to play, then what the chat uses (connection, prompt, modules: chat_settings.py), then
        start the conversation and open it."""
        choice = await choose_persona(self.personas, title=f'New chat with {character.title}')
        if choice == 'create':
            ui.navigate.to('/personas')
        elif isinstance(choice, Persona):
            conversation = self.conversations.new(character, choice)
            if self.chat_choices is not None and not await new_chat_settings(  # (its connection, prompt, modules)
                    conversation, choices=self.chat_choices, character=character):
                return
            self.conversations.save(conversation)
            ui.navigate.to(f'/conversations/{conversation.id}')

    # -- the editor ----------------------------------------------------------------------

    def search_text(self, character: Character) -> str:
        return ' '.join((character.title, character.name, character.summary, *character.tags))

    # -- its page: to look at it ------------------------------------------------------------------------------

    def view_page(self, item_id: str, chat: str = '', back: str = '') -> None:
        """The character as it is, nothing to edit: Edit, in the top bar, opens its editor. `chat`, `back`: opened
        from a conversation (its ⋮ menu, or the character's picture), or from the Conversations page (a picture
        there): the back arrow goes back there (came_from)."""
        try:
            character = self.store.get(item_id)
        except ValueError:
            character = None
        if character is None:
            not_found('Character', self.collection.path)
            return

        where, also = self.came_from(chat, back)  # (`also`: the editor's back comes here, still from there)

        def edit_button() -> None:
            ui.button('Edit', icon='edit',
                      on_click=lambda: ui.navigate.to(self.collection.edit_path(character) + also)) \
                .props('aria-label="Edit"').mark('edit-character')

        page_bar(character.title or 'Untitled', back=where or self.collection.path, actions=edit_button)
        self._shared_note(character)

        with ui.element('div').classes('panel character-identity').mark('character-identity'):
            with ui.element('div').classes('character-picture'):
                if character.image:
                    ui.image(self.image_url(character.image)) \
                        .props(f'ratio=1 fit=cover alt="Picture of {character.title.replace(chr(34), "")}"') \
                        .classes('w-full h-full')
                else:
                    ui.label(initials(character.title)).classes('grid-card-initials')
            with ui.column().classes('gap-2 min-w-0'):
                ui.label(character.title or 'Untitled').classes('character-title').mark('character-title')
                if character.tags:
                    with ui.row().classes('gap-1').mark('character-tags'):
                        for tag in character.tags:
                            ui.label(tag).classes('tag-chip')
                if character.summary.strip():
                    ui.label(character.summary.strip()).classes('character-summary').mark('character-summary')
                else:
                    ui.label('No summary yet.').classes('muted')

        with panel('Description'):
            if character.description.strip():
                self._description_view(character.description).mark('character-description')
            else:
                ui.label('No description yet.').classes('muted').mark('no-description')

        with ui.row().classes('w-full items-center justify-between no-wrap mt-2'):
            ui.label('Conversations').classes('section-title')
            ui.button('New chat', icon='add_comment', on_click=lambda: self.new_chat(character)) \
                .props('outline').mark('new-chat')
        if self.conversation_list is not None:
            self.conversation_list(character)

    def _shared_note(self, character: Character) -> None:
        """From a shared card, or published as one? Said once the database answered (withdrawn since, a newer
        version, changed since...): sharing_page.py."""
        if self.sharing is not None and self.sharing.sharing is not None:
            with ui.column().classes('w-full gap-2'):
                ui.timer(0.01, lambda: self.sharing.character_note(
                    character, fingerprint=self.card_fingerprint, export=lambda c: self.export_card(c)[0],
                    publish=lambda: self.publish(character)), once=True)

    def _description_view(self, text: str) -> MarkdownView:
        """A description as it shows: its Markdown and basic HTML, its own pictures (see safe_html.py)."""
        return MarkdownView(with_picture_urls(text, self._picture_url), extras=DESCRIPTION_MARKDOWN,
                            clean=self._description_html) \
            .classes('description-view w-full').on('click', js_handler=NEW_TAB)

    # -- its editor --------------------------------------------------------------------------------------

    def intro(self, character: Character) -> None:
        audience_legend('Name, Scenario, First messages, Example dialogues, Tracked about {{user}}, Lorebooks',
                        'Title, Picture, Tags, Summary, Description')
        self._size_warning(character)
        self._shared_note(character)
        self._redraws[ui.context.client] = {}  # (filled by the sections below: _reformat_row)
        self._reformat_offer(character)

    # -- reformatting its first messages and example dialogues (reformat.py, reformat_view.py) ------------

    def _reformat_offer(self, character: Character) -> None:
        """Imported from a card: an offer to reformat its texts to your message format, if they need it (until it's
        done or declined)."""
        if not character.reformat_offer or self.chat_choices is None:
            return
        settings = self.chat_choices.settings()
        need = [k for k in KINDS if to_reformat(getattr(character, k), settings)]
        if not need:
            character.reformat_offer = False
            self.store.save(character)
            return

        def done() -> None:
            character.reformat_offer = False
            self.store.save(character)
            box.delete()

        def start() -> None:
            redraws = self._redraws.get(ui.context.client, {})
            review(character, need, choices=self.chat_choices,
                   on_apply=lambda kinds: [redraws[k]() for k in kinds if k in redraws])
            done()  # (last: the notice goes, with the button that was clicked)

        what = ' and '.join({'first_messages': 'first messages', 'example_dialogues': 'example dialogues'}[k]
                            for k in need)
        said = f'Some of its {what} don\'t follow your message format' if default_rules(settings) else \
            f'Its {what} may not follow your message format'
        with ui.column().classes('panel gap-2').mark('reformat-offer') as box:
            ui.label(f'{said} (Settings › Message format). Reformat them? Only the marks change, and you see each '
                     'one before it\'s applied.').classes('text-sm')
            with ui.row().classes('gap-2'):
                ui.button('Reformat them', icon='auto_fix_high', on_click=start).props('unelevated') \
                    .mark('reformat-offer-yes')
                ui.button('Not now', on_click=done).props('flat').mark('reformat-offer-no')

    def _reformat_row(self, character: Character, kind: Kind, redraw: Callable[[], None]) -> None:
        """Below a list: Reformat (to your message format), and Undo once it was."""
        if self.chat_choices is None:
            return
        self._redraws.setdefault(ui.context.client, {})[kind] = lambda: (redraw(), row.refresh())

        def start() -> None:
            review(character, [kind], choices=self.chat_choices, on_apply=lambda _: (redraw(), row.refresh()))

        def take_back() -> None:
            back, left = undo(character, kind)
            redraw()
            row.refresh()
            said = f'{plural(back, "text")} put back as before.' if back else 'Nothing to put back.'
            if left:
                said += f' {plural(left, "text")} changed since, left as {"it is" if left == 1 else "they are"}.'
            ui.notify(said, type='positive' if back else 'info')

        @ui.refreshable
        def row() -> None:
            with ui.row().classes('w-full items-center gap-2'):
                ui.button('Reformat', icon='auto_fix_high', on_click=start).props('outline') \
                    .tooltip('Rewrite them to follow your message format (Settings › Message format)') \
                    .mark(f'reformat-{kind}')
                if any(r.field == kind for r in character.reformatted):
                    ui.button('Undo reformatting', icon='undo', on_click=take_back).props('flat') \
                        .mark(f'reformat-undo-{kind}')

        row()

    def identity_side(self, character: Character) -> Callable[[], None]:
        """Its card as it shows: on the Characters page, or in a catalog (as others see it, when sharing can run
        here): a toggle, kept on this device. Drawn by the pages' own code, as wide as the cards are on those
        pages on this screen (theme.py; in the folders' padding, if there are folders), nothing in it clickable
        (inert); again as the fields
        change (once they've been still a moment) or the picture does. Under it, the picture's buttons."""
        sharing = self.sharing if self.sharing is not None and self.sharing.sharing is not None else None
        views = {'list': 'Characters page', **({'catalog': 'Catalog'} if sharing is not None else {})}
        chosen = Chosen('rp_card_preview', tuple(views))
        view = chosen.get() if chosen.get() in views else 'list'
        if len(views) > 1:
            toggle = ui.toggle(views, value=view, on_change=lambda e: (chosen.set(e.value), preview.refresh())) \
                .props('no-caps dense unelevated').classes('view-toggle').mark('card-preview-view')

        @ui.refreshable
        def preview() -> None:
            shown = toggle.value if len(views) > 1 else 'list'
            inset = ' inset' if shown == 'list' and self.folders.list() else ''  # (as the Characters page's cards)
            with ui.element('div').classes(f'card-preview {shown}{inset}').props('inert') \
                    .mark(f'card-preview-{shown}'):
                if shown == 'catalog':
                    character_card(
                        key='preview', title=character.title or 'Untitled',
                        picture=self.image_url(character.image) if self.store.images.path(character.image) else '',
                        summary=character.summary, tags=normalize_tags(character.tags), state=NOT_ADDED,
                        actions=TagActions(search=lambda _: None, block=lambda _: None), on_open=lambda: None,
                        creator=(sharing.creator_name() or 'Your creator name', lambda: None))
                else:
                    self._counts = self.conversations.count_by('character')
                    render_card(character, self.card(character), key='preview',
                                actions=[Action('Edit', lambda _: None)])

        preview()
        self._picture_editor(character, shown=False, after=lambda: preview.refresh())
        quiet = {'changed': 0.0}  # (when a field last changed: drawn again once they've been still 0.4 s)

        def redraw() -> None:
            if quiet['changed'] and time.monotonic() - quiet['changed'] >= 0.4:
                quiet['changed'] = 0.0
                preview.refresh()
        ui.timer(0.2, redraw)
        return lambda: quiet.update(changed=time.monotonic())

    def identity_fields(self, character: Character, form: Form) -> None:
        def put(values: list[str] | None) -> None:
            character.tags = merged_values([], values or [], ',')  # ("fantasy, elf": two, whichever event first)

        self._summary_editor(character, form)
        local = self.sharing.local_tags if self.sharing is not None else None
        field = TagsField('Tags', character.tags, local=local, marker='character-tags',
                          hint=f'Not sent to the AI (they go in its card, though): Enter after each, or commas '
                               f'between them. {MAX_CARD_TAGS} at most, e.g. fantasy, romance, slow-burn.')
        form.bind(field.chips, get=lambda: list(character.tags), set=put)

    def panels(self, character: Character, form: Form) -> None:
        with self.part('description', 'Description', short='As long as you like, with formatting and pictures',
                       audience='you',
                       about='All you want to say about the character, for people: their story, art, tips for '
                             'playing them, links. It goes in their card, as its creator\'s notes. The AI never '
                             'sees it.'):
            self._description_editor(character, form)

        with self.part('scenario', 'Scenario', short='Who they are, and what the story is', audience='ai',
                       about='Everything the AI knows about the character and the story: who {{char}} is (looks, '
                             'personality, way of speaking, past), and the situation the chat starts in (where, '
                             'when, what is going on). The AI reads it before every reply. '
                             f'{MACROS_HINT}'):
            form.long_text(character, 'scenario', 'Scenario', min_height='12rem',
                           placeholder='e.g. {{char}} is the guardian of the Eldwood, kind but wary of strangers. '
                                       'She speaks softly, in short sentences.\n\n{{user}} wakes up wounded in her '
                                       'glade, with no memory of how they got there.')

        with self.part('first-messages', 'First messages', short='How {{char}} opens a chat', audience='ai',
                       about='How {{char}} opens a chat: the first message, written as the character. It '
                             'becomes part of the chat, which the AI reads like the rest. With several, '
                             'you can switch between them at the start of a chat. Pictures in them (from a card) '
                             f'show in the chat, but are only for you: the AI never gets them. {MACROS_HINT}'):
            redraw = self._text_list(character, form, 'first_messages', item='Message', marker='message', minimum=1,
                                     placeholder='*She looks up as you step into the glade.* ...',
                                     add_label='Add a first message', preview=self._greeting_shown)
            self._reformat_row(character, 'first_messages', redraw)

        with self.part('example-dialogues', 'Example dialogues', short='How {{char}} speaks and acts',
                       audience='ai',
                       about='Short exchanges showing how {{char}} speaks and acts, written as lines like '
                             '"{{user}}: …" and "{{char}}: …". The AI picks up their style, and knows they '
                             'aren\'t part of the story. By default, they\'re sent while the whole chat fits; as '
                             'it grows, they make room for it, the last ones first (Settings › Chat).'):
            redraw = self._text_list(character, form, 'example_dialogues', item='Example', marker='example',
                                     minimum=0,
                                     placeholder='{{user}}: Who are you?\n{{char}}: *She tilts her head.* "The one who '
                                                 'keeps this forest safe. And you are bleeding on my moss."',
                                     add_label='Add an example dialogue', min_height='5rem')
            self._reformat_row(character, 'example_dialogues', redraw)

        with self.part('tracked', 'Tracked about {{user}}', short=TRACKED_SHORT, audience='ai', about=TRACKED_ABOUT):
            tracked_editor(character, form)

    def last_panels(self, character: Character, form: Form) -> None:
        if self.chat_choices is None:
            return
        with self.part('model-and-prompt', 'Model and prompt', short='The connection and prompt its chats use',
                       about='The connection (the AI model) and the prompt chats with this character use. By '
                             'default, those of Settings › Chat. A chat can still have its own (its ⋮ menu › '
                             'Settings).'):
            character_panel(character, form, self.chat_choices)

    # -- the summary, the description --------------------------------------------------------------------

    def _summary_editor(self, character: Character, form: Form) -> None:
        def stats(text: str) -> str:
            return f'{len(text):,} characters · {utf8_size(text) / 1024:.1f} of {MAX_SUMMARY_BYTES // 1024} KB'

        def put(value: str | None) -> None:
            if utf8_size(value or '') > MAX_SUMMARY_BYTES:
                raise ValueError(SUMMARY_TOO_LONG)
            character.summary = value or ''

        field = form.bind(ui.textarea('Summary', placeholder='e.g. A centuries-old guardian who protects travellers '
                                                             'lost in her forest.'), get=lambda: character.summary,
                          set=put)
        field.props(f'autogrow maxlength={MAX_SUMMARY_BYTES} '  # (a long one scrolls: Identity stays short)
                    f'input-style="min-height: 4rem; max-height: 12rem; overflow-y: auto"').mark('summary')
        if utf8_size(character.summary) > MAX_SUMMARY_BYTES:  # (from before: said until it's shortened)
            field.error = SUMMARY_TOO_LONG
        field.props['hint'] = ('Not sent to the AI: what the character is about. Its first line shows on its card '
                               '(here, and in your catalog if you publish it); the rest only on its page. Plain '
                               'text: formatting and pictures go in the Description.')
        count = ui.label(stats(character.summary)).classes('muted text-xs').mark('summary-stats')
        field.on_value_change(lambda e: count.set_text(stats(e.value or '')))

    def _description_editor(self, character: Character, form: Form) -> None:
        caret: list[int | None] = [None]  # where the text area was left (a picture goes there)

        def pictures_line(text: str) -> str:
            found = len(pictures_in(text))
            return f'{len(text):,} characters' + (f', {plural(found, "picture")}' if found else '')

        async def add_picture(e: events.UploadEventArguments) -> None:
            try:
                name = await asyncio.to_thread(self.store.images.add, await e.file.read())
            except ValueError as err:
                ui.notify(str(err), type='negative')
                return
            alt = re.sub(r'[\[\]\r\n]+', ' ', Path(e.file.name or '').stem).strip()[:80]
            text = character.description
            at = caret[0] if caret[0] is not None and 0 <= caret[0] <= len(text) else len(text)
            editor.value, caret[0] = inserted(text, at, f'![{alt}](picture:{name})')
            show()
            ui.notify('Picture inserted.', type='positive')

        def show() -> None:
            writing = mode.value == 'write'
            for element in (editor, stats, help_):
                element.set_visibility(writing)
            preview.set_visibility(not writing and bool(character.description.strip()))
            empty.set_visibility(not writing and not character.description.strip())
            if not writing:
                preview.set_content(with_picture_urls(character.description, self._picture_url))

        picker = file_picker(add_picture, accept='image/*').mark('description-upload')
        with ui.row().classes('w-full items-center justify-between gap-2'):
            mode = ui.toggle({'write': 'Write', 'preview': 'Preview'},
                             value='preview' if character.description.strip() else 'write',
                             on_change=show).props('dense no-caps unelevated toggle-color=primary') \
                .mark('description-mode')
            ui.button('Insert a picture', icon='add_photo_alternate').props('outline dense').classes('px-2') \
                .on('click', js_handler=picker.js_open).mark('description-insert-picture')
        editor = form.textarea(character, 'description', 'Description',
                               placeholder='e.g. # Seraphina\n\nThe last guardian of the **Eldwood**...')
        editor.props('input-style="min-height: 12rem"').mark('description')
        editor.on('blur', lambda e: caret.__setitem__(0, e.args if isinstance(e.args, int) else None),
                  js_handler='(e) => emit(e && e.target && typeof e.target.selectionStart === "number" '
                             '? e.target.selectionStart : null)')
        stats = ui.label(pictures_line(character.description)).classes('muted text-sm -mt-2') \
            .mark('description-stats')
        editor.on_value_change(lambda e: stats.set_text(pictures_line(e.value or '')))
        help_ = ui.label('Markdown: **bold**, *italics*, # a heading, - a list, > a quote, [a link](https://…). '
                         'Basic HTML too: <b>, <i>, <u>, <s>, <br>, <sub>, <sup>, <img width="…">. Only its own '
                         'pictures show, those inserted here: pictures from websites never do.') \
            .classes('text-xs muted').mark('description-help')
        preview = self._description_view('').mark('description-preview')
        empty = ui.label('Nothing yet: write it in Write.').classes('muted').mark('description-empty')
        show()

    def _picture_url(self, name: str) -> str | None:
        return self.image_url(name) if self.store.images.path(name) is not None else None

    def _greeting_shown(self, text: str) -> str:
        """A first message as the chat shows it: with its pictures (those whose file is gone left out)."""
        shown = with_picture_urls(text, self._picture_url)
        if 'picture:' in shown:
            shown = PICTURE_SPAN.sub(lambda m: '' if 'picture:' in m.group(0) else m.group(0), shown)
        return shown

    def _description_html(self, html: str) -> str:
        return description_html(html, pictures=self.image_path)

    def _size_warning(self, character: Character) -> None:
        """Said at the top while the card would be too big to be published: checked when the page opens, and
        again a moment after each change (in the background: its pictures are read for it)."""
        with ui.row().classes('size-warning no-wrap').mark('too-big') as box:
            ui.icon('error_outline').classes('size-warning-icon')
            text = ui.label('').classes('min-w-0')
        box.set_visibility(False)
        checked: dict[str, object] = {'as': None, 'busy': False}

        async def check() -> None:
            now = character.model_dump_json()
            if now == checked['as'] or checked['busy']:
                return
            checked['as'], checked['busy'] = now, True
            try:
                size, pictures = await asyncio.to_thread(self._sizes, character)
            except Exception:  # (a damaged lorebook, the disk...: publishing says, if it fails)
                log.exception('The size of %s\'s card can\'t be told', character.id)
                return
            finally:
                checked['busy'] = False
            if box.is_deleted:
                return
            text.text = (f'Too big to be published: its card would be {megabytes(size)}, and a shared card\'s is '
                         f'{megabytes(MAX_FILE_BYTES)} at most. ' +
                         ('Its description\'s pictures take the most room: remove some.' if pictures * 2 > size else
                          'Shorten its texts or its lorebooks.'))
            box.set_visibility(size > MAX_FILE_BYTES)

        ui.timer(2.0, check)

    def _sizes(self, character: Character) -> tuple[int, int]:
        """The card's size, and about how much of it its description's pictures take: in base64 in its JSON, itself
        in base64 in the PNG (16/9 of their files' size)."""
        pictures = 0
        for name in pictures_in(character.description):
            path = self.store.images.path(name)
            pictures += path.stat().st_size * 16 // 9 if path is not None else 0
        return self.card_size(character), pictures

    def _text_list(self, character: Character, form: Form, attr: str, *, item: str, marker: str, minimum: int,
                   placeholder: str, add_label: str, min_height: str = '7rem',
                   preview: Callable[[str], str] | None = None) -> Callable[[], None]:
        """An editable list of texts (first messages, example dialogues): add, move up, delete. Returns what to
        call once they changed elsewhere (saves, and redraws them).

        `item` names one ('Message'), `marker` marks them ('message' -> message-0, delete-message),
        `minimum` is how many must stay. `preview`: each with Write and Preview, as the description, shown as the
        chat shows a message (`preview` gives its Markdown: the first messages', with their pictures); in Preview
        at first if it has pictures.
        """
        modes: dict[int, str] = {}  # (Write or Preview, by text: a new one's in Write; the others' as they open)
        def texts() -> list[str]:
            return getattr(character, attr)

        def put(values: list[str]) -> None:
            setattr(character, attr, values)

        def changed() -> None:
            if form.on_change:
                form.on_change()
            entries.refresh()

        def set_text(index: int, text: str) -> None:
            values = list(texts())
            values[index] = text or ''
            put(values)

        def add() -> None:
            put([*texts(), ''])
            modes[len(texts()) - 1] = 'write'
            changed()

        def move_up(index: int) -> None:
            above, this = mode_of(index - 1), mode_of(index)
            values = list(texts())
            values[index - 1], values[index] = values[index], values[index - 1]
            put(values)
            modes[index - 1], modes[index] = this, above
            changed()

        def mode_of(index: int) -> str:  # (opened in Preview when it has pictures, to see them; else in Write)
            return modes.get(index) or ('preview' if preview and has_pictures(texts()[index]) else 'write')

        async def remove(index: int) -> None:
            if texts()[index].strip() and not await confirm(
                    f'Delete {item.lower()} {index + 1}?', 'Its text will be lost.', 'Delete'):
                return
            put([t for i, t in enumerate(texts()) if i != index])
            shifted = {i - (i > index): m for i, m in modes.items() if i != index}
            modes.clear()
            modes.update(shifted)
            changed()

        def entry(index: int, count: int) -> None:
            with ui.column().classes('w-full gap-1').mark(f'{marker}-{index}'):
                with ui.row().classes('w-full items-center justify-between no-wrap gap-2'):
                    with ui.row().classes('items-center gap-3 no-wrap'):
                        ui.label(f'{item} {index + 1}' if count > 1 else item).classes('text-sm font-medium')
                        if preview:
                            mode = ui.toggle({'write': 'Write', 'preview': 'Preview'}, value=mode_of(index),
                                             on_change=lambda: show()) \
                                .props('dense no-caps unelevated toggle-color=primary').mark(f'{marker}-mode')
                    with ui.row().classes('gap-0 no-wrap'):
                        if index > 0:
                            ui.button(icon='arrow_upward', on_click=lambda: move_up(index)) \
                                .props('flat round dense aria-label="Move up"').tooltip('Move up') \
                                .mark('move-up')
                        if count > minimum:
                            ui.button(icon='delete_outline', on_click=lambda: remove(index)) \
                                .props(f'flat round dense aria-label="Delete {item.lower()}"') \
                                .tooltip(f'Delete {item.lower()}').mark(f'delete-{marker}')
                text = form.bind(ui.textarea(placeholder=placeholder)
                                 .props(f'autogrow outlined input-style="min-height: {min_height}"'),
                                 get=lambda: texts()[index],
                                 set=lambda value: set_text(index, value))
                stats = ui.label(text_stats(texts()[index])).classes('muted text-sm')
                text.on_value_change(lambda e: stats.set_text(text_stats(e.value or '')))
                if not preview:
                    return
                view = MarkdownView('', extras=CHAT_MARKDOWN, clean=message_html) \
                    .classes('chat-text text-preview').mark(f'{marker}-preview')
                empty = ui.label('Nothing yet: write it in Write.').classes('muted').mark(f'{marker}-empty')

                def show() -> None:
                    modes[index] = mode.value
                    writing = mode.value == 'write'
                    written = texts()[index].strip()
                    text.set_visibility(writing)
                    stats.set_visibility(writing)
                    view.set_visibility(not writing and bool(written))
                    empty.set_visibility(not writing and not written)
                    if not writing:
                        view.set_content(preview(texts()[index]))

                show()

        @ui.refreshable
        def entries() -> None:
            count = len(texts())
            for index in range(count):
                entry(index, count)
            ui.button(add_label, icon='add', on_click=add).props('outline').mark(f'add-{marker}')

        entries()
        return changed


def inserted(text: str, at: int, piece: str) -> tuple[str, int]:
    """`piece` put in `text` at `at`, as a paragraph of its own (a blank line before and after it, unless it's at
    the start or the end); the text, and where the piece ends in it."""
    before, after = text[:at], text[at:]
    lead = '' if not before.strip() else '\n' * max(0, 2 - (len(before) - len(before.rstrip('\n'))))
    trail = '' if not after.strip() else '\n' * max(0, 2 - (len(after) - len(after.lstrip('\n'))))
    return f'{before}{lead}{piece}{trail}{after}', len(before) + len(lead) + len(piece)
