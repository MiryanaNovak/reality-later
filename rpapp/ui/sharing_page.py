"""Shared cards: publishers' catalogs (rpapp/publishing/sharing.py, docs/card-catalogs.md), publishing yours, and
Settings › Sharing cards.

    /shared                      publishers: those whose note was found on the relays, and those you follow. Each
                                 one's name, about text, tags, and how many of their cards fit your settings (NSFW,
                                 Languages I read, tags hidden). Searched by name or tag; those you follow apart
    /shared/cards                the cards of those you follow, the newest first: searched, by tag and language;
                                 those new since you last looked, marked
    /shared/publisher/{key}      one publisher: their note at once, then their catalog as it comes (downloaded in
                                 the background); following them, blocking them
    /shared/card/{key}/{uuid}    one card: its picture, description, details. Someone else's: adding it to your
                                 characters (downloading it), a newer version. Yours: how its file is shared,
                                 withdrawing it
    /published                   your catalog: its name and about text, its link (to give out), where its note
                                 arrived; your cards, each one's state

A downloaded card's character says where it came from, on its page (character_note()): a newer version out, or
withdrawn since. One you published says whether it changed since.

Publishing starts from a character's ⋮ menu (publish_dialog(), from characters_page.py): the card's name,
description (the character's summary), tags (the character's), rating, language and picture; then the card file
exported as for Export (with the card's UUID in it: publishing it again makes a new version). The first time, a
wizard comes first: what publishing means (agreed to), the publisher key (made or imported, and backed up),
how files are shared (the port, the router).

Everything shown comes from strangers: it's shown as text, never as HTML; pictures are those of the catalogs,
checked and saved again (sharing.py), served from this computer.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import re
import time
from collections import Counter
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from fastapi import HTTPException
from fastapi.responses import FileResponse
from nicegui import app, ui

from ..cards import SafeguardError, check_shared_card, megabytes, png_text_chunks
from .. import tags as known_tags
from ..publishing import catalog_format as cf
from ..publishing import runtime_problem, sentence
from ..publishing.catalog_format import CardEntry, Rejected
from ..publishing.identity import Identity, IdentityError
from ..publishing.nostr import to_npub
from ..publishing.seeder import DEFAULT_PORT, ROUTER_WAIT, NetworkStatus, TorrentStatus
from ..publishing.sharing import (DEFAULT_RELAYS, RETRY_AFTER, CatalogGet, NoCatalogFound, PublicationDraft, Published,
                                  Sharing, SharingError, torrent_problem)
from ..publishing.store import (CardQuery, CardRow, Delivery, Filters, PublisherQuery, PublisherRow,
                                normalize_relay_url)
from ..settings import MAX_HIDDEN, Settings, SettingsStore
from .form import Form
from .list_view import Link, Row, plural, render_card, render_row
from .tags_field import TagsField
from .widgets import Dialog, browser_languages, confirm, file_picker, not_found, page_bar, panel, time_ago

if TYPE_CHECKING:
    from ..characters import Character, CharacterStore
    from ..publishing.sharing import Fetch
    from ..publishing.store import Source

log = logging.getLogger(__name__)

PAGE = 50
NOTICE_VERSION = 1   # the notice before publishing: raised when it changes in a way that matters (agreed to again)
WIZARD_STEPS = {'notice': 'Before you publish', 'key': 'Your publisher key', 'sharing': 'Sharing its file',
                'card': 'Your card'}
KEY_FILE = 'reality-later-publisher-key.txt'
KEY_PLACE = 'certificates/nostr-key.txt, in the settings folder'
PICTURES_ROUTE = '/shared-pictures/{name}'
_PICTURE_NAME = re.compile(r'[0-9a-f]{64}\.webp')
_SECTIONS: dict[str, SharingSection] = {}   # (the picture route's: the app's one)


def short_key(public_key: str) -> str:
    """A publisher's key, short enough to show next to their name: npub1abcd…wxyz."""
    npub = to_npub(public_key)
    return f'{npub[:10]}…{npub[-4:]}'


def size_text(size: int) -> str:
    return f'{size / 1024 / 1024:.1f} MB' if size >= 1024 * 1024 else f'{max(1, round(size / 1024))} KB'


# A card's language, as the catalog format keeps it: two letters (ISO 639-1). By their English names.
LANGUAGES = {
    'af': 'Afrikaans', 'sq': 'Albanian', 'am': 'Amharic', 'ar': 'Arabic', 'hy': 'Armenian', 'az': 'Azerbaijani',
    'eu': 'Basque', 'be': 'Belarusian', 'bn': 'Bengali', 'bs': 'Bosnian', 'bg': 'Bulgarian', 'my': 'Burmese',
    'ca': 'Catalan', 'zh': 'Chinese', 'hr': 'Croatian', 'cs': 'Czech', 'da': 'Danish', 'nl': 'Dutch',
    'en': 'English', 'eo': 'Esperanto', 'et': 'Estonian', 'tl': 'Filipino (Tagalog)', 'fi': 'Finnish',
    'fr': 'French', 'gl': 'Galician', 'ka': 'Georgian', 'de': 'German', 'el': 'Greek', 'gu': 'Gujarati',
    'ht': 'Haitian Creole', 'ha': 'Hausa', 'he': 'Hebrew', 'hi': 'Hindi', 'hu': 'Hungarian', 'is': 'Icelandic',
    'ig': 'Igbo', 'id': 'Indonesian', 'ga': 'Irish', 'it': 'Italian', 'ja': 'Japanese', 'jv': 'Javanese',
    'kn': 'Kannada', 'kk': 'Kazakh', 'km': 'Khmer', 'ko': 'Korean', 'ku': 'Kurdish', 'ky': 'Kyrgyz', 'lo': 'Lao',
    'la': 'Latin', 'lv': 'Latvian', 'lt': 'Lithuanian', 'lb': 'Luxembourgish', 'mk': 'Macedonian', 'mg': 'Malagasy',
    'ms': 'Malay', 'ml': 'Malayalam', 'mt': 'Maltese', 'mi': 'Maori', 'mr': 'Marathi', 'mn': 'Mongolian',
    'ne': 'Nepali', 'no': 'Norwegian', 'ps': 'Pashto', 'fa': 'Persian', 'pl': 'Polish', 'pt': 'Portuguese',
    'pa': 'Punjabi', 'ro': 'Romanian', 'ru': 'Russian', 'gd': 'Scottish Gaelic', 'sr': 'Serbian', 'sd': 'Sindhi',
    'si': 'Sinhala', 'sk': 'Slovak', 'sl': 'Slovenian', 'so': 'Somali', 'es': 'Spanish', 'su': 'Sundanese',
    'sw': 'Swahili', 'sv': 'Swedish', 'tg': 'Tajik', 'ta': 'Tamil', 'tt': 'Tatar', 'te': 'Telugu', 'th': 'Thai',
    'tr': 'Turkish', 'tk': 'Turkmen', 'uk': 'Ukrainian', 'ur': 'Urdu', 'ug': 'Uyghur', 'uz': 'Uzbek',
    'vi': 'Vietnamese', 'cy': 'Welsh', 'xh': 'Xhosa', 'yi': 'Yiddish', 'yo': 'Yoruba', 'zu': 'Zulu',
}


def language_text(code: str | None) -> str:
    return 'Not said' if not code else LANGUAGES.get(code, code.upper())


def format_text(spec: str) -> str:
    """'chara_card_v2' → 'Character card V2' (another format: as it's written)."""
    return f'Character card {spec[len("chara_card_"):].upper()}' if spec.startswith('chara_card_') else spec


def date_text(seconds: int) -> str:
    """A date and time, on this computer's clock: '6 Nov 2026, 23:55'."""
    when = _when(seconds).astimezone()
    return f'{when.day} {when:%b %Y, %H:%M}'


def _when(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, timezone.utc)


def rejected_text(e: Rejected) -> str:
    """Why a card can't be published, in plain words (the format's rules: docs/card-catalogs.md)."""
    return {
        'card:empty:title': 'Give the card a name.',
        'card:too_long:title': f'The card\'s name is too long: {cf.MAX_TITLE} characters at most.',
        'empty:publisher.name': 'Give your publisher name.',
        'card:empty:published_name': 'Give your publisher name.',
        'too_long:publisher.name': f'Your publisher name is too long: {cf.MAX_NAME} characters at most.',
        'card:too_long:published_name': f'Your publisher name is too long: {cf.MAX_NAME} characters at most.',
        'card:too_long:description': f'The summary is too long: {cf.MAX_DESCRIPTION_BYTES // 1024} KB at most '
                                     f'(about {cf.MAX_DESCRIPTION_BYTES // 1000},000 letters).',
        'too_long:about': f'The text about you is too long: {cf.MAX_ABOUT_BYTES // 1024} KB at most.',
        'card:file_too_big': f'The card\'s file is too big to share: {megabytes(cf.MAX_FILE_BYTES)} at most.',
        'control_character': 'The name or the summary has invisible control characters: remove them.',
        'too_many_cards': f'Your catalog is full: {cf.MAX_CARDS} cards at most. Withdraw one first.',
        'too_large': 'Your catalog would be too big: shorten some summaries.',
    }.get(e.code, f'It can\'t be published ({e}).')


DELIVERY = {  # state: (icon, color, what it means)
    'accepted': ('check_circle', 'positive', 'Arrived'),
    'held': ('pause_circle', 'grey', ('Held: this version of the app only publishes to relays on this computer or '
                                      'its network')),
    'pending': ('schedule', 'warning', 'Not reached yet'),
    'refused': ('block', 'negative', 'Refused'),
}


def thumbnail_url(data: bytes) -> str | None:
    """A picture (a PNG card's own, an upload) as a small WebP data URL of its middle square (as the catalog
    has it), to show it before publishing; None if it isn't a picture this app can read."""
    from PIL import Image, ImageOps, UnidentifiedImageError
    try:
        with Image.open(io.BytesIO(data)) as opened:
            image = cf.square(ImageOps.exif_transpose(opened))
            image.thumbnail((192, 192))
            out = io.BytesIO()
            image.convert('RGBA' if 'A' in image.getbands() else 'RGB').save(out, 'WEBP', quality=80)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError, ValueError):
        return None
    return 'data:image/webp;base64,' + base64.b64encode(out.getvalue()).decode()


def tag_chip(tag: str, *, marker: str) -> ui.chip:
    """A card's tag, leading to the publishers who use it; what it means (if it's one of the app's own) on hover
    or a long press."""
    chip = ui.chip(f'#{tag}', on_click=lambda: ui.navigate.to(f'/shared?tag={tag}')) \
        .props('outline dense clickable').mark(marker)
    if meaning := known_tags.hint(tag):
        chip.tooltip(meaning)
    return chip


def retry_at(d: Delivery) -> float | None:
    """When a delivery that didn't arrive is tried again by itself (Unix seconds); None: it isn't."""
    if not d.may_arrive:
        return None
    return (d.last_attempt_at or 0) + RETRY_AFTER[min(max(d.attempts, 1), len(RETRY_AFTER)) - 1]


def delivery_text(d: Delivery, *, retried: bool = True, now: float | None = None) -> str:
    """What became of a delivery, in words, and when it's tried again by itself if it is."""
    text = DELIVERY.get(d.state, ('', '', d.state))[2]
    if d.message and d.state in ('pending', 'refused'):
        text = f'{text}: {d.message.rstrip(". ")}'
    if retried and (at := retry_at(d)) is not None:
        text += f'. Tried again by itself {_in(at - (time.time() if now is None else now))}.'
    return text


def _in(seconds: float) -> str:
    if seconds < 30:
        return 'in a moment'
    if seconds < 90:
        return 'in a minute'
    if seconds < 3300:
        return f'in {round(seconds / 60)} minutes'
    if seconds < 5400:
        return 'in an hour'
    return f'in {round(seconds / 3600)} hours'


def delivery_summary(deliveries: Iterable[Delivery]) -> str:
    """'arrived on 2 relays, 1 not reached yet (tried again by itself), refused by 1, 6 held'."""
    deliveries = list(deliveries)
    if not deliveries:
        return 'no relay to send it to (Settings › Sharing cards)'
    counts = Counter(d.state for d in deliveries)
    later = sum(d.may_arrive for d in deliveries)
    parts = []
    if counts['accepted']:
        parts.append(f'arrived on {plural(counts["accepted"], "relay")}')
    if later:
        parts.append(f'{plural(later, "relay")} not reached yet (tried again by itself)')
    if refused := counts['pending'] + counts['refused'] - later:
        parts.append(f'refused by {plural(refused, "relay")}')
    if counts['held']:
        parts.append(f'{counts["held"]} held (public relays: this version only publishes to local ones)')
    return ', '.join(parts)


def save_key_file(key: Identity) -> None:
    """The key's backup, as a file the browser saves (its secret half: shown only when asked)."""
    ui.download.content(f'{key.nsec()}\n'.encode('ascii'), KEY_FILE, 'text/plain')


def fetch_text(fetch: Fetch) -> str:
    """How far a card's download is, in words."""
    if fetch.stage == 'looking':
        return 'Looking for people sharing it…' + (f' ({_people(fetch.peers)} found)' if fetch.peers else '')
    if fetch.stage == 'downloading':
        return f'Downloading: {int(fetch.progress * 100)}%' + (f', from {_people(fetch.peers)}' if fetch.peers else '')
    return 'Adding it to your characters…'


def _fetch_key(fetch: Fetch | None) -> tuple | None:
    return (fetch.stage, round(fetch.progress, 2), fetch.peers, fetch.note, fetch.character_id) if fetch else None


def catalog_text(got: CatalogGet | None, *, held: bool) -> tuple[str, str]:
    """How getting a publisher's catalog goes, in words: (icon, text); '' when there's nothing to say."""
    if got is None or got.stage == 'ready':
        return '', ''
    if got.stage == 'failed':
        return 'error_outline', got.error
    if got.stage == 'unavailable':
        return 'cloud_off', ('Nobody sharing a newer version was found: this is the last one here.' if held else
                             got.note or 'Nobody sharing their catalog was found yet.')
    if got.stage == 'downloading':
        return 'downloading', f'Downloading their catalog… {int(got.progress * 100)}%'
    return 'search', 'Looking for a newer version of their catalog…' if held else 'Looking for their catalog…'


def _people(n: int) -> str:
    return '1 person' if n == 1 else f'{n} people'


def network_lines(st: NetworkStatus, *, now: float | None = None) -> list[tuple[str, str, str]]:
    """How others reach this computer, in words: (icon, color, text) lines for Settings › Sharing cards."""
    now = time.time() if now is None else now
    port = st.wanted_port or DEFAULT_PORT
    if not st.started:
        return [('radio_button_unchecked', 'grey', 'Not listening yet: the port opens once there\'s something to '
                                                   'share or to download.')]
    if not st.port:
        return [('error_outline', 'negative', f'Can\'t listen on port {port}: {st.listen_error or "not yet"}. '
                                              f'Another program may use it: choose another one.')]
    lines = [('check_circle', 'positive', f'Listening on port {st.port} (TCP and UDP).'
              + (f' {DEFAULT_PORT} was taken.' if not st.wanted_port and st.port != DEFAULT_PORT else ''))]
    if not st.port_mapping:
        lines.append(('info', 'primary', f'The router isn\'t asked: open port {st.port} (TCP and UDP) in its settings, '
                                         f'to this computer.'))
    elif opened := sorted({(t, p) for t, p, external in st.mapped}):
        externals = sorted({external for _, _, external in st.mapped})
        how = ', '.join(sorted({t for t, _ in opened}))
        on = f'port {externals[0]}' if len(externals) == 1 else 'ports ' + ', '.join(map(str, externals))
        lines.append(('check_circle', 'positive', f'The router opened it ({how}): {on} on the internet side.'))
    elif st.mapping_errors:
        said = '; '.join(f'{t}: {e}' for t, e in st.mapping_errors)
        lines.append(('error_outline', 'negative', f'The router didn\'t open it ({said}). You can open port {st.port} '
                                                   f'(TCP and UDP) in its settings yourself.'))
    elif st.asking_since is not None and now - st.asking_since < ROUTER_WAIT:
        lines.append(('hourglass_empty', 'primary', 'Asking the router to open it…'))
    else:
        lines.append(('help_outline', 'warning', f'No answer from the router: it may not offer UPnP or NAT-PMP, or '
                                                 f'have them off. You can open port {st.port} (TCP and UDP) in its '
                                                 f'settings yourself.'))
    if st.reached_at is not None:
        lines.append(('public', 'positive', f'Reachable from the internet: someone connected from outside '
                                            f'{time_ago(_when(int(st.reached_at)))} ({st.reached_by}).'))
    else:
        lines.append(('help_outline', 'grey', 'Not confirmed yet: nobody from the internet has connected since the '
                                              'app started. That can simply mean nobody wanted your cards yet.'))
    where = f' on {st.external_address}' if st.external_address else ''
    lines.append(('travel_explore', 'grey', f'To check it yourself, while the app shares a card: a port checking '
                                            f'website should find port {st.port} open{where}.'))
    return lines


def sharing_text(status: TorrentStatus | str | None, *, elsewhere: bool = False) -> tuple[str, str]:
    """How a card's file is shared from here: (icon, text); a problem's icon is 'error_outline'. `elsewhere`:
    one of yours published from another computer (its file isn't here)."""
    if isinstance(status, str):
        return 'error_outline', status
    if status is None:
        if elsewhere:
            return 'devices', 'Published from another computer: its file isn\'t here. Those who have it share it.'
        return 'cloud_off', 'Not shared from this computer.'
    if status.state == 'error':
        return 'error_outline', f'Sharing its file failed: {status.error}'
    if status.state != 'seeding':
        return 'hourglass_empty', 'Getting ready to share its file…'
    peers = 'nobody downloading it now' if not status.peers else f'{_people(status.peers)} connected'
    sent = size_text(status.uploaded) if status.uploaded else 'nothing'
    return 'cloud_upload', f'Shared from this computer while the app runs: {peers}, {sent} sent since the app started.'


async def changed_since(character: Character, entry: CardEntry, source: Source | None, *,
                        fingerprint: Callable[[Character], str] | None, export: Callable[[Character], bytes] | None,
                        known: dict[tuple[str, str], bool] | None = None) -> bool | None:
    """Whether the card a character makes now differs from the one published: by the card's fingerprint kept
    when it was published (`source`), or else by the card's file (the one that would be published now, against
    the one that was). None: can't tell. `known`: the answers so far for the files, so that a card isn't drawn
    again as long as the character doesn't change."""
    try:
        if source is not None and fingerprint is not None:
            return fingerprint(character) != source.fingerprint
        if export is None:
            return None
        key = (entry.sha256, fingerprint(character) if fingerprint is not None else character.model_dump_json())
        if known is not None and key in known:
            return known[key]
        content = await asyncio.to_thread(export, character)
    except Exception:  # (a damaged picture...: can't tell)
        log.warning('Can\'t tell whether %s changed since it was published', character.id, exc_info=True)
        return None
    answer = hashlib.sha256(content).hexdigest() != entry.sha256
    if known is not None:
        known[key] = answer
    return answer


def filters_of(settings: Settings) -> Filters:
    """Which cards are shown, as Settings › Sharing cards says."""
    s = settings.sharing
    return Filters(show_nsfw=s.show_nsfw, languages=tuple(s.languages), hidden_tags=tuple(s.hidden_tags),
                   hidden_words=tuple(s.hidden_words))


def _serve_picture(name: str) -> FileResponse:
    section = _SECTIONS.get('app')
    if section is None or section.sharing is None or not _PICTURE_NAME.fullmatch(name):
        raise HTTPException(status_code=404)
    path = section.sharing.picture_path(name.removesuffix('.webp'))
    if path is None:
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type='image/webp',
                        headers={'Cache-Control': 'public, max-age=31536000, immutable'})


class SharingSection:
    def __init__(self, sharing: Sharing | None, settings: SettingsStore, *, problem: str = '') -> None:
        self.sharing = sharing      # None: sharing can't run here, and `problem` says why
        self.settings = settings
        self.problem = problem
        self.characters: CharacterStore | None = None  # where downloaded cards become characters (the app's)
        self.card_fingerprint: Callable[[Character], str] | None = None
        self.card_export: Callable[[Character], bytes] | None = None
        if sharing is not None:
            _SECTIONS['app'] = self
            if not any(getattr(r, 'path', None) == PICTURES_ROUTE for r in app.routes):
                app.add_api_route(PICTURES_ROUTE, _serve_picture, methods=['GET'])

    def _settings(self) -> Settings:
        try:
            return self.settings.load()
        except ValueError:  # (a damaged settings file: the Settings page says so)
            return Settings()

    def filters(self) -> Filters:
        return filters_of(self._settings())

    async def local_tags(self) -> list[tuple[str, int]]:
        """The tags of the catalogs on this computer, with how many cards have each: offered as tags are typed."""
        if self.sharing is None:
            return []
        return await self.sharing.call(self.sharing.store.known_tags)

    def picture_url(self, sha256: str | None) -> str:
        """A card's picture, as the browser gets it ('' while it isn't here: still downloading, or none)."""
        if not sha256 or self.sharing is None or self.sharing.picture_path(sha256) is None:
            return ''
        return f'/shared-pictures/{sha256}.webp'

    def own_key(self) -> str | None:
        return self.sharing.own_key() if self.sharing else None

    # --- publishers -------------------------------------------------------------------------------

    async def list_page(self, q: str = '', tag: str = '', following: str = '') -> None:
        """Publishers, the most recently updated first: their note, or their catalog. ?q= words of their name or
        tags, tag= one tag, following=1: those you follow."""
        page_bar('Shared cards', actions=self._list_actions if self.sharing else None)
        if self.sharing is None:
            self._unavailable()
            return
        sharing = self.sharing
        filters = self.filters()
        rows: list[PublisherRow] = []
        state = {'offset': 0, 'more': False, 'shown': None}

        self._notes_status()
        with ui.column().classes('w-full gap-2'):
            with ui.row().classes('w-full items-center no-wrap gap-2'):
                search = ui.input(placeholder='Search publishers by name or tag', value=q) \
                    .props('clearable outlined dense debounce=300').classes('grow').mark('shared-search')
                with search.add_slot('prepend'):
                    ui.icon('search')
                followed = ui.toggle({'': 'All', '1': 'Following'}, value='1' if following else '') \
                    .props('no-caps dense').mark('shared-following')
            if tag:
                with ui.row().classes('items-center gap-2').mark('shared-tag-filter'):
                    ui.label('With the tag').classes('text-sm muted')
                    ui.chip(f'#{tag}', removable=True,
                            on_value_change=lambda: ui.navigate.to(_address(search.value, '', followed.value))) \
                        .props('dense outline')
            ui.label(_filters_text(filters)).classes('text-sm muted').mark('shared-filters-said')
            with ui.row().classes('gap-2'):
                ui.button('Cards of those you follow', icon='style', on_click=lambda: ui.navigate.to('/shared/cards')) \
                    .props('flat dense no-caps').mark('shared-to-cards')

        def query(offset: int) -> PublisherQuery:
            own = self.own_key()
            return PublisherQuery(filters=filters, text=search.value or '', tag=tag, followed_only=bool(followed.value),
                                  exclude=(own,) if own else (), limit=PAGE + 1, offset=offset)

        @ui.refreshable
        def results() -> None:
            if not rows:
                with ui.column().classes('panel gap-1').mark('shared-empty'):
                    if search.value or tag:
                        ui.label('No publisher matches').classes('panel-title')
                    elif followed.value:
                        ui.label('You follow nobody yet').classes('panel-title')
                        ui.label('Open a publisher, then Follow: their cards come, and stay current.').classes('muted')
                    else:
                        ui.label('No publishers found yet').classes('panel-title')
                        ui.label('Publishers announce their catalogs on the relays (Settings › Sharing cards). Or '
                                 'follow one by their catalog link (the ⋮ menu).').classes('muted')
                return
            with ui.list().props('separator').classes('panel item-list').mark('shared-list'):
                for row in rows:
                    render_row(row, self._publisher_row(row), key=row.publisher,
                               on_open=lambda r: ui.navigate.to(f'/shared/publisher/{r.publisher}'))
            if state['more']:
                ui.button('Show more', on_click=more).props('flat').mark('shared-more')

        async def load(more_: bool = False) -> None:
            state['offset'] = state['offset'] + PAGE if more_ else 0
            found = await sharing.call(sharing.store.publishers, query(state['offset']))
            state['more'] = len(found) > PAGE
            if not more_:
                rows.clear()
            rows.extend(found[:PAGE])
            results.refresh()

        async def more() -> None:
            await load(more_=True)

        async def changed() -> None:
            ui.navigate.history.replace(_address(search.value, tag, followed.value))
            await load()

        found = await sharing.call(sharing.store.publishers, query(0))
        state['more'] = len(found) > PAGE
        rows.extend(found[:PAGE])
        results()
        search.on_value_change(changed)
        followed.on_value_change(changed)

        seen = {'finished': sharing.notes_finished_at, 'states': self._states(rows)}
        if sharing.notes_due():
            sharing.refresh_notes()

        async def watch() -> None:  # (a look at the relays over; catalogs downloading, then here)
            if (sharing.notes_finished_at != seen['finished'] and not sharing.notes_running) or \
                    self._states(rows) != seen['states']:
                seen['finished'] = sharing.notes_finished_at
                await load()
                seen['states'] = self._states(rows)
        ui.timer(1.0, watch)

    def _states(self, rows: list[PublisherRow]) -> tuple:
        return tuple((g.stage, g.publisher) for r in rows if (g := self.sharing.catalog_state(r.publisher)))

    def _publisher_row(self, row: PublisherRow) -> Row:
        held = row.catalog is not None and row.catalog.held
        note = plural(row.shown, 'card') + ('' if held else ' (as their note says)')
        if row.followed:
            note += ' · following'
        if row.new:
            note += f' · {row.new} new'
        if row.tags:
            note += ' · ' + ' '.join(f'#{t}' for t in row.tags[:6])
        got = self.sharing.catalog_state(row.publisher)
        side = {'looking': 'Looking…', 'downloading': 'Downloading…'}.get(got.stage, '') if got else ''
        return Row(title=row.name or short_key(row.publisher), subtitle=' '.join(row.about.split()), note=note,
                   thumb=True, thumb_label=row.name or '?', side=side or (short_key(row.publisher)))

    def _list_actions(self) -> None:
        sharing = self.sharing

        def look() -> None:
            sharing.refresh_notes()
            ui.notify('Looking for publishers…')

        ui.button(icon='refresh', on_click=look).props('flat round aria-label="Look for publishers"') \
            .tooltip('Look for publishers').mark('shared-look').bind_enabled_from(sharing, 'notes_running', lambda r: not r)
        ui.button(icon='add_link', on_click=self.follow_link_dialog) \
            .props('flat round aria-label="Follow by link"').tooltip('Follow a publisher by their link') \
            .mark('shared-follow-link')

    def _notes_status(self) -> None:
        """How far the look at the relays is, or what it found."""
        sharing = self.sharing

        @ui.refreshable
        def status() -> None:
            with ui.row().classes('items-center gap-2 text-sm muted').mark('shared-status'):
                if sharing.notes_running:
                    ui.spinner(size='1.2em')
                    received = sum(sharing.notes_progress.values())
                    ui.label(f'Looking for publishers on the relays… {plural(received, "note")} so far')
                elif sharing.notes_error:
                    ui.icon('error_outline', color='negative')
                    ui.label(f'Looking for publishers failed: {sharing.notes_error}').classes('text-negative')
                elif sharing.notes_finished_at:
                    relays = sharing.store.relays()
                    failed = [r for r in relays if r.read and r.last_error]
                    text = f'Looked {time_ago(_when(int(sharing.notes_finished_at)))}' if relays else \
                        'No relays to look on: add some in Settings › Sharing cards'
                    ui.label(text)
                    if failed:
                        ui.label(f'· {plural(len(failed), "relay")} didn\'t answer (Settings › Sharing cards)') \
                            .classes('text-negative')

        status()
        state = {'key': None}

        def tick() -> None:
            key = (sharing.notes_running, sum(sharing.notes_progress.values()), sharing.notes_finished_at)
            if key != state['key']:
                state['key'] = key
                status.refresh()
        ui.timer(0.5, tick)

    async def follow_link_dialog(self) -> None:
        """Follow a publisher by their catalog link (found elsewhere: a forum, a friend)."""
        sharing = self.sharing
        with ui.context.client.layout, Dialog() as dialog, ui.card().classes('dialog-card').mark('link-dialog'):
            ui.label('Follow a publisher by their link').classes('panel-title')
            ui.label('Paste their catalog link: it starts with magnet:?xs=urn:btpk:. Their cards come once someone '
                     'sharing their catalog is found.').classes('muted')
            field = ui.input('Their catalog link', placeholder='magnet:?xs=urn:btpk:…') \
                .props('outlined autocomplete=off').classes('w-full').mark('link-input')
            with ui.row().classes('w-full justify-end gap-2'):
                ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat')
                ui.button('Follow', on_click=lambda: follow()).mark('link-follow')

        async def follow() -> None:
            try:
                got = await sharing.follow_link(field.value or '')
            except Rejected:
                field.props['error'] = True
                field.props['error-message'] = 'That isn\'t a catalog link: it starts with magnet:?xs=urn:btpk:'
                field.update()
                return
            except SharingError as e:
                field.props['error'] = True
                field.props['error-message'] = str(e)
                field.update()
                return
            dialog.submit(got)

        field.on('keydown.enter', follow)
        got = await dialog
        try:
            dialog.delete()
        except (ValueError, KeyError):
            pass
        if isinstance(got, CatalogGet):
            if got.publisher:
                ui.navigate.to(f'/shared/publisher/{got.publisher}')
            else:
                ui.notify('Following: their cards come once their catalog is found.')

    # --- one publisher ----------------------------------------------------------------------------

    async def publisher_page(self, key: str) -> None:
        """A publisher: what their note says, at once; their catalog as it comes (got in the background, kept 7
        days, or for as long as you follow them); following them, blocking them."""
        if self.sharing is None:
            page_bar('Publisher', back='/shared')
            self._unavailable()
            return
        sharing = self.sharing
        if key == self.own_key():
            ui.navigate.to('/published')
            return
        filters = self.filters()
        if await sharing.call(sharing.store.is_blocked, key):
            page_bar('Blocked publisher', back='/shared')
            with ui.column().classes('panel gap-1').mark('publisher-blocked'):
                ui.label('You blocked this publisher').classes('panel-title')
                ui.label('Unblock them in Settings › Sharing cards to see their cards again.').classes('muted')
            return
        row = await sharing.call(sharing.store.publisher, key, filters)
        if row is None:
            not_found('Publisher', '/shared')
            return
        try:  # (their latest catalog, in the background: shown as it comes)
            await sharing.get_catalog(key)
        except SharingError as e:
            ui.notify(str(e), type='negative')

        async def block() -> None:
            name = row.name or short_key(key)
            if not await confirm(f'Block {name}?', 'Their catalog goes, and they won\'t show again. Characters you '
                                 'got from them stay. You can unblock them in Settings › Sharing cards.', 'Block'):
                return
            await sharing.block(key)
            ui.notify(f'Blocked {name}')
            ui.navigate.to('/shared')

        def copy_link() -> None:
            info = sharing.store.catalog(key)
            if info is None or not info.held:
                ui.notify('Their catalog isn\'t here yet: the link comes with it.')
                return
            link = cf.CatalogLink(info.catalog_key, key, info.infohash, info.name or '').text()
            ui.run_javascript(f'window.rpCopy({json.dumps(link)})')
            ui.notify('Their catalog link is copied')

        page_bar(row.name or short_key(key), subtitle=short_key(key), back='/shared',
                 menu=[('Copy their catalog link', copy_link, False), ('Block this publisher', block, True)])

        with ui.column().classes('panel gap-2').mark('publisher-about'):
            if row.about.strip():
                ui.label(row.about).classes('shared-text').mark('publisher-about-text')
            if row.tags:
                with ui.row().classes('gap-1'):
                    for t in row.tags[:30]:
                        tag_chip(t, marker=f'publisher-tag-{t}')
            if row.note is not None:
                counts = f'{plural(row.note.sfw + row.note.nsfw, "card")} ({row.note.sfw} SFW, {row.note.nsfw} NSFW)'
                if row.note.languages:
                    counts += ' · ' + ', '.join(f'{language_text(c)} {n}' for c, n in row.note.languages[:8])
                ui.label(f'Their note says: {counts}.').classes('text-sm muted').mark('publisher-counts')
            ui.label(to_npub(key)).classes('fingerprint').mark('publisher-npub')

        view: dict = {'key': None}

        @ui.refreshable
        def body() -> None:
            info = sharing.store.catalog(key)
            held = info is not None and info.held
            followed = info is not None and info.followed
            current = sharing.catalog_state(key)
            with ui.row().classes('w-full items-center gap-3').mark('publisher-follow'):
                if followed:
                    ui.button('Following', icon='check', on_click=unfollow).props('outline').mark('publisher-unfollow') \
                        .tooltip('Stop following them')
                else:
                    ui.button('Follow', icon='person_add', on_click=follow).mark('publisher-follow-button')
                icon, text = catalog_text(current, held=held)
                if text:
                    with ui.row().classes('items-center no-wrap gap-2 text-sm').mark('publisher-state'):
                        if current is not None and current.running:
                            ui.spinner(size='1.2em')
                        else:
                            ui.icon(icon, size='1.3em', color='negative' if icon == 'error_outline' else 'primary')
                        ui.label(text).classes('break-words')
            if followed:
                ui.label('Their catalog is kept current, and shared from here in turn (Settings › Sharing cards).') \
                    .classes('text-sm muted')
            elif held:
                ui.label('Kept for 7 days. Follow them to keep it current.').classes('text-sm muted')
            if not held:
                return
            cards = sharing.store.cards(CardQuery(filters=filters, publishers=(key,), limit=500))
            total = len(sharing.store.catalog_cards(key))
            new_since = (info.seen_at or info.followed_at or 0) if followed else None
            if not cards:
                with ui.column().classes('panel gap-1').mark('publisher-no-cards'):
                    ui.label('No card to show' if total else 'No card in their catalog').classes('panel-title')
                    if total:
                        ui.label(f'Their {plural(total, "card")} are hidden by your settings (NSFW, languages, tags: '
                                 f'Settings › Sharing cards).').classes('muted')
            else:
                with ui.element('div').classes('item-grid').mark('publisher-cards'):
                    for c in cards:
                        render_card(c, self._card_row(c, new=new_since is not None and c.added_at > new_since),
                                    key=f'{c.publisher}-{c.entry.uuid}',
                                    on_open=lambda c: ui.navigate.to(f'/shared/card/{c.publisher}/{c.entry.uuid}'))
                if total > len(cards):
                    ui.label(f'{plural(total - len(cards), "more card")} hidden by your settings (NSFW, languages, '
                             f'tags).').classes('text-sm muted').mark('publisher-hidden')

        def look() -> tuple:
            info = sharing.store.catalog(key)
            current = sharing.catalog_state(key)
            pictures = sum(1 for c in sharing.store.catalog_cards(key) if sharing.picture_path(c.picture)) \
                if info and info.held else 0
            return (info.followed if info else None, info.seq if info else None,
                    (current.stage, current.note, round(current.progress, 1)) if current else None, pictures)

        async def follow() -> None:
            try:
                await sharing.follow(key)
            except SharingError as e:
                ui.notify(str(e), type='negative')
                return
            ui.notify(f'Following {row.name or short_key(key)}')
            body.refresh()

        async def unfollow() -> None:
            if not await confirm(f'Stop following {row.name or short_key(key)}?', 'Their catalog goes from this '
                                 'computer, with its pictures, and is no longer shared from here. Characters you got '
                                 'from them stay.', 'Stop following', danger=False):
                return
            await sharing.unfollow(key)
            body.refresh()

        view['key'] = look()
        body()
        if (info := sharing.store.catalog(key)) is not None and info.followed and info.held:
            await sharing.call(sharing.store.set_seen, key)  # (shown as new this time; not the next)

        def tick() -> None:
            now = look()
            if now != view['key']:
                view['key'] = now
                body.refresh()
        ui.timer(0.5, tick)

    def _card_row(self, c: CardRow, *, new: bool = False) -> Row:
        e = c.entry
        nsfw = e.rating == 'nsfw'
        note = ' '.join(f'#{t}' for t in e.tags[:5])
        return Row(title=e.title, subtitle=('NSFW · ' if nsfw else '') + ('New · ' if new else '') + c.publisher_name,
                   note=note, image=self.picture_url(e.picture), body=' '.join(e.description.split())[:300],
                   golden=True)

    # --- the cards of those you follow ------------------------------------------------------------------

    async def cards_page(self, q: str = '', tag: str = '', language: str = '', new: str = '') -> None:
        """The cards of the publishers you follow, the most recently published first: searched by words of their
        names and tags; by tag, by language; those new since you last looked at their publisher."""
        page_bar('Cards of those you follow', back='/shared')
        if self.sharing is None:
            self._unavailable()
            return
        sharing = self.sharing
        filters = self.filters()
        rows: list[CardRow] = []
        state = {'offset': 0, 'more': False}
        present = await sharing.call(sharing.store.card_languages, CardQuery(filters=filters, followed_only=True))
        with ui.column().classes('w-full gap-2'):
            search = ui.input(placeholder='Search cards by name or tag', value=q) \
                .props('clearable outlined dense debounce=300').classes('w-full').mark('cards-search')
            with search.add_slot('prepend'):
                ui.icon('search')
            with ui.row().classes('w-full items-center gap-2'):
                # (the languages of the cards there are, the most cards first)
                languages = {'': 'Any language', **{c: language_text(c) for c in present},
                             **({language: language_text(language)} if language and language not in present else {})}
                chosen_language = ui.select(languages, value=language if language in languages else '') \
                    .props('outlined dense').classes('min-w-40').mark('cards-language')
                chosen_language.set_visibility(len(languages) > 1)
                only_new = ui.switch('New only', value=bool(new)).mark('cards-new')
            if tag:
                with ui.row().classes('items-center gap-2').mark('cards-tag-filter'):
                    ui.label('With the tag').classes('text-sm muted')
                    ui.chip(f'#{tag}', removable=True, on_value_change=lambda: ui.navigate.to(address(''))) \
                        .props('dense outline')
            ui.label(_filters_text(filters)).classes('text-sm muted')

        def address(tag_: str) -> str:
            params = {'q': search.value or '', 'tag': tag_, 'language': chosen_language.value or '',
                      'new': '1' if only_new.value else ''}
            text = urlencode({k: v for k, v in params.items() if v})
            return f'/shared/cards?{text}' if text else '/shared/cards'

        def query(offset: int) -> CardQuery:
            return CardQuery(filters=filters, followed_only=True, text=search.value or '', tags=(tag,) if tag else (),
                             language=chosen_language.value or '', new_only=bool(only_new.value), limit=PAGE + 1,
                             offset=offset)

        @ui.refreshable
        def results() -> None:
            if not rows:
                with ui.column().classes('panel gap-1').mark('cards-empty'):
                    ui.label('No card matches' if search.value or tag or chosen_language.value or only_new.value
                             else 'No cards yet').classes('panel-title')
                    if not (search.value or tag):
                        ui.label('The cards of the publishers you follow show here (Shared cards › a publisher › '
                                 'Follow).').classes('muted')
                return
            with ui.element('div').classes('item-grid').mark('cards-grid'):
                for c in rows:
                    info = sharing.store.catalog(c.publisher)
                    since = (info.seen_at or info.followed_at or 0) if info and info.followed else None
                    render_card(c, self._card_row(c, new=since is not None and c.added_at > since),
                                key=f'{c.publisher}-{c.entry.uuid}',
                                on_open=lambda c: ui.navigate.to(f'/shared/card/{c.publisher}/{c.entry.uuid}'))
            if state['more']:
                ui.button('Show more', on_click=more).props('flat').mark('cards-more')

        async def load(more_: bool = False) -> None:
            state['offset'] = state['offset'] + PAGE if more_ else 0
            found = await sharing.call(sharing.store.cards, query(state['offset']))
            state['more'] = len(found) > PAGE
            if not more_:
                rows.clear()
            rows.extend(found[:PAGE])
            results.refresh()

        async def more() -> None:
            await load(more_=True)

        async def changed() -> None:
            ui.navigate.history.replace(address(tag))
            await load()

        found = await sharing.call(sharing.store.cards, query(0))  # (read first, then drawn at once)
        state['more'] = len(found) > PAGE
        rows.extend(found[:PAGE])
        results()
        for field in (search, chosen_language, only_new):
            field.on_value_change(changed)

    # --- one card ---------------------------------------------------------------------------------

    async def card_page(self, key: str, uuid: str) -> None:
        if self.sharing is None:
            page_bar('Shared card', back='/shared')
            self._unavailable()
            return
        sharing = self.sharing
        mine = key == self.own_key()
        row = await sharing.call(sharing.store.card, key, uuid)
        if row is None:
            back = '/published' if mine else f'/shared/publisher/{key}'
            page_bar('Card not here', back=back)
            with ui.column().classes('panel gap-1').mark('card-gone'):
                ui.label('This card isn\'t in the catalog here').classes('panel-title')
                ui.label('Its publisher may have withdrawn it, or their catalog isn\'t here (open their page to get '
                         'it).').classes('muted')
                ui.link('Their page', back)
            return
        e = row.entry

        async def block() -> None:
            if not await confirm(f'Block {row.publisher_name}?', 'Their catalog goes, and they won\'t show again. '
                                 'Characters you got from them stay.', 'Block'):
                return
            await sharing.block(key)
            ui.navigate.to('/shared')

        if mine:
            page_bar(e.title, subtitle='by you', back='/published')
        else:
            page_bar(e.title, subtitle=f'by {row.publisher_name}', back=f'/shared/publisher/{key}',
                     menu=[('Their page', lambda: ui.navigate.to(f'/shared/publisher/{key}'), False),
                           ('Block this publisher', block, True)])

        with ui.row().classes('w-full items-start gap-4'):
            @ui.refreshable
            def picture() -> None:
                if url := self.picture_url(e.picture):
                    image = ui.element('img').classes('shared-card-picture').mark('card-picture')
                    image._props.update(src=url, alt=e.title)
            picture()
            if e.picture and not self.picture_url(e.picture):  # (still coming: shown once it's here)
                def came() -> None:
                    if self.picture_url(e.picture):
                        waiting.deactivate()
                        picture.refresh()
                waiting = ui.timer(0.5, came)
            with ui.column().classes('grow gap-3 min-w-0'):
                if mine:
                    await self._own_panel(row)
                else:
                    await self._get_panel(row)

        with panel('Description'):
            if e.description.strip():
                ui.label(e.description).classes('shared-text').mark('card-description')
            else:
                ui.label('No description.').classes('muted')
            if e.tags:
                with ui.row().classes('gap-1'):
                    for t in e.tags:
                        tag_chip(t, marker=f'card-tag-{t}')

        with panel('Details'):
            with ui.element('div').classes('field-grid text-sm').mark('card-details'):
                for label, value in (
                        ('Rated', 'NSFW' if e.rating == 'nsfw' else 'SFW'),
                        ('Language', language_text(e.language)),
                        ('Format', format_text(e.spec)),
                        ('File', f'{e.extension.upper()}, {size_text(e.size)}'),
                        ('Published', date_text(e.published_at)),
                ):
                    with ui.column().classes('gap-0'):
                        ui.label(label).classes('muted')
                        ui.label(value)
            if e.published_name != row.publisher_name:
                ui.label(f'Published as "{e.published_name}".').classes('text-sm muted')

    async def _own_panel(self, row: CardRow) -> None:
        """One of yours: how its file is shared from here, the character it was published from, withdrawing it."""
        sharing = self.sharing
        e = row.entry
        elsewhere = await sharing.call(sharing.store.metainfo, e.infohash) is None

        with ui.column().classes('panel gap-2 w-full').mark('own-card'):
            ui.label('In your catalog').classes('panel-title')

            @ui.refreshable
            def shared() -> None:
                icon, text = sharing_text(sharing.sharing_status(e.file_name, e.infohash), elsewhere=elsewhere)
                with ui.row().classes('items-start no-wrap gap-2 text-sm').mark('own-sharing'):
                    ui.icon(icon, size='1.3em', color='negative' if icon == 'error_outline' else 'primary')
                    ui.label(text).classes('text-negative break-words' if icon == 'error_outline' else '')
            shared()
            last = {'text': None}

            def tick() -> None:
                text = sharing_text(sharing.sharing_status(e.file_name, e.infohash), elsewhere=elsewhere)
                if text != last['text']:
                    last['text'] = text
                    shared.refresh()
            ui.timer(3, tick)

            source = await sharing.call(sharing.store.source, e.uuid)
            character = self._character(source.character_id) if source else None
            if character is not None:
                with ui.row().classes('items-center gap-1 text-sm'):
                    ui.label('Published from')
                    ui.link(character.title or 'Untitled', f'/characters/{character.id}').mark('own-character')

            async def withdraw() -> None:
                if not await confirm(f'Withdraw "{e.title}"?', 'Your catalog\'s next version doesn\'t list it: people '
                                     'can no longer download it. Those who have it keep it. Its file is no longer '
                                     'shared from here.', 'Withdraw'):
                    return
                try:
                    await sharing.withdraw([e.uuid])
                except (SharingError, Rejected) as error:
                    ui.notify(str(error), type='negative')
                    return
                ui.notify(f'Withdrew "{e.title}"')
                ui.navigate.to('/published')

            ui.button('Withdraw…', icon='remove_circle_outline', on_click=withdraw) \
                .props('flat dense color=negative').mark('own-withdraw')

    async def _get_panel(self, row: CardRow) -> None:
        """Someone else's card: adding it to your characters (downloading it, in the background), how far that is,
        what became of it; a newer version than the one you have."""
        sharing = self.sharing
        e = row.entry
        place = (row.publisher, e.uuid)
        shown: dict = {'key': None, 'records': ()}

        async def look() -> None:
            shown['records'] = await sharing.call(sharing.store.downloads, publisher=row.publisher, uuid=e.uuid)

        @ui.refreshable
        def body() -> None:
            records = shown['records']
            record = records[0] if records else None
            fetch = sharing.fetches.get(place)
            shown['key'] = _fetch_key(fetch)
            character = self._character(record.character_id) if record else None
            newer = record is not None and all(r.sha256 != e.sha256 for r in records)
            with ui.column().classes('panel gap-2 w-full').mark('card-get'):
                ui.label('In your characters' if record and character else 'Add it to your characters') \
                    .classes('panel-title')
                if fetch is not None and fetch.running:
                    with ui.row().classes('items-center no-wrap gap-2 text-sm').mark('card-fetching'):
                        ui.spinner(size='1.2em')
                        ui.label(fetch_text(fetch))
                    if fetch.note:
                        ui.label(fetch.note).classes('text-sm muted break-words').mark('card-fetch-note')
                    return
                if fetch is not None and fetch.stage == 'failed':
                    with ui.row().classes('items-start no-wrap gap-2 text-sm').mark('card-fetch-failed'):
                        ui.icon('error_outline', size='1.3em', color='negative')
                        ui.label(fetch.error).classes('text-negative break-words')
                if record is not None:
                    with ui.row().classes('items-center gap-1 text-sm').mark('card-yours'):
                        if character is not None:
                            ui.label('Added as')
                            ui.link(character.title or 'Untitled', f'/characters/{character.id}') \
                                .mark('card-character-link')
                            ui.label(f'· {date_text(record.downloaded_at)}').classes('muted')
                        else:
                            ui.label(f'Added on {date_text(record.downloaded_at)}; that character was deleted '
                                     f'since.').classes('muted')
                    if newer:
                        ui.label(f'A newer version is out ({date_text(e.published_at)}).') \
                            .classes('text-weight-medium').mark('card-newer')
                    else:
                        icon, text = sharing_text(sharing.sharing_status(e.file_name, e.infohash))
                        with ui.row().classes('items-start no-wrap gap-2 text-sm').mark('card-sharing'):
                            ui.icon(icon, size='1.3em', color='negative' if icon == 'error_outline' else 'primary')
                            ui.label(text if icon != 'cloud_off' else 'Its file isn\'t shared from this computer '
                                     '(Settings › Sharing cards).').classes('break-words')
                label = 'Download the new version' if newer else 'Add it again' if record else 'Add to my characters'
                ui.button(label, icon='download', on_click=add).props('flat dense' if record and not newer else '') \
                    .mark('card-add')
                if record is None:
                    ui.label('Its file comes from those who share it (BitTorrent), and is checked: it must be the one '
                             'its catalog lists. Then it\'s a new character of yours. Those it comes from see this '
                             'computer\'s internet address.').classes('text-sm muted')
                else:
                    ui.label('Added again, it\'s a new character: the one you have stays as it is.') \
                        .classes('text-sm muted')

        async def add() -> None:
            try:
                sharing.download(row.publisher, e.uuid, languages=browser_languages())
            except SharingError as error:
                ui.notify(str(error), type='negative')
                return
            await look()
            body.refresh()

        await look()
        body()

        async def tick() -> None:
            if _fetch_key(sharing.fetches.get(place)) != shown['key']:
                await look()
                body.refresh()
        ui.timer(0.5, tick)

    def _character(self, character_id: str) -> Character | None:
        if self.characters is None or not character_id:
            return None
        try:
            return self.characters.get(character_id)
        except ValueError:  # (a damaged file)
            return None

    # --- your catalog -----------------------------------------------------------------------------

    async def published_page(self) -> None:
        """Your catalog: its name and about text, its link, where its note arrived; your cards, each one's state."""
        page_bar('Your publications')
        if self.sharing is None:
            self._unavailable()
            return
        sharing = self.sharing
        me, problem = self._key_or_problem()
        moving = (sharing.folder / 'catalog.sqlite3').exists()
        if moving:
            with ui.row().classes('items-center gap-2 text-sm').mark('published-moving'):
                ui.spinner(size='1.2em')
                ui.label('Moving your cards to your catalog (once, from the way this app shared cards before)…')
        if me is None:
            with ui.column().classes('panel gap-1').mark('published-empty'):
                ui.label('Nothing published yet').classes('panel-title')
                ui.label(problem or 'To publish a character as a shared card: open it, then ⋮ › Publish to shared '
                         'cards.').classes('muted break-words')
            return
        info = await sharing.own_catalog()
        if info is None or not info.held:
            with ui.column().classes('panel gap-1').mark('published-empty'):
                ui.label('Nothing published yet').classes('panel-title')
                ui.label('To publish a character as a shared card: open it, then ⋮ › Publish to shared cards.') \
                    .classes('muted')
            if moving:
                ui.timer(2, lambda: ui.navigate.to('/published') if not (sharing.folder / 'catalog.sqlite3').exists()
                         else None)
            return
        await self._catalog_panel(me)
        cards = await sharing.call(sharing.store.catalog_cards, me.public_key)
        if not cards:
            with ui.column().classes('panel gap-1').mark('published-no-cards'):
                ui.label('No card in your catalog').classes('panel-title')
                ui.label('To publish a character: open it, then ⋮ › Publish to shared cards.').classes('muted')
            return
        sources = await self._sources(cards)
        known: dict[tuple[str, str], bool] = {}
        states: dict[str, tuple] = {}

        async def look() -> bool:
            now = {}
            for c in cards:
                level, text = await self._own_state(c)
                changed = await self._changed_character(c, sources, known)
                now[c.uuid] = ('warning' if changed and level == 'ok' else level, text, changed)
            different = now != states
            states.update(now)
            return different

        @ui.refreshable
        def listed() -> None:
            with ui.list().props('separator').classes('panel item-list').mark('published-list'):
                for c in cards:
                    level, state, changed = states[c.uuid]
                    render_row(c, self._own_row(c, level, state, changed=changed), key=c.uuid,
                               on_open=lambda c: ui.navigate.to(f'/shared/card/{me.public_key}/{c.uuid}'))

        await look()
        listed()

        async def tick() -> None:
            if await look():
                listed.refresh()
        ui.timer(5, tick)

    async def _catalog_panel(self, me: Identity) -> None:
        """Your catalog's name, about text and link; when it last changed; its DHT pointer and its note."""
        sharing = self.sharing
        info = await sharing.own_catalog()
        link = await sharing.link()

        async def edit() -> None:
            if await self._profile_dialog(info.name or '', info.about or ''):
                await ui.context.client.sub_pages_router.refresh()

        with ui.column().classes('panel gap-2').mark('published-catalog'):
            with ui.row().classes('w-full items-center no-wrap gap-2'):
                ui.label(info.name or 'Your catalog').classes('panel-title grow').mark('published-name')
                ui.button('Edit', icon='edit', on_click=edit).props('flat dense').mark('published-edit')
            if info.about:
                ui.label(info.about).classes('shared-text').mark('published-about')
            ui.label(f'{plural(len(await sharing.call(sharing.store.catalog_cards, me.public_key)), "card")} · last '
                     f'changed {date_text(info.seq)}').classes('text-sm muted')
            ui.label('Your catalog link').classes('step-title mt-1')
            ui.label('Give it out for people to follow you (a forum, a friend): it doesn\'t change, and always leads to '
                     'your latest catalog.').classes('text-sm muted')
            with ui.row().classes('w-full items-start no-wrap gap-2'):
                ui.input(value=link or '').props('readonly outlined dense').classes('grow').mark('published-link')
                ui.button('Copy', icon='content_copy', on_click=lambda: ui.notify('Your catalog link is copied')) \
                    .props('flat dense').classes('mt-1') \
                    .on('click', js_handler=f'() => window.rpCopy({json.dumps(link or "")})').mark('published-copy-link')

            @ui.refreshable
            async def announced() -> None:
                pointer = await sharing.call(sharing.store.get, 'pointer', {})
                note, deliveries = await sharing.own_note()
                with ui.column().classes('gap-1 text-sm').mark('published-announced'):
                    if pointer.get('at'):
                        nodes = pointer.get('nodes', 0)
                        ui.label(f'In the DHT: {plural(nodes, "node")} took its pointer '
                                 f'{time_ago(_when(pointer["at"]))} (again every hour while the app runs).'
                                 if nodes else f'In the DHT: no node took its pointer yet '
                                 f'({time_ago(_when(pointer["at"]))}); tried again every hour.')
                    if note is not None:
                        ui.label(f'Its note on the relays: {delivery_summary(deliveries)} (sent again every day).')
            await announced()
            ui.timer(10, announced.refresh)

    async def _profile_dialog(self, name: str, about: str) -> bool:
        """Your catalog's name and about text: a new version of it. Whether it was changed."""
        sharing = self.sharing
        with ui.context.client.layout, Dialog() as dialog, ui.card().classes('dialog-card').mark('profile-dialog'):
            ui.label('Your catalog').classes('panel-title')
            name_field = ui.input('Your publisher name', value=name).props(f'outlined maxlength={cf.MAX_NAME}') \
                .classes('w-full').mark('profile-name')
            about_field = ui.textarea('About you', value=about,
                                      placeholder='A few words: what you write, how often...') \
                .props(f'outlined autogrow maxlength={cf.MAX_ABOUT_BYTES}').classes('w-full').mark('profile-about')
            ui.label('Shown with your catalog, before anyone downloads it. Plain text.').classes('text-sm muted -mt-3')
            error = ui.label('').classes('text-negative text-sm').mark('profile-error')
            with ui.row().classes('w-full justify-end gap-2'):
                ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat')
                ui.button('Save', on_click=lambda: save()).mark('profile-save')

        async def save() -> None:
            try:
                await sharing.set_profile((name_field.value or '').strip(), about_field.value or '')
            except Rejected as e:
                error.text = rejected_text(e)
                return
            except SharingError as e:
                error.text = str(e)
                return
            dialog.submit(True)

        done = await dialog
        try:
            dialog.delete()
        except (ValueError, KeyError):
            pass
        return done is True

    async def _own_state(self, c: CardEntry) -> tuple[str, str]:
        """One of yours, in a few words: (level: 'ok', 'warning' or 'problem', text)."""
        sharing = self.sharing
        status = sharing.sharing_status(c.file_name, c.infohash)
        if isinstance(status, str):
            return 'problem', 'Its file is missing or changed'
        if status is None:
            if await sharing.call(sharing.store.metainfo, c.infohash) is None:
                return 'ok', 'Published from another computer'
            return 'warning', 'Its file isn\'t shared from this computer'
        if status.state == 'error':
            return 'problem', 'Sharing its file failed'
        return 'ok', f'Shared, {_people(status.peers)} connected' if status.peers else 'Shared'

    async def _sources(self, cards: Iterable[CardEntry]) -> dict[str, tuple[str, Source | None]]:
        """The character each of your cards stands for here: card UUID → (character id, the record of what it was
        published from, if kept). The character it was published from, if it's still that card; or else one
        that is (its card imported here...)."""
        if self.characters is None:
            return {}
        sharing = self.sharing
        found: dict[str, tuple[str, Source | None]] = {}
        by_uuid: dict[str, str] | None = None
        for c in cards:
            source = await sharing.call(sharing.store.source, c.uuid)
            character = self._character(source.character_id) if source is not None else None
            if character is not None and character.shared_uuid == c.uuid:
                found[c.uuid] = (character.id, source)
                continue
            if by_uuid is None:
                by_uuid = {}
                for other in self.characters.list():
                    if other.shared_uuid:
                        by_uuid.setdefault(other.shared_uuid, other.id)
            if character_id := by_uuid.get(c.uuid):
                found[c.uuid] = (character_id, source)
        return found

    async def _changed_character(self, c: CardEntry, sources: dict[str, tuple[str, Source | None]],
                                 known: dict[tuple[str, str], bool]) -> tuple[str, str] | None:
        found = sources.get(c.uuid)
        if found is None:
            return None
        character_id, source = found
        character = self._character(character_id)
        if character is None or character.shared_uuid != c.uuid:
            return None
        changed = await changed_since(character, c, source, fingerprint=self.card_fingerprint, export=self.card_export,
                                      known=known)
        return (character.id, character.title) if changed else None

    def _own_row(self, c: CardEntry, level: str, state: str, *, changed: tuple[str, str] | None = None) -> Row:
        icon, color = {'ok': ('cloud_done', 'positive'), 'warning': ('warning', 'warning'),
                       'problem': ('error_outline', 'negative')}[level]
        note = f'Published {date_text(c.published_at)}' + (' · NSFW' if c.rating == 'nsfw' else '')
        if c.tags:
            note += ' · ' + ' '.join(f'#{t}' for t in c.tags[:6])
        link = None
        if changed is not None:
            character_id, title = changed
            link = Link(f'{title} changed since: publish it again', icon='edit_note',
                        handler=lambda: ui.navigate.to(f'/characters/{character_id}'),
                        marker=f'published-changed-{c.uuid}')
        return Row(title=c.title, subtitle=state if level != 'problem' else '', link=link, note=note, icon=icon,
                   icon_color=color, warning=state if level == 'problem' else '',
                   icon_tooltip={'ok': 'All is well', 'warning': 'Something to look at', 'problem': 'A problem'}[level],
                   side=size_text(c.size), thumb=True, image=self.picture_url(c.picture))

    # --- on a character's page --------------------------------------------------------------------

    async def _card_tags(self, initial: list[str], texts: Callable[[], tuple[str, str]], *,
                         watch: Iterable[ui.element] = ()) -> TagsField:
        """The tags of a card to publish, asked by category, none required: its gender and POV (the app's own
        tags, a tap each), its franchise (or `original`) and the character's name (typed, the tags of
        the catalogs here offered), the tags its name and summary mention (`texts`, again when those in `watch`
        are left), then all its tags, in the field returned. The rows only add to that field (and take away:
        a tap again), so a card's tags stay one list, as its catalog holds them."""
        known = await self.local_tags()
        initial_keys = {cf.tag_key(t) for t in initial}
        toggles: dict[str, ui.chip] = {}

        def paint(chip: ui.chip) -> None:  # (filled when chosen: Quasar's own outline wins over any style)
            if chip.selected:
                chip.props(remove='outline').props('text-color=white')
            else:
                chip.props(remove='text-color').props('outline')

        async def changed(_: list[str]) -> None:
            for tag, chip in toggles.items():
                if chip.selected != main.has(tag):
                    chip.selected = main.has(tag)
                    paint(chip)
            offered.refresh()

        def toggled(chip: ui.chip, tag: str) -> None:
            paint(chip)
            if chip.selected and not main.has(tag):
                main.add(tag)
            elif not chip.selected and main.has(tag):
                main.remove(tag)

        def toggle(tag: str, label: str, about: str) -> None:
            chip = ui.chip(label, selectable=True, selected=cf.tag_key(tag) in initial_keys,
                           on_selection_change=lambda e, t=tag: toggled(e.sender, t)) \
                .props('dense').classes('tag-toggle').mark(f'publish-tag-{tag}')
            paint(chip)
            if about:
                chip.tooltip(about)
            toggles[tag] = chip

        def adder(label: str, marker: str, hint: str) -> TagsField:
            async def moved(tags: list[str]) -> None:
                if tags:
                    for tag in tags:
                        main.add(tag)
                    field.set_value([])
            field = TagsField(label, local=lambda: known, on_change=moved, marker=marker, hint=hint,
                              taken=lambda: main.value)
            return field

        with ui.column().classes('w-full gap-2 publish-tags').mark('publish-tag-rows'):
            ui.label('Tags').classes('text-sm muted')
            ui.label('They let people find your card, and hide it when it isn\'t for them. None is required: '
                     'add those that fit.').classes('text-sm muted -mt-2')
            for category_id in ('gender', 'pov'):
                category = known_tags.category(category_id)
                with ui.row().classes('w-full items-start no-wrap gap-2').mark(f'publish-tags-{category_id}'):
                    ui.label(category.name).classes('tag-row-name pt-1')
                    with ui.row().classes('gap-1 min-w-0'):
                        for k in category.tags:
                            toggle(k.tag, k.tag, k.hint)
            adder('Franchise', 'publish-franchise', 'Game, show or book it is from (e.g. call-of-duty)')
            with ui.row().classes('w-full items-center gap-2 -mt-1'):
                original = known_tags.known('original')
                toggle('original', 'original', original.hint if original else '')
                ui.label('if it\'s not from any franchise').classes('text-sm muted')
            adder('Character', 'publish-character-name', 'Name of the character (e.g. simon-ghost-riley)')

            @ui.refreshable
            def offered() -> None:
                found = known_tags.in_text(*texts(), local=known, taken=main.value)
                if not found:
                    return
                with ui.row().classes('w-full items-center gap-1').mark('publish-tags-offered'):
                    ui.label('Its name and summary mention:').classes('text-sm muted mr-1')
                    for s in found:
                        chip = ui.chip(s.tag, icon='add', on_click=lambda t=s.tag: main.add(t)) \
                            .props('dense outline clickable').mark(f'publish-offered-{s.tag}')
                        if s.hint:
                            chip.tooltip(s.hint)

            offered_here = ui.element('div').classes('w-full')
            main = TagsField('All its tags', initial, local=lambda: known, on_change=changed, marker='publish-tags',
                             hint=f'Enter after each, or commas between them: {cf.MAX_CARD_TAGS} at most. The '
                                  f'character\'s tags too.')
            with offered_here:
                offered()
        for element in watch:
            element.on('blur', offered.refresh)
        return main

    async def character_note(self, character: Character, *, fingerprint: Callable[[Character], str] | None = None,
                             export: Callable[[Character], bytes] | None = None,
                             publish: Callable[[], object] | None = None) -> None:
        """On a character's page (characters_page.py): the card you published from it, if you did (changed since,
        or not), and the shared card it was downloaded from, if it was (edited since; a newer version out, or
        withdrawn)."""
        if self.sharing is None:
            return
        await self._published_note(character, fingerprint, export, publish)
        await self._downloaded_note(character, fingerprint)

    async def _published_note(self, character: Character, fingerprint: Callable[[Character], str] | None,
                              export: Callable[[Character], bytes] | None,
                              publish: Callable[[], object] | None) -> None:
        sharing = self.sharing
        own = self.own_key()
        if not character.shared_uuid or not own:
            return
        row = await sharing.call(sharing.store.card, own, character.shared_uuid)
        source = await sharing.call(sharing.store.source, character.shared_uuid)
        if row is None:
            if source is not None and source.character_id == character.id:
                with ui.row().classes('items-start no-wrap gap-2 text-sm w-full').mark('character-published'):
                    ui.icon('cloud_off', size='1.3em', color='grey')
                    ui.label('You published it once; it isn\'t in your catalog any more (withdrawn).') \
                        .classes('muted').mark('character-published-withdrawn')
            return
        entry = row.entry
        known: dict[tuple[str, str], bool] = {}

        async def changed() -> bool | None:
            return await changed_since(character, entry, source, fingerprint=fingerprint, export=export, known=known)

        shown = {'changed': await changed(), 'character': character.model_dump_json()}

        @ui.refreshable
        def note() -> None:
            with ui.row().classes('items-start no-wrap gap-2 text-sm w-full').mark('character-published'):
                ui.icon('cloud_upload', size='1.3em', color='primary')
                with ui.column().classes('gap-0 min-w-0'):
                    with ui.row().classes('items-center gap-1'):
                        ui.label('Published by you as').classes('muted')
                        ui.link(f'"{entry.title}"', f'/shared/card/{own}/{entry.uuid}') \
                            .mark('character-published-link')
                        ui.label(f'· {date_text(entry.published_at)}').classes('muted')
                    if shown['changed']:
                        with ui.row().classes('status-line gap-x-2 gap-y-0').mark('character-changed'):
                            ui.label('Changed since: the shared card isn\'t up to date.') \
                                .classes('text-weight-medium')
                            if publish is not None:
                                ui.button('Publish it again', icon='publish', on_click=publish) \
                                    .props('flat dense').mark('character-publish-again')
                    elif shown['changed'] is False:
                        ui.label('The shared card is up to date.').classes('muted status-line') \
                            .mark('character-up-to-date')

        note()

        async def tick() -> None:
            now = character.model_dump_json()
            if now == shown['character']:
                return
            shown['character'] = now
            answer = await changed()
            if answer != shown['changed']:
                shown['changed'] = answer
                note.refresh()
        ui.timer(2, tick)

    async def _downloaded_note(self, character: Character, fingerprint: Callable[[Character], str] | None) -> None:
        sharing = self.sharing
        records = await sharing.call(sharing.store.downloads, character_id=character.id)
        if not records:
            return
        record = records[0]
        row = await sharing.call(sharing.store.card, record.publisher, record.uuid)
        info = await sharing.call(sharing.store.catalog, record.publisher)
        publisher = await sharing.call(sharing.store.publisher, record.publisher)
        name = publisher.name if publisher else short_key(record.publisher)

        def edited() -> bool | None:
            if not record.fingerprint or fingerprint is None:
                return None
            try:
                return fingerprint(character) != record.fingerprint
            except Exception:  # (a damaged lore book...: can't tell)
                log.warning('Can\'t tell whether %s was edited', character.id, exc_info=True)
                return None

        shown = {'edited': edited(), 'character': character.model_dump_json()}

        @ui.refreshable
        def since() -> None:
            when = date_text(record.downloaded_at)
            if shown['edited']:
                ui.label(f'Edited by you since you downloaded it ({when}).').mark('character-edited')
            elif shown['edited'] is False:
                ui.label(f'Not edited since you downloaded it ({when}).').classes('muted').mark('character-not-edited')
            else:
                ui.label(f'Downloaded on {when}.').classes('muted')

        with ui.row().classes('items-start no-wrap gap-2 text-sm w-full').mark('character-shared-from'):
            ui.icon('travel_explore', size='1.3em', color='primary')
            with ui.column().classes('gap-0 min-w-0'):
                with ui.row().classes('items-center gap-1'):
                    ui.label('From a shared card by').classes('muted')
                    ui.link(name, f'/shared/publisher/{record.publisher}').mark('character-shared-publisher')
                since()
                if row is not None and row.entry.sha256 != record.sha256:
                    with ui.row().classes('items-center gap-1').mark('character-shared-newer'):
                        ui.label('A newer version is out:').classes('muted')
                        ui.link(f'see it ({date_text(row.entry.published_at)})',
                                f'/shared/card/{record.publisher}/{record.uuid}')
                elif row is None and info is not None and info.held:
                    ui.label('Its publisher withdrew it: it can no longer be downloaded. You keep this character.') \
                        .classes('text-negative break-words').mark('character-shared-withdrawn')
                elif row is not None:
                    ui.link('See the card', f'/shared/card/{record.publisher}/{record.uuid}') \
                        .mark('character-shared-card')

        if shown['edited'] is None:
            return

        def tick() -> None:
            now = character.model_dump_json()
            if now == shown['character']:
                return
            shown['character'] = now
            answer = edited()
            if answer != shown['edited']:
                shown['edited'] = answer
                since.refresh()
        ui.timer(2, tick)

    def _unavailable(self) -> None:
        with ui.column().classes('panel gap-1').mark('shared-unavailable'):
            ui.label('Sharing cards isn\'t available here').classes('panel-title')
            ui.label(self.problem or sentence(runtime_problem())).classes('muted break-words')

    # --- publishing -------------------------------------------------------------------------------

    def my_key(self) -> Identity | None:
        if self.sharing is None:
            return None
        try:
            return self.sharing.identity()
        except IdentityError:
            return None

    async def publish_dialog(self, character: Character, export: Callable[[Character], bytes],
                             save: Callable[[Character], None], *,
                             fingerprint: Callable[[Character], str] | None = None,
                             framed: Callable[[Character], bytes | None] | None = None) -> Published | None:
        """Publish a character as a shared card in your catalog (from its editor's ⋮ menu): ask how it's shown,
        then publish its card file (`export`) and open its page. `save` saves the character, given its card UUID
        the first time; `fingerprint`, its card's, kept (to tell later whether it changed since); `framed`, its
        picture's square, as it's framed in the app (the catalog's picture, unless another is chosen). What was
        published, or None.

        The first time (until it's been through once: settings.sharing.publishing_accepted), a wizard comes first:
        what publishing means (agreed to), the publisher key (made or imported, and backed up), how files are
        shared (the port, the router). Without a key later on: the key's step again."""
        sharing = self.sharing
        settings = self._settings()
        if problem := torrent_problem():
            ui.notify(f'Cards can\'t be shared from this computer: {problem}.', type='negative', multi_line=True)
            return None
        try:  # (beyond the safeguards others' apps check it against: said now, not after the wizard)
            content = await asyncio.to_thread(export, character)
            await asyncio.to_thread(check_shared_card, 'card.png', content, size_limit=cf.MAX_FILE_BYTES)
        except SafeguardError as e:
            await self._beyond_safeguards(character, content, e)
            return None
        except Exception:  # noqa: BLE001 (can't be told now: publishing says why, if it fails)
            pass
        me, _ = self._key_or_problem()
        if settings.sharing.publishing_accepted < NOTICE_VERSION:
            steps = ['notice', 'key', 'sharing', 'card']
        else:
            steps = ['key', 'card'] if me is None else ['card']
        state: dict = {'step': steps[0], 'made': False, 'picture': None, 'picture_name': ''}
        fields: dict[str, ui.element] = {}

        with ui.context.client.layout, Dialog().props('persistent') as dialog, \
                ui.card().classes('dialog-card publish-card').mark('publish-dialog') as card:
            ui.label(f'Publish "{character.title}" to shared cards').classes('panel-title')

            @ui.refreshable
            async def view() -> None:
                step = state['step']
                if len(steps) > 1:
                    number = steps.index(step) + 1
                    with ui.column().classes('w-full gap-1').mark(f'wizard-{step}'):
                        ui.label(f'Step {number} of {len(steps)}: {WIZARD_STEPS[step]}').classes('text-sm muted')
                        ui.linear_progress(value=number / len(steps), show_value=False, size='4px')
                if step == 'card':
                    await card_step()
                else:
                    {'notice': notice_step, 'key': key_step, 'sharing': sharing_step}[step]()

        def go(step: str) -> None:
            state['step'] = step
            view.refresh()

        def navigation(next_label: str = 'Next', on_next: Callable[[], object] | None = None, *,
                       marker: str = 'wizard-next') -> ui.button | None:
            index = steps.index(state['step'])
            with ui.row().classes('w-full justify-end gap-2'):
                ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat').mark('wizard-cancel')
                if index > 0:
                    ui.button('Back', on_click=lambda: go(steps[index - 1])).props('flat').mark('wizard-back')
                if on_next is None:
                    return None
                return ui.button(next_label, on_click=on_next).mark(marker)

        def notice_step() -> None:
            ui.label('Publishing doesn\'t go through any company: cards go from computer to computer. That doesn\'t '
                     'make you anonymous:')
            with ui.element('ul').classes('wizard-list text-sm'):
                for text in ('Your publisher key ties together every card you publish: they\'re all in your catalog.',
                             'Your internet address (IP) is seen by the relays you publish to, and by everyone who '
                             'downloads your catalog or your cards from this computer.',
                             'What you publish stays public: withdrawing a card stops new downloads, but those who '
                             'have it keep it.'):
                    with ui.element('li'):
                        ui.label(text)
            ui.label('Only publish what you have the right to share: nothing illegal, no one else\'s cards without '
                     'their permission, nothing about real people.').classes('text-weight-bold').mark('wizard-rules')
            navigation('I agree', lambda: go('key'), marker='wizard-agree')

        def key_step() -> None:
            key, problem = self._key_or_problem()
            if problem:
                ui.label(problem).classes('text-sm text-negative break-words').mark('wizard-key-problem')
                ui.label('Restore it from its backup: the text that starts with nsec1.').classes('text-sm muted')
                import_field(replace=True)
                navigation()
                return
            if key is None:
                ui.label('Your publisher key signs your catalog: it\'s how people know your cards are yours, and only '
                         'it can publish new versions of them, or withdraw them. It\'s kept on this computer, and '
                         'never sent anywhere.')
                ui.button('Make my key', icon='key', on_click=make).mark('wizard-make-key')
                ui.label('Or, if you have one already, its backup (it starts with nsec1):').classes('text-sm muted')
                import_field(replace=False)
                navigation()
                return
            ui.label('Your key is made. Its public half, which identifies you:' if state['made'] else
                     'Your publisher key. Its public half, which identifies you:').classes('text-sm muted')
            ui.label(key.npub).classes('fingerprint').mark('wizard-npub')
            ui.label('Back it up now. There\'s no "forgot my key": lost, it can\'t be recovered, and you would be a '
                     'new publisher, unable to update or withdraw the cards you published.') \
                .classes('text-negative text-weight-bold').mark('wizard-backup-warning')
            nsec = key.nsec()
            ui.input('Your secret key', value=nsec, password=True, password_toggle_button=True) \
                .props('readonly outlined autocomplete=off').classes('w-full').mark('wizard-nsec')
            with ui.row().classes('gap-2'):
                ui.button('Copy', icon='content_copy', on_click=lambda: ui.notify('Copied')).props('flat dense') \
                    .on('click', js_handler=f'() => window.rpCopy({json.dumps(nsec)})').mark('wizard-copy')
                ui.button('Save as a file', icon='save_alt', on_click=lambda: save_key_file(key)) \
                    .props('flat dense').mark('wizard-save-file')
            ui.label('Keep it somewhere safe and private, like a password manager: whoever has it can publish as you. '
                     'Backing up the app\'s data folder doesn\'t include it: it\'s kept with the settings '
                     f'({KEY_PLACE}).').classes('text-sm muted')
            saved = ui.checkbox('I\'ve saved my key somewhere safe').mark('wizard-saved')
            proceed = navigation('Next', lambda: go(steps[steps.index('key') + 1]), marker='wizard-key-next')
            proceed.bind_enabled_from(saved, 'value')

        def make() -> None:
            try:
                sharing.create_identity()
            except (IdentityError, OSError) as e:
                ui.notify(f'The key can\'t be made: {e}', type='negative', multi_line=True)
                return
            state['made'] = True
            view.refresh()

        def import_field(*, replace: bool) -> None:
            with ui.row().classes('w-full items-start no-wrap gap-2'):
                field = ui.input('Its backup', placeholder='nsec1…', password=True, password_toggle_button=True) \
                    .props('outlined autocomplete=off').classes('grow').mark('wizard-import-input')

                def bring() -> None:
                    try:
                        sharing.import_identity(field.value or '', replace=replace)
                    except IdentityError as e:
                        field.props['error'] = True
                        field.props['error-message'] = str(e)
                        field.update()
                        return
                    except OSError as e:
                        ui.notify(f'The key can\'t be saved: {e}', type='negative', multi_line=True)
                        return
                    state['made'] = False
                    view.refresh()

                field.on('keydown.enter', bring)
                ui.button('Import', on_click=bring).props('outline').classes('mt-1').mark('wizard-import')

        def sharing_step() -> None:
            ui.label('When you publish, this computer is the first to have your catalog and the card\'s file: others '
                     'download them from here (BitTorrent), then share them in turn. While no computer that has them '
                     'is on, nobody new can get them.')
            ui.label('So they\'re shared while the app runs. For others to reach this computer, its port must be open '
                     'on your router: the app asks the router to open it. Leave it so, unless you\'d rather open it '
                     'yourself.').classes('text-sm muted')
            port = ui.number('Port', value=settings.sharing.port, min=1024, max=65535, precision=0,
                             placeholder=f'Automatic ({DEFAULT_PORT})') \
                .props('outlined clearable stack-label').classes('w-full').mark('wizard-port')
            ui.label(f'TCP and UDP. Empty: {DEFAULT_PORT}, or the next free one.').classes('text-sm muted -mt-3')
            mapping = ui.switch('Ask the router to open it (UPnP, NAT-PMP)', value=settings.sharing.port_mapping) \
                .mark('wizard-port-mapping')
            ui.label('Off: open the port yourself in the router\'s settings, to this computer. Without an open port, '
                     'only those whose own port is open can get your cards from you.') \
                .classes('text-sm muted -mt-3 ml-12')
            ui.label('You can change these later, in Settings › Sharing cards.').classes('text-sm muted')

            def done() -> None:
                value = port.value
                if value is not None and (value != int(value) or not 1024 <= value <= 65535):
                    port.props['error'] = True
                    port.props['error-message'] = 'A port from 1024 to 65535, or empty'
                    port.update()
                    return
                chosen = None if value is None else int(value)
                try:
                    current = self.settings.load()
                    current.sharing.port, current.sharing.port_mapping = chosen, bool(mapping.value)
                    current.sharing.publishing_accepted = NOTICE_VERSION
                    self.settings.save(current)
                except ValueError:
                    pass
                sharing.session.configure(port=chosen, port_mapping=bool(mapping.value))
                go('card')

            navigation('Next', done, marker='wizard-sharing-next')

        async def card_step() -> None:
            key, _ = self._key_or_problem()
            last_row = await sharing.call(sharing.store.card, key.public_key, character.shared_uuid) \
                if key and character.shared_uuid else None
            last = last_row.entry if last_row else None
            info = await sharing.own_catalog() if key else None
            if last is not None:
                ui.label(f'You published it on {date_text(last.published_at)}: this is a new version of the same '
                         f'card.').classes('text-sm muted').mark('publish-new-version')
            fields['name'] = ui.input('Card name', value=last.title if last else character.title) \
                .props(f'outlined maxlength={cf.MAX_TITLE}').classes('w-full').mark('publish-name')
            fields['publisher'] = ui.input(
                'Your publisher name', value=(info.name if info and info.held else '') or
                settings.sharing.publisher_name or (last.published_name if last else '')) \
                .props(f'outlined maxlength={cf.MAX_NAME}').classes('w-full').mark('publish-publisher')
            ui.label('Your catalog\'s name: shown with all your cards. Names aren\'t unique: your key tells you '
                     'apart.').classes('text-sm muted -mt-3')
            fields['description'] = ui.textarea(
                'Summary', value=character.summary.strip() or (last.description if last else '')) \
                .props(f'outlined autogrow maxlength={cf.MAX_DESCRIPTION_BYTES}').classes('w-full') \
                .mark('publish-description')
            ui.label('What people read before downloading it: the character\'s summary (changed here, it\'s changed '
                     'there too).').classes('text-sm muted -mt-3')
            tags = await self._card_tags(list(character.tags) or (list(last.tags) if last else []),
                                         lambda: (fields['name'].value or '', fields['description'].value or ''),
                                         watch=(fields['name'], fields['description']))
            fields['tags'] = tags.chips
            with ui.row().classes('w-full items-center gap-x-6 gap-y-1'):
                with ui.column().classes('gap-0'):
                    ui.label('Rated').classes('text-sm muted')
                    fields['rating'] = ui.radio({'sfw': 'SFW', 'nsfw': 'NSFW'}, value=last.rating if last else None) \
                        .props('inline dense').mark('publish-rating')
                said = last.language if last else None  # (the last version's: said then)
                fields['language'] = ui.select(
                    LANGUAGES | ({said: language_text(said)} if said and said not in LANGUAGES else {}),
                    label='Language', value=said or None, with_input=True) \
                    .props('outlined dense').classes('min-w-48').mark('publish-language')
            ui.label('Your own rating: NSFW cards only show to those who choose to see them. Its language: people '
                     'can choose to see only cards in the languages they read.').classes('text-sm muted -mt-3')
            ui.label('Picture').classes('text-sm muted')

            async def chosen(e) -> None:
                data = await e.file.read()
                if await asyncio.to_thread(thumbnail_url, data) is None:
                    ui.notify('That file isn\'t a picture this app can read (try PNG, JPEG or WebP).',
                              type='negative')
                    return
                state['picture'], state['picture_name'] = data, e.file.name or ''
                await picture_part.refresh()

            async def own_picture() -> None:
                state['picture'] = None
                await picture_part.refresh()

            picker = file_picker(chosen, accept='image/*').mark('publish-picture-upload')

            own = await asyncio.to_thread(framed, character) if framed and character.image else None
            state['own_picture'] = own

            @ui.refreshable
            async def picture_part() -> None:
                other = state['picture']
                shown = other if other is not None else own if own is not None else content
                url = await asyncio.to_thread(thumbnail_url, shown)
                with ui.row().classes('w-full items-center no-wrap gap-3').mark('publish-picture'):
                    if url:
                        image = ui.element('img').classes('publish-thumb')
                        image._props.update(src=url, alt='')
                    with ui.column().classes('gap-1 min-w-0'):
                        said = (f'Another picture: {state["picture_name"] or "chosen"} (its middle square).'
                                if other is not None else
                                'The character\'s picture, framed as in your list.' if character.image else
                                'No picture: its initials, as on its card.')
                        ui.label(said).classes('text-sm break-words').mark('publish-picture-said')
                        with ui.row().classes('gap-1'):
                            ui.button('Choose another' if other is not None or character.image else 'Choose one',
                                      icon='image').props('outline dense').classes('px-2') \
                                .on('click', js_handler=picker.js_open).mark('publish-picture-choose')
                            if other is not None:
                                ui.button('Use the character\'s', on_click=own_picture).props('flat dense') \
                                    .classes('px-2').mark('publish-picture-own')

            await picture_part()
            ui.label('Shown in your catalog, square and small (512 pixels): people see it before downloading the '
                     'card.').classes('text-sm muted')
            fields['error'] = ui.label('').classes('text-negative text-sm break-words').mark('publish-error')
            fields['error'].set_visibility(False)
            fields['button'] = navigation('Publish', publish, marker='publish-confirm')
            fields['button'].props('icon=publish')

        def failed(text: str) -> None:
            fields['error'].text = text
            fields['error'].set_visibility(True)

        async def publish(new_catalog: bool = False) -> None:
            name, publisher = (fields['name'].value or '').strip(), (fields['publisher'].value or '').strip()
            rating = fields['rating'].value
            if not name:
                return failed('Give the card a name.')
            if not publisher:
                return failed('Give your publisher name: it\'s shown with your cards.')
            if rating not in cf.RATINGS:
                return failed('Rate it: SFW or NSFW.')
            if not fields['language'].value:
                return failed('Say which language it\'s in.')
            draft = PublicationDraft(publisher_name=publisher, card_name=name,
                                     card_description=fields['description'].value or '',
                                     card_tags=tuple(fields['tags'].value or ()), content_rating=rating,
                                     language=fields['language'].value)
            before = (character.shared_uuid, character.summary, list(character.tags))

            def undo() -> None:
                character.shared_uuid, character.summary, character.tags = before

            if not character.shared_uuid:  # (in the card file too: publishing it again makes a new version)
                import uuid
                character.shared_uuid = str(uuid.uuid4())
            character.summary = cf.tidy(draft.card_description).strip()
            character.tags = list(cf.normalize_tags(draft.card_tags))
            fields['button'].props('loading')
            try:
                content = await asyncio.to_thread(export, character)
                source = (character.id, fingerprint(character)) if fingerprint is not None else None
                published = await sharing.publish(draft, content, card_uuid=character.shared_uuid,
                                                  picture=state['picture'] if state['picture'] is not None
                                                  else state.get('own_picture'), source=source,
                                                  new_catalog=new_catalog)
            except NoCatalogFound as e:
                undo()
                fields['button'].props(remove='loading')
                if await confirm('Publish in a new catalog?', str(e), 'Publish in a new catalog', danger=False):
                    await publish(new_catalog=True)
                return
            except (Rejected, SharingError) as e:
                undo()
                return failed(rejected_text(e) if isinstance(e, Rejected) else str(e))
            except Exception as e:  # (the disk, the card's picture...)
                log.exception('Publishing %s failed', character.id)
                undo()
                return failed(f'It couldn\'t be published: {e}')
            finally:
                fields['button'].props(remove='loading')
            if (character.shared_uuid, character.summary, list(character.tags)) != before:
                save(character)
            try:
                current = self.settings.load()
                if current.sharing.publisher_name != publisher:
                    current.sharing.publisher_name = publisher
                    self.settings.save(current)
            except ValueError:
                pass
            dialog.submit(published)

        with card:
            await view()
        published = await dialog
        try:
            dialog.delete()
        except (ValueError, KeyError):
            return published if isinstance(published, Published) else None
        if not isinstance(published, Published):
            return None
        name = published.entry.title
        ui.notify({'new_card': f'Published "{name}" in your catalog',
                   'new_version': f'Published a new version of "{name}"',
                   'resumed': f'"{name}" was already published, unchanged'}[published.action], type='positive')
        ui.navigate.to(f'/shared/card/{published.catalog.publisher_key}/{published.entry.uuid}')
        return published

    @staticmethod
    async def _beyond_safeguards(character: Character, content: bytes, e: SafeguardError) -> None:
        """Why a character can't be published (its card beyond the safeguards every app checks shared cards
        against), and what can be done about it."""
        if e.what == 'file':
            text = len(png_text_chunks(content).get('chara', ''))
            if text * 2 >= len(content):
                what_to_do = (f'Most of it is its texts and lore books ({megabytes(text)}): shorten them, or take a '
                              f'lore book off the character.')
            else:
                what_to_do = 'Most of it is its picture: choose a smaller one.'
        else:
            what_to_do = 'Choose a smaller picture for the character.'
        with ui.context.client.layout, Dialog() as dialog, ui.card().classes('dialog-card') \
                .mark('publish-beyond-safeguards'):
            ui.label(f'"{character.title}" can\'t be published').classes('panel-title')
            ui.label(f'Its card is too big to share: {e}. Others\' apps would refuse it, so that a shared card can\'t '
                     f'fill the memory or the disk of those who add it.').classes('break-words')
            ui.label(what_to_do).classes('break-words')
            with ui.row().classes('w-full justify-end'):
                ui.button('OK', on_click=dialog.close).mark('publish-beyond-ok')
        await dialog
        try:
            dialog.delete()
        except (ValueError, KeyError):
            pass

    def _key_or_problem(self) -> tuple[Identity | None, str]:
        try:
            return self.sharing.identity(), ''
        except IdentityError as e:
            return None, str(e)

    # --- Settings › Sharing cards -----------------------------------------------------------------

    def _connection(self, settings: Settings, form: Form) -> None:
        sharing = self.sharing
        ui.label('How others reach this computer').classes('step-title mt-2')
        ui.label('Catalogs and cards go from computer to computer (BitTorrent). This one can always connect to others; '
                 'for others to connect to it too, its port must be open on your router.').classes('text-sm muted')
        with ui.element('div').classes('field-grid'):
            port = form.number(settings.sharing, 'port', 'Port', integer=True, min=1024, max=65535,
                               placeholder=f'Automatic ({DEFAULT_PORT})',
                               hint=f'TCP and UDP. Empty: {DEFAULT_PORT}, or the next free one.') \
                .props('debounce=1000 stack-label').mark('sharing-port')
        mapping = form.switch(settings.sharing, 'port_mapping', 'Ask the router to open it (UPnP, NAT-PMP)') \
            .mark('sharing-port-mapping')
        ui.label('Off: open it yourself in the router\'s settings, to this computer.') \
            .classes('text-sm muted -mt-3 ml-12')

        def apply() -> None:
            sharing.session.configure(port=settings.sharing.port, port_mapping=settings.sharing.port_mapping)
            status.refresh()
        port.on_value_change(apply)
        mapping.on_value_change(apply)

        shown: dict = {'lines': None}

        @ui.refreshable
        def status() -> None:
            lines = network_lines(sharing.session.network()) if not torrent_problem() else \
                [('error_outline', 'negative', f'Cards can\'t be shared from this computer: {torrent_problem()}.')]
            shown['lines'] = lines
            with ui.column().classes('w-full gap-1').mark('sharing-network'):
                for icon, color, text in lines:
                    with ui.row().classes('items-start no-wrap gap-2 text-sm'):
                        ui.icon(icon, size='1.3em', color=color)
                        ui.label(text).classes('break-words')

        status()

        def tick() -> None:
            if network_lines(sharing.session.network()) != shown['lines']:
                status.refresh()
        ui.timer(2, tick)

    def _key_block(self) -> None:
        sharing = self.sharing

        @ui.refreshable
        def block() -> None:
            try:
                me, problem = sharing.identity(), ''
            except IdentityError as e:
                me, problem = None, str(e)
            with ui.column().classes('w-full gap-2').mark('sharing-key'):
                if problem:
                    ui.label(problem).classes('text-sm text-negative break-words').mark('sharing-key-problem')
                    ui.button('Restore it from its backup', icon='settings_backup_restore',
                              on_click=lambda: change(replace=True)).props('outline').mark('sharing-restore-key')
                elif me is None:
                    ui.label('Publishing cards needs one: it signs your catalog, so that people know your cards are '
                             'yours, and only it can publish new versions of them, or withdraw them. Looking at '
                             'cards doesn\'t.').classes('text-sm muted')
                    with ui.row().classes('gap-2'):
                        ui.button('Make my key', icon='key', on_click=make).props('outline').mark('sharing-make-key')
                        ui.button('Import one', on_click=lambda: change(replace=False)).props('flat') \
                            .mark('sharing-import-key')
                else:
                    ui.label(me.npub).classes('fingerprint').mark('sharing-npub')
                    ui.label('Its public half: it identifies you as a publisher, and isn\'t secret.') \
                        .classes('text-sm muted -mt-1')
                    with ui.row().classes('gap-2'):
                        ui.button('Back up my key', icon='key', on_click=lambda: self._backup_dialog(me)) \
                            .props('outline').mark('sharing-backup-key')
                        ui.button('Your publications', on_click=lambda: ui.navigate.to('/published')) \
                            .props('flat').mark('sharing-your-cards')
                        ui.button('Use another key', on_click=lambda: change(replace=True)).props('flat') \
                            .mark('sharing-replace-key')

        def make() -> None:
            try:
                sharing.create_identity()
            except (IdentityError, OSError) as e:
                ui.notify(f'The key can\'t be made: {e}', type='negative', multi_line=True)
                return
            ui.notify('Your publisher key is made. Back it up: lost, it can\'t be recovered.', type='positive',
                      multi_line=True)
            block.refresh()

        async def change(*, replace: bool) -> None:
            if await self._key_dialog(replace=replace) is not None:
                block.refresh()

        block()

    async def _backup_dialog(self, me: Identity) -> None:
        nsec = me.nsec()
        with ui.context.client.layout, Dialog() as dialog, ui.card().classes('dialog-card').mark('key-backup'):
            ui.label('Back up your publisher key').classes('panel-title')
            ui.label('Keep this text somewhere safe and private, like a password manager. With it, you can publish as '
                     'yourself again: after reinstalling, or on another computer (Settings › Sharing cards › Use '
                     'another key). Lost, it can\'t be recovered: you would be a new publisher, unable to update or '
                     'withdraw your cards.').classes('muted')
            ui.label('Whoever has it can publish as you: never give it to anyone.') \
                .classes('text-negative text-weight-bold')
            ui.input('Your secret key', value=nsec, password=True, password_toggle_button=True) \
                .props('readonly outlined autocomplete=off').classes('w-full').mark('key-backup-nsec')
            with ui.row().classes('w-full justify-end gap-2'):
                ui.button('Copy', icon='content_copy', on_click=lambda: ui.notify('Copied')).props('flat') \
                    .on('click', js_handler=f'() => window.rpCopy({json.dumps(nsec)})').mark('key-backup-copy')
                ui.button('Save as a file', icon='save_alt', on_click=lambda: save_key_file(me)).props('flat') \
                    .mark('key-backup-file')
                ui.button('Done', on_click=lambda: dialog.submit(None))
        await dialog
        try:
            dialog.delete()
        except (ValueError, KeyError):
            pass

    async def _key_dialog(self, *, replace: bool) -> Identity | None:
        sharing = self.sharing
        with ui.context.client.layout, Dialog() as dialog, ui.card().classes('dialog-card').mark('key-dialog'):
            ui.label('Use another publisher key' if replace else 'Import your publisher key').classes('panel-title')
            if replace:
                ui.label('Your catalog is signed with your current key: only it can publish new versions of your '
                         'cards, or withdraw them. With another key, you are another publisher, with another '
                         'catalog.').classes('muted')
                ui.label('Back up your current key first, if you may need it again. (Its file is kept too, beside the '
                         'new one.)').classes('text-negative text-weight-bold').mark('key-warning')
            ui.label('Paste the backup of a key: the text that starts with nsec1.').classes('text-sm muted')
            field = ui.input('Its backup', placeholder='nsec1…', password=True, password_toggle_button=True) \
                .props('outlined autocomplete=off').classes('w-full').mark('key-import-input')
            with ui.row().classes('w-full justify-end gap-2'):
                ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat')
                if replace:
                    ui.button('Make a new one', on_click=lambda: done(None)).props('flat').mark('key-make-new')
                ui.button('Import', on_click=lambda: done(field.value or '')).mark('key-import')

        def done(text: str | None) -> None:
            try:
                me = sharing.import_identity(text, replace=replace) if text is not None else \
                    sharing.create_identity(replace=True)
            except IdentityError as e:
                field.props['error'] = True
                field.props['error-message'] = str(e)
                field.update()
                return
            except OSError as e:
                ui.notify(f'The key can\'t be saved: {e}', type='negative', multi_line=True)
                return
            dialog.submit(me)

        field.on('keydown.enter', lambda: done(field.value or ''))
        result = await dialog
        try:
            dialog.delete()
        except (ValueError, KeyError):
            pass
        if isinstance(result, Identity):
            ui.notify(f'Your publisher key is now {short_key(result.public_key)}', type='positive')
            return result
        return None

    def settings_panel(self, settings: Settings, form: Form) -> None:
        """What to show, the catalogs and cards downloaded, your publisher key, the relays, the blocked publishers."""
        sharing = self.sharing

        async def filters_changed(*_) -> None:
            if sharing is not None:
                await sharing.set_filters(filters_of(settings))

        form.switch(settings.sharing, 'show_nsfw', 'Show NSFW cards').mark('sharing-nsfw') \
            .on_value_change(filters_changed)
        ui.label('Cards their publisher rated NSFW. It\'s their own rating: nobody checks it. Hidden, their pictures '
                 'aren\'t even downloaded.').classes('text-sm muted -mt-3 ml-12')
        chosen = ui.select({c: f'{name} ({c})' for c, name in LANGUAGES.items()} |
                           {c: c for c in settings.sharing.languages if c not in LANGUAGES},
                           label='Languages I read', value=list(settings.sharing.languages), multiple=True,
                           with_input=True) \
            .props('outlined dense use-chips clearable').classes('w-full').mark('sharing-languages')

        async def saved() -> None:
            if form.on_change is not None:
                result = form.on_change()
                if asyncio.iscoroutine(result):
                    await result

        async def languages_changed(e) -> None:
            settings.sharing.languages = list(e.value or [])
            await saved()
            await filters_changed()
        chosen.on_value_change(languages_changed)
        ui.label('Only cards in these languages are shown (and those whose language isn\'t said). None chosen: all of '
                 'them.').classes('text-sm muted -mt-3')
        async def hidden_tags_changed(tags: list[str]) -> None:
            settings.sharing.hidden_tags = tags
            await saved()
            await filters_changed()
        TagsField('Tags to hide', settings.sharing.hidden_tags, local=self.local_tags, limit=MAX_HIDDEN,
                  on_change=hidden_tags_changed, marker='sharing-hidden-tags',
                  hint='Cards with any of these tags aren\'t shown, however their publisher wrote them '
                       '(call-of-duty, callofduty). Enter after each, or commas between them.')
        form.chips(settings.sharing, 'hidden_words', 'Hide cards that mention', split=',',
                   hint='Words or names, such as call of duty: cards whose name or summary has them aren\'t shown, '
                        'even without the tag. Whole words, whatever their case. Enter after each, or commas '
                        'between them.').mark('sharing-hidden-words').on_value_change(filters_changed)
        if sharing is None:
            ui.label(f'Sharing cards isn\'t available here. {self.problem or runtime_problem()}') \
                .classes('muted break-words').mark('sharing-unavailable')
            return

        ui.label('Catalogs and cards you download').classes('step-title mt-2')
        share = form.switch(settings.sharing, 'share_downloads', 'Share them in turn').mark('sharing-share-downloads')
        ui.label('While the app runs, others can get the catalogs you follow and the cards you downloaded from you '
                 'too (they see this computer\'s internet address). It\'s how they stay available while their '
                 'publisher is away. Off, they\'re kept current here, not shared; your characters stay.') \
            .classes('text-sm muted -mt-3 ml-12')

        async def share_changed(e) -> None:
            await sharing.set_share_downloads(bool(e.value))
        share.on_value_change(share_changed)
        ui.label(f'Catalogs here: {size_text(_folder_size(sharing.catalogs_folder) + _folder_size(sharing.pictures))} '
                 f'(at most {megabytes(cf.MAX_CATALOG_BYTES)} each).').classes('text-sm muted') \
            .mark('sharing-disk-space')

        self._connection(settings, form)

        ui.label('Your publisher key').classes('step-title mt-2')
        self._key_block()
        form.text(settings.sharing, 'publisher_name', 'Publisher name',
                  hint='The name your catalog is published under (it changes with your next card: Your publications '
                       '› Edit changes it now). Names aren\'t unique: your key tells you apart.') \
            .props(f'maxlength={cf.MAX_NAME}').classes('w-full').mark('sharing-publisher-name')

        ui.label('Relays').classes('step-title mt-2')
        ui.label('The servers where publishers announce their catalogs, and where yours is announced. Several are '
                 'better: each keeps what it wants, for as long as it wants.').classes('text-sm muted')

        @ui.refreshable
        def relays() -> None:
            known = sharing.store.relays()
            with ui.list().props('separator dense').classes('w-full').mark('sharing-relays'):
                for relay in known:
                    with ui.item().mark(f'relay-{relay.url}'):
                        with ui.item_section().classes('min-w-0'):
                            ui.item_label(relay.url).classes('break-all')
                            if relay.last_error:
                                ui.item_label(f'Last time: {relay.last_error}').props('caption').classes('text-negative')
                            elif relay.last_success_at:
                                ui.item_label(f'Read from {time_ago(_when(relay.last_success_at))}').props('caption')
                            else:
                                ui.item_label('Not read from yet').props('caption')
                        with ui.item_section().props('side'):
                            ui.button(icon='close', on_click=lambda u=relay.url: remove(u)) \
                                .props(f'flat round dense aria-label="Remove {relay.url}"') \
                                .mark(f'relay-remove-{relay.url}')
            if not known:
                ui.label('None: no publishers can be found, nor your catalog announced.').classes('text-sm text-negative')
            missing = [u for u in DEFAULT_RELAYS if u not in {r.url for r in known}]
            if missing:
                ui.button(f'Add the default relays ({len(missing)})', on_click=lambda: add_defaults(missing)) \
                    .props('flat dense').mark('sharing-defaults')

        async def remove(url: str) -> None:
            await sharing.call(sharing.store.remove_relay, url)
            relays.refresh()

        async def add_defaults(urls: list[str]) -> None:
            for url in urls:
                await sharing.add_relay(url)
            relays.refresh()

        async def add() -> None:
            try:
                url = normalize_relay_url(new.value or '')
            except ValueError:
                new.props('error error-message="A relay\'s address starts with wss://"')
                return
            await sharing.add_relay(url)
            new.props(remove='error error-message')
            new.value = ''
            relays.refresh()

        relays()
        with ui.row().classes('w-full items-start no-wrap gap-2'):
            new = ui.input('Add a relay', placeholder='wss://relay.example.com').props('outlined dense') \
                .classes('grow').mark('sharing-new-relay')
            new.on('keydown.enter', add)
            ui.button('Add', on_click=add).props('outline').classes('mt-1').mark('sharing-add-relay')

        ui.label('Blocked publishers').classes('step-title mt-2')

        @ui.refreshable
        def blocked() -> None:
            them = sharing.store.blocked()
            if not them:
                ui.label('None. To block one, open their page.').classes('text-sm muted').mark('sharing-none-blocked')
                return
            with ui.list().props('separator dense').classes('w-full').mark('sharing-blocked'):
                for person in them:
                    with ui.item():
                        with ui.item_section().classes('min-w-0'):
                            ui.item_label(person.name or 'Unknown name')
                            ui.item_label(f'{short_key(person.publisher)} · blocked '
                                          f'{time_ago(_when(person.blocked_at))}').props('caption')
                        with ui.item_section().props('side'):
                            ui.button('Unblock', on_click=lambda k=person.publisher, n=person.name: unblock(k, n)) \
                                .props('flat dense').mark(f'unblock-{person.publisher}')

        async def unblock(key: str, name: str) -> None:
            await sharing.unblock(key)
            ui.notify(f'Unblocked {name or short_key(key)}: their note comes back from the relays')
            blocked.refresh()

        blocked()


def _filters_text(f: Filters) -> str:
    """What the settings hide, said under the search."""
    parts = ['NSFW cards shown' if f.show_nsfw else 'NSFW cards hidden']
    if f.languages:
        parts.append('in ' + ', '.join(language_text(c) for c in f.languages))
    if f.hidden_tags:
        parts.append(f'{plural(len(f.hidden_tags), "tag")} hidden')
    if f.hidden_words:
        parts.append(f'{plural(len(f.hidden_words), "word")} hidden')
    return ' · '.join(parts) + ' (Settings › Sharing cards)'


def _address(q: str | None, tag: str, following: str | None) -> str:
    params = {'q': q or '', 'tag': tag, 'following': '1' if following else ''}
    text = urlencode({k: v for k, v in params.items() if v})
    return f'/shared?{text}' if text else '/shared'


def _folder_size(folder: Path) -> int:
    try:
        return sum(p.stat().st_size for p in folder.rglob('*') if p.is_file())
    except OSError:
        return 0
