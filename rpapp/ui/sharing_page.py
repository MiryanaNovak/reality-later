"""The sharing pages: creators' catalogs (rpapp/publishing/sharing.py, docs/card-catalogs.md), publishing yours, and
Settings › Sharing (its technical part).

    /discover                    creators found on Nostr that you don't follow (nor blocked), those who last
                                 published first: their name, how many characters they published, their tags.
                                 Reload, and how many relays answered; searched by name or tag
    /following                   the characters of the creators you follow, the newest first (marked New or
                                 Updated since you last looked), each with where it stands for you; or those
                                 creators, with those the filters hide said (and shown on demand)
    /creator/{key}               a creator's catalog: their name and about text at once (their note's), then their
                                 characters as their catalog comes (downloaded in the background); following them,
                                 their link, blocking them
    /creator/{key}/{uuid}        one character: its picture, summary, details. Someone else's: adding it to your
                                 characters (downloading it); a newer version: replacing the one you have by it
                                 (in place: asked first if you edited it), or keeping both. Yours: how its file
                                 is shared, withdrawing it
    /publications                My publications: your creator name and about text, your key, your link, where your
                                 catalog stands; Publish a character; the characters you published
    /blocked                     the creators you blocked (from the filters)

One set of filters (the Filter button of Discover, Following and every catalog: a popup) chooses what shows: NSFW,
the languages, blocked tags, blocked terms. A tag on a card searches for it when clicked; a right click or a long
press says what it means, and blocks it (sharing_cards.py).

A downloaded character says where it came from, on its page (character_note()): a newer version out, or withdrawn
since. One you published says whether it was edited since.

Publishing starts from a character's ⋮ menu, or My publications › Publish a character (publish_dialog()): the
character's name, summary, tags (asked by category), rating, language and picture; then the card file exported as
for Export (with the card's UUID in it: publishing it again makes a new version). The first time, a wizard comes
first: what publishing means (agreed to), the creator key (made or brought, and backed up), how files are shared
(the port, the router).

Everything shown comes from strangers: it's shown as text, never as HTML; pictures are those of the catalogs,
checked and saved again (sharing.py), served from this computer.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import inspect
import io
import json
import logging
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from fastapi import HTTPException
from fastapi.responses import FileResponse
from nicegui import app, ui

from ..cards import SafeguardError, check_shared_card, megabytes, png_text_chunks
from .. import tags as known_tags
from ..publishing import catalog_format as cf
from ..publishing import runtime_problem, sentence
from ..publishing.catalog_format import CardEntry, Rejected, tag_key
from ..publishing.identity import Identity, IdentityError
from ..publishing.nostr import to_npub
from ..publishing.seeder import DEFAULT_PORT, ROUTER_WAIT, NetworkStatus, TorrentStatus
from ..publishing.sharing import (DEFAULT_RELAYS, RETRY_AFTER, CatalogGet, NoCatalogFound, PublicationDraft, Published,
                                  Sharing, SharingError, torrent_problem)
from ..publishing.store import (CardQuery, CardRow, CatalogInfo, Delivery, Download, Filters, PublisherQuery,
                                PublisherRow, normalize_relay_url)
from ..settings import MAX_HIDDEN, Settings, SettingsStore
from .form import Form, keep_typed
from .list_view import plural
from .sharing_cards import (ADDED, DOWNLOADING, NEWER, NOT_ADDED, YOURS, CharacterState, TagActions, character_card,
                            creator_card, tag_chips)
from .tags_field import TagsField
from .folders_page import choose_in_folders
from .widgets import (Dialog, browser_languages, confirm, current_path, file_picker, not_found, page_bar, panel,
    rebuild_page, time_ago)

if TYPE_CHECKING:
    from ..characters import Character, CharacterStore
    from ..publishing.sharing import Fetch
    from ..publishing.store import Source
    from .profile_page import ProfileSection

log = logging.getLogger(__name__)

PAGE = 50
MAX_LISTED = 500  # (a catalog's cards at most)
VIEWS = {'characters': 'Characters', 'creators': 'Creators'}  # (Following's)
NOTICE_VERSION = 1   # the notice before publishing: raised when it changes in a way that matters (agreed to again)
WIZARD_STEPS = {'notice': 'Before you publish', 'key': 'Your creator key', 'sharing': 'Sharing its file',
                'card': 'Your character'}
KEY_FILE = 'reality-later-creator-key.txt'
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
        'card:empty:title': 'Give the character a name.',
        'card:too_long:title': f'The character\'s name is too long: {cf.MAX_TITLE} characters at most.',
        'empty:publisher.name': 'Give your creator name.',
        'card:empty:published_name': 'Give your creator name.',
        'too_long:publisher.name': f'Your creator name is too long: {cf.MAX_NAME} characters at most.',
        'card:too_long:published_name': f'Your creator name is too long: {cf.MAX_NAME} characters at most.',
        'card:too_long:description': f'The summary is too long: {cf.MAX_DESCRIPTION_BYTES // 1024} KB at most '
                                     f'(about {cf.MAX_DESCRIPTION_BYTES // 1000},000 letters).',
        'too_long:about': f'The text about you is too long: {cf.MAX_ABOUT_BYTES // 1024} KB at most.',
        'card:file_too_big': f'The character\'s file is too big to share: {megabytes(cf.MAX_FILE_BYTES)} at most.',
        'control_character': 'The name or the summary has invisible control characters: remove them.',
        'too_many_cards': f'Your catalog is full: {cf.MAX_CARDS} characters at most. Withdraw one first.',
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
        return 'no relay to send it to (Settings › Sharing)'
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
    """How getting a creator's catalog goes, in words: (icon, text); '' when there's nothing to say (nor when
    nobody sharing it was found yet and none is here: the page says so in its place)."""
    if got is None or got.stage == 'ready':
        return '', ''
    if got.stage == 'failed':
        return 'error_outline', got.error
    if got.stage == 'unavailable':
        return ('cloud_off', 'Nobody sharing a newer version was found: this is the last one here.') if held \
            else ('', '')
    if got.stage == 'downloading':
        return 'downloading', f'Downloading their catalog… {int(got.progress * 100)}%'
    return 'search', 'Looking for a newer version of their catalog…' if held else 'Looking for their catalog…'


class _Turns:
    """Numbers the loads of a list (a search, the filters, a timer...): one that ends after a newer one began drops
    its result, which would put back a list from before."""
    def __init__(self) -> None:
        self.last = 0

    def __call__(self) -> int:
        self.last += 1
        return self.last


def _answered(answered: int, asked: int) -> str:
    """How many relays answered, in words: "2 of 4 relays answered" (with one: whether it did)."""
    if asked == 1:
        return 'its relay answered' if answered else 'its relay hasn\'t answered yet'
    return f'{answered} of {asked} relays answered'


def _people(n: int) -> str:
    return '1 person' if n == 1 else f'{n} people'


def network_lines(st: NetworkStatus, *, now: float | None = None) -> list[tuple[str, str, str]]:
    """How others reach this computer, in words: (icon, color, text) lines for Settings › Sharing."""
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
                                              'app started. That can simply mean nobody wanted your characters yet.'))
    where = f' on {st.external_address}' if st.external_address else ''
    lines.append(('travel_explore', 'grey', f'To check it yourself, while the app shares a character: a port checking '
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
    """Which characters are shown, as the filters say (Filter, on Discover, Following and every catalog)."""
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
        self.publish_character: Callable[[Character], Awaitable[Any]] | None = None  # (its publishing popup)
        self.character_section: ProfileSection[Character] | None = None  # (the Characters page's: their folders...)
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

    # --- filters, shared by Discover, Following and a creator's catalog ------------------------------------

    async def _filters_saved(self, settings: Settings) -> None:
        """New filters: saved with the settings, and the pictures downloaded follow (those shown)."""
        self.settings.save(settings)
        if self.sharing is not None:
            await self.sharing.set_filters(filters_of(settings))

    def _filter_bar(self, on_change: Callable[[], Any]) -> ui.label:
        """The Filter button, then the line that sums up every filter. Returns that line (to say it again when
        a tag is blocked from a card)."""
        with ui.row().classes('items-center no-wrap gap-2 min-w-0 w-full').mark('filter-bar'):
            ui.button('Filter', icon='tune', on_click=lambda: self.filter_dialog(changed)) \
                .props('outline dense no-caps').classes('px-2').mark('filter-button')
            said = ui.label(filters_summary(self.filters())).classes('text-sm muted min-w-0').mark('filters-said')

        async def changed() -> None:
            said.text = filters_summary(self.filters())
            result = on_change()
            if inspect.isawaitable(result):
                await result
        return said

    async def filter_dialog(self, on_change: Callable[[], Any] | None = None) -> None:
        """The filters, in a popup: each change holds at once, on Discover, Following and every catalog."""
        settings = self._settings()

        async def changed() -> None:
            await self._filters_saved(settings)
            if on_change is not None:
                result = on_change()
                if inspect.isawaitable(result):
                    await result

        async def nsfw_changed(e) -> None:
            settings.sharing.show_nsfw = bool(e.value)
            await changed()

        async def languages_changed(e) -> None:
            settings.sharing.languages = list(e.value or [])
            await changed()

        async def tags_changed(tags: list[str]) -> None:
            settings.sharing.hidden_tags = tags
            await changed()

        async def terms_changed(e) -> None:
            settings.sharing.hidden_words = list(e.value or [])
            if list(terms.value or []) != settings.sharing.hidden_words:  # (tidied: spaces, repeats)
                terms.value = list(settings.sharing.hidden_words)
            await changed()

        def blocked_creators() -> None:
            dialog.submit(None)
            ui.navigate.to('/blocked')

        with ui.context.client.layout, Dialog() as dialog, \
                ui.card().classes('dialog-card filter-card').mark('filter-dialog'):
            ui.label('Filters').classes('panel-title')
            ui.label('They hold on Discover, Following and every creator\'s catalog.').classes('text-sm muted -mt-2')
            ui.switch('Show NSFW', value=settings.sharing.show_nsfw, on_change=nsfw_changed).mark('filter-nsfw')
            ui.label('Characters their creator rated NSFW: their own rating, that nobody checks. Hidden, their '
                     'pictures aren\'t even downloaded.').classes('text-sm muted -mt-3 ml-12')
            ui.select({c: f'{name} ({c})' for c, name in LANGUAGES.items()} |
                      {c: c for c in settings.sharing.languages if c not in LANGUAGES},
                      label='Shown languages', value=list(settings.sharing.languages), multiple=True,
                      with_input=True, on_change=languages_changed) \
                .props('outlined dense use-chips clearable').classes('w-full').mark('filter-languages')
            ui.label('Characters in these languages are shown, and those whose language isn\'t said. None chosen: '
                     'every language.').classes('text-sm muted -mt-3')
            TagsField('Blocked tags', settings.sharing.hidden_tags, local=self.local_tags, limit=MAX_HIDDEN,
                      on_change=tags_changed, marker='filter-blocked-tags',
                      hint='A character with one of these tags isn\'t shown, however its creator wrote it '
                           '(call-of-duty, callofduty). Enter after each, or commas between them.')
            terms = keep_typed(ui.input_chips('Blocked terms', value=list(settings.sharing.hidden_words),
                                              new_value_mode='add-unique', on_change=terms_changed), split=',') \
                .props('outlined dense clearable').classes('w-full').mark('filter-blocked-terms')
            ui.label('Words or names, such as call of duty: a character whose name or summary has one, as whole '
                     'words, isn\'t shown, even without the tag. Enter after each, or commas between them.') \
                .classes('text-sm muted -mt-3')
            with ui.row().classes('w-full items-center justify-between gap-2'):
                ui.button('Blocked creators', icon='block', on_click=blocked_creators).props('flat dense no-caps') \
                    .mark('filter-blocked-creators')
                ui.button('Done', on_click=lambda: dialog.submit(None)).mark('filter-done')
        await dialog
        try:
            dialog.delete()
        except (ValueError, KeyError):
            pass

    def _tag_actions(self, search: Callable[[str], Any], said: ui.label | None = None,
                     on_block: Callable[[], Any] | None = None) -> TagActions:
        """A card's tags: a click searches for one (`search`), Block this tag adds it to the blocked tags."""
        async def block(tag: str) -> None:
            settings = self._settings()
            if tag_key(tag) not in {tag_key(t) for t in settings.sharing.hidden_tags}:
                settings.sharing.hidden_tags = [*settings.sharing.hidden_tags, tag]
                await self._filters_saved(settings)
            ui.notify(f'Blocked #{tag}: characters with it aren\'t shown (Filter, to unblock it).')
            if said is not None:
                said.text = filters_summary(self.filters())
            if on_block is not None:
                result = on_block()
                if inspect.isawaitable(result):
                    await result
        return TagActions(search=search, block=block)

    async def blocked_page(self) -> None:
        """The creators you blocked: never shown anywhere, searches included. Reached from the filters."""
        page_bar('Blocked creators', back='/discover')
        if self.sharing is None:
            self._unavailable()
            return
        sharing = self.sharing

        @ui.refreshable
        def listed() -> None:
            them = sharing.store.blocked()
            if not them:
                empty_state('blocked-empty', 'You haven\'t blocked any creator.',
                            'To block one, open their catalog, then ⋮ › Block this creator.')
                return
            with ui.list().props('separator').classes('panel item-list').mark('blocked-list'):
                for person in them:
                    with ui.item():
                        with ui.item_section().classes('min-w-0'):
                            ui.item_label(person.name or 'Unknown name')
                            ui.item_label(f'Blocked {time_ago(_when(person.blocked_at))}').props('caption')
                        with ui.item_section().props('side'):
                            ui.button('Unblock', on_click=lambda k=person.publisher, n=person.name: unblock(k, n)) \
                                .props('flat dense').mark(f'unblock-{person.publisher}')

        async def unblock(key: str, name: str) -> None:
            await sharing.unblock(key)
            ui.notify(f'Unblocked {name or "them"}: they show again once their note comes back from the relays.')
            listed.refresh()

        listed()

    # --- character cards: where each stands for you ----------------------------------------------------

    async def _character_states(self, rows: Iterable[CardRow]) -> dict[tuple[str, str], CharacterState]:
        sharing = self.sharing
        own = self.own_key()
        records: dict[tuple[str, str], set[str]] = {}
        for d in await sharing.call(sharing.store.downloads):
            records.setdefault((d.publisher, d.uuid), set()).add(d.sha256)
        states = {}
        for r in rows:
            place = (r.publisher, r.entry.uuid)
            fetch = sharing.fetches.get(place)
            if r.publisher == own:
                states[place] = YOURS
            elif fetch is not None and fetch.running:
                states[place] = DOWNLOADING
            elif place in records:
                states[place] = ADDED if r.entry.sha256 in records[place] else NEWER
            else:
                states[place] = NOT_ADDED
        return states

    def _character_card(self, r: CardRow, state: CharacterState, actions: TagActions, *, creator: bool = True,
                        since: int | None = None) -> None:
        badge = ''
        if since is not None:
            badge = 'New' if r.added_at > since else 'Updated' if r.updated_at > since else ''
        character_card(
            key=f'{r.publisher}-{r.entry.uuid}', title=r.entry.title, picture=self.picture_url(r.entry.picture),
            summary=r.entry.description, tags=r.entry.tags, state=state,
            actions=actions, badge=badge,
            on_open=lambda: ui.navigate.to(f'/creator/{r.publisher}/{r.entry.uuid}'),
            creator=(r.publisher_name, lambda: ui.navigate.to(f'/creator/{r.publisher}')) if creator else None)

    def _creator_card(self, row: PublisherRow, actions: TagActions, *, hidden: bool = False) -> None:
        creator_card(key=row.publisher, name=row.name, total=row.total, latest=row.latest, tags=row.tags,
                     actions=actions, on_open=lambda: ui.navigate.to(f'/creator/{row.publisher}'),
                     note='Hidden by your filters' if hidden else '', dimmed=hidden)

    # --- Discover ----------------------------------------------------------------------------------------

    async def discover_page(self, q: str = '') -> None:
        """The creators found on Nostr that you don't follow (nor blocked), those who last published first.
        ?q= words of their name or tags."""
        page_bar('Discover')
        if self.sharing is None:
            self._unavailable()
            return
        sharing = self.sharing
        turn = _Turns()
        own = self.own_key()
        exclude = (own,) if own else ()
        rows: list[PublisherRow] = []
        state: dict = {'offset': 0, 'more': False, 'empty': None}

        self._reload_line()
        with ui.column().classes('w-full gap-2'):
            search = search_field('Search creators by name or tag', q, 'discover-search')
            said = self._filter_bar(lambda: load())
        actions = self._tag_actions(lambda t: search.set_value(t), said, lambda: load())

        def query(offset: int = 0, **more: Any) -> PublisherQuery:
            return PublisherQuery(**{'filters': self.filters(), 'text': search.value or '', 'unfollowed_only': True,
                                     'exclude': exclude, 'limit': PAGE + 1, 'offset': offset, **more})

        @ui.refreshable
        def results() -> None:
            if not rows:
                kind, count = state['empty'] or ('none', 0)
                if kind == 'none':
                    empty_state('discover-empty', 'No creators found yet.', button=('Follow by link', 'add_link',
                                                                                  self.follow_link_dialog))
                elif kind == 'all-followed':
                    empty_state('discover-empty', 'You follow every creator found.',
                                button=('Go to Following', 'bookmarks', lambda: ui.navigate.to('/following')))
                elif kind == 'search':
                    empty_state('discover-empty', f'No creator matches “{search.value}”.',
                                button=('Clear the search', 'backspace', lambda: search.set_value('')))
                else:
                    empty_state('discover-empty', f'Your filters hide the {plural(count, "creator")} found.',
                                button=('Edit the filters', 'tune', lambda: self.filter_dialog(reload_all)))
                return
            with ui.element('div').classes('creator-grid').mark('discover-creators'):
                for row in rows:
                    self._creator_card(row, actions)
            if state['more']:
                ui.button('Show more', on_click=lambda: load(more=True)).props('flat').mark('discover-more')

        async def load(more: bool = False) -> None:
            mine = turn()  # (a newer load, begun meanwhile: its list, not this one)
            offset = state['offset'] + PAGE if more else 0
            found = await sharing.call(sharing.store.publishers, query(offset))
            empty = await self._discover_empty(query) if not found and not more else None
            if mine != turn.last:
                return
            state['offset'], state['more'], state['empty'] = offset, len(found) > PAGE, empty
            if not more:
                rows.clear()
            rows.extend(found[:PAGE])
            results.refresh()

        async def reload_all() -> None:
            said.text = filters_summary(self.filters())
            await load()

        async def changed() -> None:
            ui.navigate.history.replace(_address('/discover', q=search.value or ''))
            await load()

        search.on_value_change(changed)  # (before any await: a search typed as the page is built isn't missed)
        await load()
        results()

        seen = {'finished': sharing.notes_finished_at}
        if sharing.notes_due():
            sharing.refresh_notes()

        async def watch() -> None:  # (a look at the relays over: what it found, here)
            if sharing.notes_finished_at != seen['finished'] and not sharing.notes_running:
                seen['finished'] = sharing.notes_finished_at
                await load()
        ui.timer(1.0, watch)

    async def _discover_empty(self, query: Callable[..., PublisherQuery]) -> tuple[str, int]:
        """Why Discover shows nobody: ('none', 0): no creator found at all; ('all-followed', 0); ('search', 0):
        none matches the search; ('filters', n): the filters hide the n found."""
        sharing = self.sharing
        count = sharing.store.count_publishers
        everyone = query(include_hidden=True, unfollowed_only=False, text='')
        if not await sharing.call(count, everyone):
            return 'none', 0
        if not await sharing.call(count, query(include_hidden=True, text='')):
            return 'all-followed', 0
        matching = await sharing.call(count, query(include_hidden=True))
        if not matching:
            return 'search', 0
        return 'filters', matching

    def _reload_line(self) -> None:
        """Reload, then when the list was last updated and how many relays answered (a spinner while it looks).
        Only some relays answering is routine; only none answering is an error."""
        sharing = self.sharing

        def reload() -> None:
            sharing.refresh_notes(again=True)
            line.refresh()

        @ui.refreshable
        def line() -> None:
            with ui.row().classes('w-full items-center gap-x-2 gap-y-0 text-sm').mark('discover-status'):
                ui.button('Reload', icon='refresh', on_click=reload).props('flat dense no-caps') \
                    .mark('discover-reload')  # (while it looks too: it looks again after, for what came since)
                asked, answered = len(sharing.notes_relays), len(sharing.notes_answered)
                readable = [r for r in sharing.store.relays() if r.read]
                if sharing.notes_running:
                    ui.spinner(size='1.2em')
                    ui.label(f'Looking for creators… {_answered(answered, asked)}').classes('muted')
                elif not readable:
                    ui.label('No relays to look on: add some in').classes('muted')
                    ui.link('Settings › Sharing', '/settings').mark('discover-relays-settings')
                elif sharing.notes_error:
                    ui.label(f'Looking for creators failed: {sharing.notes_error}').classes('text-negative')
                elif sharing.notes_finished_at:
                    when = f'Updated {time_ago(_when(int(sharing.notes_finished_at)))}'
                    if asked and not answered:
                        ui.label(f'{when} · no relay answered').classes('text-negative').mark('discover-no-relay')
                    else:
                        ui.label(f'{when} · {_answered(answered, asked)}').classes('muted')

        line()
        shown = {'key': None}

        def tick() -> None:
            key = (sharing.notes_running, len(sharing.notes_answered), sharing.notes_finished_at, sharing.notes_error)
            if key != shown['key']:
                shown['key'] = key
                line.refresh()
        ui.timer(0.5, tick)

    async def follow_link_dialog(self) -> None:
        """Follow a creator by their link (found elsewhere: a forum, a friend)."""
        sharing = self.sharing
        with ui.context.client.layout, Dialog() as dialog, ui.card().classes('dialog-card').mark('link-dialog'):
            ui.label('Follow a creator by their link').classes('panel-title')
            ui.label('Paste their link: it starts with magnet:?xs=urn:btpk:. Their characters come once someone '
                     'sharing their catalog is found.').classes('muted')
            field = ui.input('Their link', placeholder='magnet:?xs=urn:btpk:…') \
                .props('outlined autocomplete=off').classes('w-full').mark('link-input')
            with ui.row().classes('w-full justify-end gap-2'):
                ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat')
                ui.button('Follow', on_click=lambda: follow()).mark('link-follow')

        async def follow() -> None:
            try:
                got = await sharing.follow_link(field.value or '')
            except Rejected:
                field.props['error'] = True
                field.props['error-message'] = 'That isn\'t a creator\'s link: it starts with magnet:?xs=urn:btpk:'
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
                ui.navigate.to(f'/creator/{got.publisher}')
            else:
                ui.notify('Following: their characters come once their catalog is found.')

    # --- Following ---------------------------------------------------------------------------------------

    async def following_page(self, q: str = '', view: str = '') -> None:
        """The characters of the creators you follow, the most recently published first; or those creators.
        ?q= words of names or tags; view=characters or creators (else the last one chosen)."""
        page_bar('Following')
        if self.sharing is None:
            self._unavailable()
            return
        sharing = self.sharing
        turn = _Turns()
        settings = self._settings()
        view = view if view in VIEWS else settings.sharing.following_view
        rows: list = []
        state: dict = {'offset': 0, 'more': False, 'empty': None, 'hidden': [], 'show_hidden': False,
                       'states': {}, 'since': {}}

        with ui.column().classes('w-full gap-2'):
            with ui.row().classes('w-full items-center justify-between gap-2'):
                toggle = ui.toggle(VIEWS, value=view).props('no-caps dense unelevated').classes('view-toggle') \
                    .mark('following-view')
                ui.button('Follow by link', icon='add_link', on_click=self.follow_link_dialog) \
                    .props('flat dense no-caps').mark('following-follow-link')
            search = search_field('Search by name or tag', q, 'following-search')
            said = self._filter_bar(lambda: load())
            waiting = ui.label('').classes('text-sm muted').mark('following-waiting')
        actions = self._tag_actions(lambda t: search.set_value(t), said, lambda: load())

        def characters_query(offset: int = 0, **more: Any) -> CardQuery:
            return CardQuery(**{'filters': self.filters(), 'followed_only': True, 'text': search.value or '',
                                'limit': PAGE + 1, 'offset': offset, **more})

        def creators_query(offset: int = 0, **more: Any) -> PublisherQuery:
            return PublisherQuery(**{'filters': self.filters(), 'followed_only': True, 'text': search.value or '',
                                     'limit': PAGE + 1, 'offset': offset, **more})

        @ui.refreshable
        def results() -> None:
            creators = toggle.value == 'creators'
            hidden = state['hidden']
            if rows and hidden and creators:
                hidden_line(len(hidden))
            if not rows:
                kind, count = state['empty'] or ('none', 0)
                what = 'creator' if creators else 'character'
                if kind == 'none':
                    empty_state('following-empty', 'You don\'t follow any creator yet.',
                                button=('Discover creators', 'travel_explore', lambda: ui.navigate.to('/discover')))
                elif kind == 'search':
                    empty_state('following-empty', f'No {what} matches “{search.value}”.',
                                button=('Clear the search', 'backspace', lambda: search.set_value('')))
                elif kind == 'waiting':
                    empty_state('following-empty', 'Their characters come as their catalogs arrive.',
                                'Nobody sharing them was found yet: the app keeps trying.')
                else:
                    empty_state('following-empty', f'Your filters hide all {plural(count, what)}'
                                f'{" you follow" if creators else ""}.',
                                button=('Edit the filters', 'tune', lambda: self.filter_dialog(reload_all)))
                    if creators and hidden:
                        ui.button('Show them', on_click=show_hidden).props('flat dense no-caps') \
                            .mark('following-show-hidden')
            elif creators:
                with ui.element('div').classes('creator-grid').mark('following-creators'):
                    for row in rows:
                        self._creator_card(row, actions)
            else:
                with ui.element('div').classes('character-grid').mark('following-characters'):
                    for r in rows:
                        self._character_card(r, state['states'][(r.publisher, r.entry.uuid)], actions,
                                             since=state['since'].get(r.publisher))
            if creators and state['show_hidden'] and hidden:
                with ui.element('div').classes('creator-grid').mark('following-hidden-creators'):
                    for row in hidden:
                        self._creator_card(row, actions, hidden=True)
            if state['more']:
                ui.button('Show more', on_click=lambda: load(more=True)).props('flat').mark('following-more')

        def hidden_line(n: int) -> None:
            with ui.row().classes('items-center gap-2 text-sm').mark('following-hidden'):
                ui.label(f'{plural(n, "creator")} you follow {"is" if n == 1 else "are"} hidden by your filters.')
                if not state['show_hidden']:
                    ui.button('Show them', on_click=show_hidden).props('flat dense no-caps') \
                        .mark('following-show-hidden')

        def show_hidden() -> None:
            state['show_hidden'] = True
            results.refresh()

        async def load(more: bool = False) -> None:
            mine = turn()  # (a newer load, begun meanwhile: its list, not this one)
            offset = state['offset'] + PAGE if more else 0
            creators = toggle.value == 'creators'
            hidden: list = []
            if creators:
                found = await sharing.call(sharing.store.publishers, creators_query(offset))
                everyone = await sharing.call(sharing.store.publishers, creators_query(include_hidden=True,
                                                                                       limit=MAX_LISTED))
                shown = {r.publisher for r in await sharing.call(sharing.store.publishers,
                                                                 creators_query(limit=MAX_LISTED))}
                hidden = [r for r in everyone if r.publisher not in shown]
            else:
                found = await sharing.call(sharing.store.cards, characters_query(offset))
                state['states'].update(await self._character_states(found))
            followed = await sharing.call(sharing.store.catalogs, followed_only=True)
            empty = await self._following_empty(creators, characters_query, creators_query, followed) \
                if not found and not more else None
            if mine != turn.last:
                return
            state['offset'], state['more'], state['hidden'], state['empty'] = offset, len(found) > PAGE, hidden, empty
            if not more:
                rows.clear()
            rows.extend(found[:PAGE])
            on_the_way = sum(1 for c in followed if not c.held)
            waiting.text = f'{plural(on_the_way, "catalog")} still on {"its" if on_the_way == 1 else "their"} way.' \
                if on_the_way else ''
            results.refresh()

        async def reload_all() -> None:
            said.text = filters_summary(self.filters())
            await load()

        async def view_changed() -> None:
            chosen = self._settings()
            chosen.sharing.following_view = toggle.value
            self.settings.save(chosen)
            state['show_hidden'] = False
            await changed()

        async def changed() -> None:
            ui.navigate.history.replace(_address('/following', q=search.value or '', view=toggle.value))
            await load()

        search.on_value_change(changed)  # (before any await: a search typed as the page is built isn't missed)
        toggle.on_value_change(view_changed)
        followed = await sharing.call(sharing.store.catalogs, followed_only=True)
        state['since'] = {c.publisher: c.seen_at or c.followed_at or 0 for c in followed}
        await load()
        results()
        for c in followed:  # (shown as new this time; not the next)
            if c.held:
                await sharing.call(sharing.store.set_seen, c.publisher)

        watched = {'key': None}

        def look() -> tuple:
            return tuple((c.publisher, c.seq) for c in sharing.store.catalogs(followed_only=True)) + \
                tuple(sorted((k, f.stage) for k, f in sharing.fetches.items()))

        async def tick() -> None:  # (a catalog arrived, a download went on: here)
            now = look()
            if watched['key'] is None:
                watched['key'] = now
            elif now != watched['key']:
                watched['key'] = now
                await load()
        ui.timer(1.0, tick)

    async def _following_empty(self, creators: bool, characters_query: Callable[..., CardQuery],
                               creators_query: Callable[..., PublisherQuery], followed: Iterable) -> tuple[str, int]:
        """Why Following shows nothing: ('none', 0): you follow no one; ('waiting', 0): their catalogs haven't
        arrived; ('search', 0): none matches the search; ('filters', n): the filters hide the n there are."""
        sharing = self.sharing
        followed = list(followed)
        if not followed:
            return 'none', 0
        everything = Filters(show_nsfw=True)
        if creators:
            count = await sharing.call(sharing.store.count_publishers,
                                       creators_query(filters=everything, include_hidden=True, text=''))
            matching = await sharing.call(sharing.store.count_publishers,
                                          creators_query(filters=everything, include_hidden=True))
        else:
            count = await sharing.call(sharing.store.count_cards, characters_query(filters=everything, text=''))
            matching = await sharing.call(sharing.store.count_cards, characters_query(filters=everything))
            if not count:
                return 'waiting', 0
        if not matching:
            return 'search', 0
        return 'filters', matching

    # --- a creator's catalog -----------------------------------------------------------------------------

    async def creator_page(self, key: str, q: str = '') -> None:
        """A creator: their name and about text at once (their note's), their catalog as it comes (got in the
        background, kept 7 days, or for as long as you follow them); following them, blocking them."""
        if self.sharing is None:
            page_bar('Creator', back='/discover')
            self._unavailable()
            return
        sharing = self.sharing
        turn = _Turns()
        if key == self.own_key():
            ui.navigate.to('/publications')
            return
        if await sharing.call(sharing.store.is_blocked, key):
            page_bar('Blocked creator', back='/discover')
            empty_state('creator-blocked', 'You blocked this creator.',
                        'Unblock them to see their characters again.',
                        button=('Blocked creators', 'block', lambda: ui.navigate.to('/blocked')))
            return
        row = await sharing.call(sharing.store.publisher, key, self.filters())
        if row is None:
            not_found('Creator', '/discover')
            return
        try:  # (their latest catalog, in the background: shown as it comes)
            await sharing.get_catalog(key)
        except SharingError as e:
            ui.notify(str(e), type='negative')
        name = row.name or 'Unknown name'

        async def block() -> None:
            if not await confirm(f'Block {name}?', 'Their catalog goes, and they won\'t show again anywhere. '
                                 'Characters you got from them stay. You can unblock them from the filters '
                                 '(Filter › Blocked creators).', 'Block'):
                return
            await sharing.block(key)
            ui.notify(f'Blocked {name}')
            ui.navigate.to('/discover')

        page_bar(name, back='/discover', menu=[('Block this creator', block, True)])

        def copy_link() -> None:
            info = sharing.store.catalog(key)
            if info is None or not info.held:
                ui.notify('Their catalog isn\'t here yet: their link comes with it.')
                return
            link = cf.CatalogLink(info.catalog_key, key, info.infohash, info.name or '').text()
            ui.run_javascript(f'window.rpCopy({json.dumps(link)})')
            ui.notify('Their link is copied')

        async def follow() -> None:
            try:
                await sharing.follow(key)
            except SharingError as e:
                ui.notify(str(e), type='negative')
                return
            ui.notify(f'Following {name}')
            head.refresh()

        async def unfollow() -> None:
            if not await confirm(f'Stop following {name}?', 'Their catalog goes from this computer, with its '
                                 'pictures, and is no longer shared from here. Characters you got from them stay.',
                                 'Stop following', danger=False):
                return
            await sharing.unfollow(key)
            head.refresh()

        with ui.column().classes('panel gap-2').mark('creator-about'):
            if row.about.strip():
                ui.label(row.about).classes('shared-text').mark('creator-about-text')

            @ui.refreshable
            def head() -> None:
                info = sharing.store.catalog(key)
                held = info is not None and info.held
                current = sharing.catalog_state(key)
                with ui.row().classes('w-full items-center gap-2'):
                    if info is not None and info.followed:
                        ui.button('Unfollow', icon='check', on_click=unfollow).props('outline') \
                            .mark('creator-unfollow')
                    else:
                        ui.button('Follow', icon='person_add', on_click=follow).mark('creator-follow')
                    ui.button('Copy their link', icon='link', on_click=copy_link).props('flat no-caps') \
                        .mark('creator-copy-link')
                icon, text = catalog_text(current, held=held)
                if text:
                    with ui.row().classes('items-center no-wrap gap-2 text-sm').mark('creator-state'):
                        if current is not None and current.running:
                            ui.spinner(size='1.2em')
                        else:
                            ui.icon(icon, size='1.3em', color='negative' if icon == 'error_outline' else 'primary')
                        ui.label(text).classes('break-words')
            head()

        with ui.column().classes('w-full gap-2'):
            search = search_field('Search their characters by name or tag', q, 'creator-search')
            said = self._filter_bar(lambda: cards.refresh())
        actions = self._tag_actions(lambda t: search.set_value(t), said, lambda: cards.refresh())

        @ui.refreshable
        async def cards() -> None:
            mine = turn()  # (a newer list, begun meanwhile: it's drawn, not this one)
            info = sharing.store.catalog(key)
            if info is None or not info.held:
                current = sharing.catalog_state(key)
                if current is None or current.stage in ('unavailable', 'failed'):
                    empty_state('creator-empty', 'Nobody sharing their catalog was found yet: the app keeps trying.',
                                'The creator, and everyone who follows them, may be offline.')
                return
            query = CardQuery(filters=self.filters(), publishers=(key,), text=search.value or '', limit=MAX_LISTED)
            found = await sharing.call(sharing.store.cards, query)
            if not found:
                total = await sharing.call(sharing.store.count_cards, CardQuery(filters=Filters(show_nsfw=True),
                                                                                publishers=(key,)))
                matching = await sharing.call(sharing.store.count_cards, replace(query, filters=Filters(show_nsfw=True)))
                if mine != turn.last:
                    return
                if not total:
                    empty_state('creator-empty', f'{name} hasn\'t published any character yet.')
                elif not matching:
                    empty_state('creator-empty', f'No character matches “{search.value}”.',
                                button=('Clear the search', 'backspace', lambda: search.set_value('')))
                else:
                    empty_state('creator-empty', f'Your filters hide {name}\'s {plural(matching, "character")}.',
                                button=('Edit the filters', 'tune', lambda: self.filter_dialog(reload_all)))
                return
            states = await self._character_states(found)
            if mine != turn.last:
                return
            since = (info.seen_at or info.followed_at or 0) if info.followed else None
            with ui.element('div').classes('character-grid').mark('creator-characters'):
                for r in found:
                    self._character_card(r, states[(r.publisher, r.entry.uuid)], actions, creator=False, since=since)

        async def reload_all() -> None:
            said.text = filters_summary(self.filters())
            await cards.refresh()

        async def changed() -> None:
            ui.navigate.history.replace(_address(f'/creator/{key}', q=search.value or ''))
            await cards.refresh()

        search.on_value_change(changed)  # (before any await: a search typed as the page is built isn't missed)
        await cards()
        if (info := sharing.store.catalog(key)) is not None and info.followed and info.held:
            await sharing.call(sharing.store.set_seen, key)  # (shown as new this time; not the next)

        view: dict = {'key': None}

        def look() -> tuple:
            info = sharing.store.catalog(key)
            current = sharing.catalog_state(key)
            pictures = sum(1 for c in sharing.store.catalog_cards(key) if sharing.picture_path(c.picture)) \
                if info and info.held else 0
            fetches = tuple(sorted((k, f.stage) for k, f in sharing.fetches.items() if k[0] == key))
            return (info.followed if info else None, info.seq if info else None,
                    (current.stage, current.note, round(current.progress, 1)) if current else None, pictures, fetches)

        async def tick() -> None:
            now = look()
            if view['key'] is None:
                view['key'] = now
            elif now != view['key']:
                view['key'] = now
                head.refresh()
                await cards.refresh()
        ui.timer(0.5, tick)

    # --- one character ---------------------------------------------------------------------------------

    async def character_page(self, key: str, uuid: str) -> None:
        """A character in a creator's catalog: its picture, its summary, its details; adding it to your characters
        (or updating it), or, for one of yours, how its file is shared and withdrawing it."""
        if self.sharing is None:
            page_bar('Character', back='/following')
            self._unavailable()
            return
        sharing = self.sharing
        mine = key == self.own_key()
        row = await sharing.call(sharing.store.card, key, uuid)
        if row is None:
            back = '/publications' if mine else f'/creator/{key}'
            page_bar('Character not here', back=back)
            with ui.column().classes('panel gap-1').mark('card-gone'):
                ui.label('This character isn\'t in the catalog here').classes('panel-title')
                ui.label('Its creator may have withdrawn it, or their catalog isn\'t here (open it to get it).') \
                    .classes('muted')
                ui.link('Their catalog', back)
            return
        e = row.entry

        async def block() -> None:
            if not await confirm(f'Block {row.publisher_name}?', 'Their catalog goes, and they won\'t show again '
                                 'anywhere. Characters you got from them stay.', 'Block'):
                return
            await sharing.block(key)
            ui.navigate.to('/discover')

        if mine:
            page_bar(e.title, subtitle='by you', back='/publications')
        else:
            page_bar(e.title, subtitle=f'by {row.publisher_name}', back=f'/creator/{key}',
                     menu=[('Their catalog', lambda: ui.navigate.to(f'/creator/{key}'), False),
                           ('Block this creator', block, True)])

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

        actions = self._tag_actions(lambda t: ui.navigate.to(_address('/following', q=t) if mine else
                                                             _address(f'/creator/{key}', q=t)))
        with panel('Summary'):
            if e.description.strip():
                ui.label(e.description).classes('shared-text').mark('card-description')
            else:
                ui.label('No summary.').classes('muted')
            tag_chips(e.tags, actions, marker='card', limit=cf.MAX_CARD_TAGS)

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
                ui.navigate.to('/publications')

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
                                     '(Settings › Sharing).').classes('break-words')
                if newer and character is not None:  # (replace the one you have, or keep both: you choose)
                    self._new_version_menu(character, record, add)
                    return
                label = 'Download the new version' if newer else 'Add it again' if record else 'Add to my characters'
                ui.button(label, icon='download', on_click=lambda: add()) \
                    .props('flat dense' if record and not newer else '').mark('card-add')
                if record is None:
                    ui.label('Its file comes from those who share it (BitTorrent), and is checked: it must be the one '
                             'its catalog lists. Then it\'s a new character of yours. Those it comes from see this '
                             'computer\'s internet address.').classes('text-sm muted')
                else:
                    ui.label('Added again, it\'s a new character: the one you have stays as it is.') \
                        .classes('text-sm muted')

        async def add(replace: str = '') -> None:
            try:
                sharing.download(row.publisher, e.uuid, languages=browser_languages(), replace=replace)
            except SharingError as error:
                ui.notify(str(error), type='negative')
                return
            shown['asked'] = True  # (what was done: said once it's done)
            await look()
            body.refresh()

        await look()
        body()

        async def tick() -> None:
            fetch = sharing.fetches.get(place)
            if _fetch_key(fetch) != shown['key']:
                await look()
                body.refresh()
            if shown.get('asked') and fetch is not None and fetch.stage == 'done':
                shown['asked'] = False
                ui.notify(fetch.message or 'Done.', type='positive', multi_line=True)  # ("Replaced ... by ...")
        ui.timer(0.5, tick)

    def _new_version_menu(self, character: Character, record: Download,
                          add: Callable[[str], Awaitable[None]]) -> None:
        """A newer version of a card you downloaded: Download the new version ▾, to choose. Replace the character
        you have by it (its conversations go on with it; asked first if you edited it since, as your changes would
        go), or keep both (it's added as another character)."""
        edited = self._edited_since(character, record)

        async def replace() -> None:
            if edited is not False and not await confirm(
                    f'Replace "{character.title}"?',
                    'It\'s replaced by the new version; its conversations go on with it. The version you have can\'t '
                    'be downloaded again: catalogs keep only the latest.', 'Replace',
                    warning='You edited it since you downloaded it: your changes will be lost.' if edited else
                            'If you edited it since you downloaded it, your changes will be lost.'):
                return
            await add(character.id)

        with ui.dropdown_button('Download the new version', icon='download', auto_close=True) \
                .props('no-caps').mark('card-add'):
            with ui.item(on_click=replace).mark('card-replace'), ui.item_section():
                ui.item_label(f'Replace "{character.title}"')
                if edited:
                    ui.item_label('You edited it: your changes will be lost.').props('caption') \
                        .classes('text-negative')
                else:
                    ui.item_label('Its conversations go on with the new version.').props('caption')
            with ui.item(on_click=lambda: add('')).mark('card-keep-both'), ui.item_section():
                ui.item_label('Keep both')
                ui.item_label('Added as another character: this one stays as it is.').props('caption')

    def _edited_since(self, character: Character, record: Download) -> bool | None:
        """Whether a downloaded character was edited since (None: can't be told: downloaded before this was
        kept, or its card can't be made)."""
        if not record.fingerprint or self.card_fingerprint is None:
            return None
        try:
            return self.card_fingerprint(character) != record.fingerprint
        except Exception:  # noqa: BLE001 (a damaged lorebook...: can't tell)
            return None

    def _character(self, character_id: str) -> Character | None:
        if self.characters is None or not character_id:
            return None
        try:
            return self.characters.get(character_id)
        except ValueError:  # (a damaged file)
            return None

    # --- My publications --------------------------------------------------------------------------------

    async def publications_page(self) -> None:
        """Where you publish your own characters: your creator name and about text, your key, your link, where your
        catalog stands; Publish a character; the characters you published, each marked when edited since."""
        page_bar('My publications')
        if self.sharing is None:
            self._unavailable()
            return
        sharing = self.sharing
        me, problem = self._key_or_problem()
        moving = (sharing.folder / 'catalog.sqlite3').exists()
        if moving:
            with ui.row().classes('items-center gap-2 text-sm').mark('published-moving'):
                ui.spinner(size='1.2em')
                ui.label('Moving your characters to your catalog (once, from the way this app shared them '
                         'before)…')
            ui.timer(2, lambda: rebuild_page() if not (sharing.folder / 'catalog.sqlite3').exists() else None)
        if me is None:
            await self._no_key_yet(problem)
            return
        info = await sharing.own_catalog()
        held = info is not None and info.held
        cards = await sharing.call(sharing.store.catalog_cards, me.public_key) if held else []
        await self._profile_panel(me, info, len(cards))
        if not cards:
            empty_state('published-no-cards', 'You haven\'t published any character yet.',
                        button=('Publish a character', 'publish', self.pick_character_dialog))
            return
        sources = await self._sources(cards)
        known: dict[tuple[str, str], bool] = {}
        states: dict[str, tuple] = {}  # (card UUID → what its card shows that can change: its warning, its edit)

        async def look() -> set[str]:
            """What each card shows, again: the UUIDs of those that changed."""
            different = set()
            for c in cards:
                level, text = await self._own_state(c)
                shown = (text if level == 'problem' else '', await self._changed_character(c, sources, known))
                if states.get(c.uuid) != shown:
                    states[c.uuid] = shown
                    different.add(c.uuid)
            return different

        def open_character(character_id: str) -> None:
            ui.navigate.to(f'/characters/{character_id}')

        async def withdraw(c: CardEntry) -> None:
            if not await confirm(f'Withdraw "{c.title}"?', 'Your catalog\'s next version doesn\'t list it: people '
                                 'can no longer download it. Those who have it keep it. Its file is no longer shared '
                                 'from here.', 'Withdraw'):
                return
            try:
                await sharing.withdraw([c.uuid])
            except (SharingError, Rejected) as error:
                ui.notify(str(error), type='negative')
                return
            ui.notify(f'Withdrew "{c.title}"')
            rebuild_page()

        async def publish_again(character_id: str) -> None:
            character = self._character(character_id)
            if character is not None and self.publish_character is not None:
                await self.publish_character(character)

        actions = self._tag_actions(lambda t: ui.navigate.to(_address('/following', q=t)))

        def draw(c: CardEntry) -> None:
            warning, changed = states[c.uuid]
            menu: list[tuple[str, Callable[[], Any], bool]] = []
            if changed is not None:
                menu.append(('Publish again', lambda i=changed[0]: publish_again(i), False))
            if (found := sources.get(c.uuid)) is not None:
                menu.append(('Open the character', lambda i=found[0]: open_character(i), False))
            menu.append(('Withdraw', lambda c=c: withdraw(c), True))
            character_card(
                key=c.uuid, title=c.title, picture=self.picture_url(c.picture), summary=c.description,
                tags=c.tags, state=None, actions=actions,
                badge='Edited since published' if changed is not None else '', warning=warning, menu=menu,
                on_open=lambda c=c: ui.navigate.to(f'/creator/{me.public_key}/{c.uuid}'))

        await look()
        places: dict[str, ui.element] = {}  # (each card in its own place: drawn again alone, when it changed)
        with ui.element('div').classes('character-grid').mark('published-list'):
            for c in cards:
                with ui.element('div').classes('card-place') as places[c.uuid]:
                    draw(c)

        async def tick() -> None:  # (only the cards that changed: the rest, pictures included, isn't drawn again)
            changed = await look()
            for c in cards:
                if c.uuid in changed:
                    places[c.uuid].clear()
                    with places[c.uuid]:
                        draw(c)
        ui.timer(5, tick)

    async def _no_key_yet(self, problem: str) -> None:
        """My publications before there's a creator key: what publishing is; make one, or bring yours."""
        async def make() -> None:
            try:
                self.sharing.create_identity()
            except (IdentityError, OSError) as e:
                ui.notify(f'The key can\'t be made: {e}', type='negative', multi_line=True)
                return
            ui.notify('Your creator key is made. Back it up (Show my key): lost, it can\'t be recovered.',
                      type='positive', multi_line=True)
            rebuild_page()

        async def bring(*, replace: bool) -> None:
            if await self._key_dialog(replace=replace) is not None:
                rebuild_page()

        with ui.column().classes('panel gap-2').mark('publications-no-key'):
            ui.label('Publish your characters').classes('panel-title')
            ui.label('Publishing shares your characters with other people: they find you on Discover, or by your '
                     'link, and follow you. It needs a creator key: it signs what you publish, so that people know '
                     'it\'s yours, and only you can publish new versions or withdraw them.').classes('muted')
            if problem:
                ui.label(problem).classes('text-sm text-negative break-words').mark('publications-key-problem')
                ui.button('Restore it from its backup', icon='settings_backup_restore',
                          on_click=lambda: bring(replace=True)).props('outline').mark('publications-restore-key')
            else:
                with ui.row().classes('gap-2'):
                    ui.button('Make my key', icon='key', on_click=make).mark('publications-make-key')
                    ui.button('I already have one', on_click=lambda: bring(replace=False)).props('flat') \
                        .mark('publications-import-key')
                ui.label('Already have one: from a backup, when moving to a new computer.').classes('text-sm muted')

    async def _profile_panel(self, me: Identity, info: CatalogInfo | None, published: int) -> None:
        """Your creator name and about text (saved with Save: each save sends a new version of your catalog and a
        new note), your key, your link, how many characters you published, where your catalog stands."""
        sharing = self.sharing
        settings = self._settings()
        held = info is not None and info.held
        name = (info.name if held else '') or settings.sharing.publisher_name
        about = (info.about if held else '') or ''

        after_save: list[Callable[[], Awaitable[None]]] = []

        async def save() -> None:
            new_name = (name_field.value or '').strip()
            try:
                await sharing.set_profile(new_name, about_field.value or '')
            except Rejected as e:
                error.text = rejected_text(e)
                return
            except SharingError as e:
                error.text = str(e)
                return
            chosen = self._settings()
            chosen.sharing.publisher_name = new_name
            self.settings.save(chosen)
            error.text = ''
            saved['values'] = (new_name, about_field.value or '')
            save_button.disable()
            ui.notify('Saved: your catalog\'s new version is on its way.')
            for then in after_save:
                await then()

        def edited() -> None:
            save_button.set_enabled(((name_field.value or '').strip(), about_field.value or '') != saved['values'])

        saved = {'values': (name, about)}
        with ui.column().classes('panel gap-2').mark('publications-profile'):
            name_field = ui.input('Creator name', value=name, on_change=edited) \
                .props(f'outlined maxlength={cf.MAX_NAME}').classes('w-full').mark('publications-name')
            about_field = ui.textarea('About you', value=about, on_change=edited,
                                      placeholder='A few words: what you write, how often...') \
                .props(f'outlined autogrow maxlength={cf.MAX_ABOUT_BYTES}').classes('w-full') \
                .mark('publications-about')
            ui.label('Shown with your catalog, before anyone downloads it. Plain text. Names aren\'t unique: your '
                     'key tells you apart.').classes('text-sm muted -mt-3')
            error = ui.label('').classes('text-negative text-sm').mark('publications-error')
            with ui.row().classes('w-full items-center gap-2'):
                save_button = ui.button('Save', icon='save', on_click=save).mark('publications-save')
                save_button.disable()
                ui.button('Show my key', icon='key', on_click=lambda: self._backup_dialog(me)).props('flat no-caps') \
                    .mark('publications-show-key')
                link = await sharing.link() if held else None
                ui.button('Copy my link', icon='link',
                          on_click=lambda: ui.notify('Your link is copied' if link else
                                                     'Your link comes with your first publication')) \
                    .props('flat no-caps').on('click', js_handler=f'() => window.rpCopy({json.dumps(link or "")})') \
                    .mark('publications-copy-link')
                with ui.button(icon='more_vert').props('flat round dense aria-label="More"') \
                        .mark('publications-menu'), ui.menu():
                    ui.menu_item('Use another key', lambda: self._another_key()).mark('menu-use-another-key')
            ui.label(plural(published, 'character') + ' published').classes('text-sm').mark('publications-count')

            if held:  # (where your catalog stands: looked at again every 10 seconds, changed in place when it did)
                shown = {'status': await self._catalog_status()}
                icon, color, text = shown['status']
                with ui.row().classes('items-start no-wrap gap-2 text-sm').mark('publications-status'):
                    status_icon = ui.icon(icon, size='1.3em', color=color)
                    status_text = ui.label(text).classes('break-words').classes(
                        'text-negative' if color == 'negative' else '')

                async def look_again() -> None:
                    now = await self._catalog_status()
                    if now == shown['status']:
                        return
                    shown['status'] = now
                    icon, color, text = now
                    status_icon.set_name(icon).set_text_color(color)
                    status_text.set_text(text)
                    status_text.classes(add='text-negative' if color == 'negative' else '',
                                        remove='' if color == 'negative' else 'text-negative')
                ui.timer(10, look_again)
                after_save.append(look_again)
            if published:  # (none yet: the empty list below offers it)
                ui.button('Publish a character', icon='publish', on_click=self.pick_character_dialog) \
                    .classes('self-start').mark('publications-publish')

    async def _another_key(self) -> None:
        if await self._key_dialog(replace=True) is not None:
            rebuild_page()

    async def _catalog_status(self) -> tuple[str, str, str]:
        """Where your catalog stands, in plain words: (icon, color, text). On how many relays its note is; whether
        its link works (its DHT pointer, put every hour)."""
        sharing = self.sharing
        pointer = await sharing.call(sharing.store.get, 'pointer', {})
        note, deliveries = await sharing.own_note()
        on = sum(1 for d in deliveries if d.state == 'accepted')
        link_works = bool(pointer.get('nodes'))
        parts = []
        if len(deliveries) > 1:
            parts.append(f'on {on} of {len(deliveries)} relays')
        elif deliveries:
            parts.append('on its relay' if on else 'not on its relay yet')
        parts.append('its link works' if link_works else 'its link works once it\'s put on the network (every hour)')
        if on or link_works:
            return 'cloud_done', 'positive', 'Your catalog is online · ' + ' · '.join(parts)
        if note is not None and any(d.may_arrive for d in deliveries):
            return 'cloud_upload', 'primary', 'Your catalog is on its way · ' + ' · '.join(parts)
        return 'error_outline', 'negative', ('Your catalog isn\'t reachable yet: no relay took it, and its link '
                                             'doesn\'t work yet. The app tries again while it runs.')

    async def pick_character_dialog(self) -> None:
        """Publish a character: your characters, to choose one, in their folders, searched (folders_page's picker,
        as for a chat's persona): those published marked, and those edited since; then the publishing popup."""
        section = self.character_section
        if section is None or self.publish_character is None:
            return
        sharing = self.sharing
        me = self.my_key()
        own = {c.uuid: c for c in await sharing.call(sharing.store.catalog_cards, me.public_key)} if me else {}
        marks: dict[str, str] = {}
        known: dict[tuple[str, str], bool] = {}
        for character in section.store.list():
            entry = own.get(character.shared_uuid or '')
            if entry is None:
                continue
            source = await sharing.call(sharing.store.source, entry.uuid)
            changed = await changed_since(character, entry, source, fingerprint=self.card_fingerprint,
                                          export=self.card_export, known=known)
            marks[character.id] = 'Edited since published' if changed else 'Published'
        chosen = await choose_in_folders(section, title='Publish a character', marker='pick-dialog',
                                         question='Which one? Publishing one again makes a new version of it.',
                                         captions=lambda c: [marks[c.id]] if c.id in marks else [],
                                         empty='You have no characters yet.')
        if chosen is not None and not isinstance(chosen, str):
            await self.publish_character(chosen)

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
            ui.label('They let people find your character, and hide it when it isn\'t for them. None is required: '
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
                        ui.link(f'"{entry.title}"', f'/creator/{own}/{entry.uuid}') \
                            .mark('character-published-link')
                        ui.label(f'· {date_text(entry.published_at)}').classes('muted')
                    if shown['changed']:
                        with ui.row().classes('status-line gap-x-2 gap-y-0').mark('character-changed'):
                            ui.label('Edited since published: the published character isn\'t up to date.') \
                                .classes('text-weight-medium')
                            if publish is not None:
                                ui.button('Publish it again', icon='publish', on_click=publish) \
                                    .props('flat dense').mark('character-publish-again')
                    elif shown['changed'] is False:
                        ui.label('The published character is up to date.').classes('muted status-line') \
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
            except Exception:  # (a damaged lorebook...: can't tell)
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
                    ui.label('From a shared character by').classes('muted')
                    ui.link(name, f'/creator/{record.publisher}').mark('character-shared-publisher')
                since()
                if row is not None and row.entry.sha256 != record.sha256:
                    with ui.row().classes('items-center gap-1').mark('character-shared-newer'):
                        ui.label('A newer version is out:').classes('muted')
                        ui.link(f'see it ({date_text(row.entry.published_at)})',
                                f'/creator/{record.publisher}/{record.uuid}')
                elif row is None and info is not None and info.held:
                    ui.label('Its creator withdrew it: it can no longer be downloaded. You keep this character.') \
                        .classes('text-negative break-words').mark('character-shared-withdrawn')
                elif row is not None:
                    ui.link('See it', f'/creator/{record.publisher}/{record.uuid}') \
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
            ui.label('Sharing characters isn\'t available here').classes('panel-title')
            ui.label(self.problem or sentence(runtime_problem())).classes('muted break-words')

    # --- publishing -------------------------------------------------------------------------------

    def creator_name(self) -> str:
        """The name others see your characters under: your catalog's, or the one you'll publish under ('': none
        yet)."""
        me = self.my_key()
        info = self.sharing.store.catalog(me.public_key) if me is not None and self.sharing is not None else None
        if info is not None and info.held and info.name:
            return info.name
        return self._settings().sharing.publisher_name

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
            ui.notify(f'Characters can\'t be shared from this computer: {problem}.', type='negative', multi_line=True)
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
            ui.label(f'Publish "{character.title}"').classes('panel-title')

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
            ui.label('Publishing doesn\'t go through any company: characters go from computer to computer. That doesn\'t '
                     'make you anonymous:')
            with ui.element('ul').classes('wizard-list text-sm'):
                for text in ('Your creator key ties together every character you publish: they\'re all in your catalog.',
                             'Your internet address (IP) is seen by the relays you publish to, and by everyone who '
                             'downloads your catalog or your characters from this computer.',
                             'What you publish stays public: withdrawing a character stops new downloads, but those who '
                             'have it keep it.'):
                    with ui.element('li'):
                        ui.label(text)
            ui.label('Only publish what you have the right to share: nothing illegal, no one else\'s characters without '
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
                ui.label('Your creator key signs your catalog: it\'s how people know your characters are yours, and only '
                         'it can publish new versions of them, or withdraw them. It\'s kept on this computer, and '
                         'never sent anywhere.')
                ui.button('Make my key', icon='key', on_click=make).mark('wizard-make-key')
                ui.label('Or, if you have one already, its backup (it starts with nsec1):').classes('text-sm muted')
                import_field(replace=False)
                navigation()
                return
            ui.label('Your key is made. Its public half, which identifies you:' if state['made'] else
                     'Your creator key. Its public half, which identifies you:').classes('text-sm muted')
            ui.label(key.npub).classes('fingerprint').mark('wizard-npub')
            ui.label('Back it up now. There\'s no "forgot my key": lost, it can\'t be recovered, and you would be a '
                     'new creator, unable to update or withdraw the characters you published.') \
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
            ui.label('When you publish, this computer is the first to have your catalog and the character\'s file: others '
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
                     'only those whose own port is open can get your characters from you.') \
                .classes('text-sm muted -mt-3 ml-12')
            ui.label('You can change these later, in Settings › Sharing.').classes('text-sm muted')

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
                         f'character.').classes('text-sm muted').mark('publish-new-version')
            fields['name'] = ui.input('Character name', value=last.title if last else character.title) \
                .props(f'outlined maxlength={cf.MAX_TITLE}').classes('w-full').mark('publish-name')
            fields['publisher'] = ui.input(
                'Your creator name', value=(info.name if info and info.held else '') or
                settings.sharing.publisher_name or (last.published_name if last else '')) \
                .props(f'outlined maxlength={cf.MAX_NAME}').classes('w-full').mark('publish-publisher')
            ui.label('Your catalog\'s name: shown with all your characters. Names aren\'t unique: your key tells you '
                     'apart.').classes('text-sm muted -mt-3')
            fields['description'] = ui.textarea(
                'Summary', value=character.summary.strip() or (last.description if last else '')) \
                .props(f'outlined autogrow maxlength={cf.MAX_DESCRIPTION_BYTES}').classes('w-full') \
                .mark('publish-description')
            ui.label('What people read before downloading it: the character\'s summary (changed here, it\'s changed '
                     'there too). Its first line shows on its card; the rest on its page.') \
                .classes('text-sm muted -mt-3')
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
            ui.label('Your own rating: NSFW characters only show to those who choose to see them. Its language: '
                     'people can choose to see only characters in the languages they read.').classes('text-sm muted -mt-3')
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
                return failed('Give the character a name.')
            if not publisher:
                return failed('Give your creator name: it\'s shown with your characters.')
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
        if current_path() == '/publications':  # (from Publish a character: its list, with it)
            rebuild_page()
        else:
            ui.navigate.to(f'/creator/{published.catalog.publisher_key}/{published.entry.uuid}')
        return published

    @staticmethod
    async def _beyond_safeguards(character: Character, content: bytes, e: SafeguardError) -> None:
        """Why a character can't be published (its card beyond the safeguards every app checks shared cards
        against), and what can be done about it."""
        if e.what == 'file':
            text = len(png_text_chunks(content).get('chara', ''))
            if text * 2 >= len(content):
                what_to_do = (f'Most of it is its texts and lorebooks ({megabytes(text)}): shorten them, or take a '
                              f'lorebook off the character.')
            else:
                what_to_do = 'Most of it is its picture: choose a smaller one.'
        else:
            what_to_do = 'Choose a smaller picture for the character.'
        with ui.context.client.layout, Dialog() as dialog, ui.card().classes('dialog-card') \
                .mark('publish-beyond-safeguards'):
            ui.label(f'"{character.title}" can\'t be published').classes('panel-title')
            ui.label(f'Its card is too big to share: {e}. Others\' apps would refuse it, so that a shared character can\'t '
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

    # --- Settings › Sharing -----------------------------------------------------------------------

    def _connection(self, settings: Settings, form: Form) -> None:
        sharing = self.sharing
        ui.label('How others reach this computer').classes('step-title mt-2')
        ui.label('Catalogs and characters go from computer to computer (BitTorrent). This one can always connect to others; '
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
                [('error_outline', 'negative', f'Characters can\'t be shared from this computer: {torrent_problem()}.')]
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

    async def _backup_dialog(self, me: Identity) -> None:
        nsec = me.nsec()
        with ui.context.client.layout, Dialog() as dialog, ui.card().classes('dialog-card').mark('key-backup'):
            ui.label('Back up your creator key').classes('panel-title')
            ui.label('Keep this text somewhere safe and private, like a password manager. With it, you can publish as '
                     'yourself again: after reinstalling, or on another computer (My publications › I already have one, '
                     'or ⋮ › Use another key). Lost, it can\'t be recovered: you would be a new creator, unable to '
                     'update or withdraw your characters.').classes('muted')
            ui.label('Whoever has it can publish as you: never give it to anyone.') \
                .classes('text-negative text-weight-bold')
            ui.label('Its public half identifies you (it isn\'t secret, and isn\'t a backup):').classes('text-sm muted')
            ui.label(me.npub).classes('text-sm break-all font-mono').mark('key-backup-npub')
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
            ui.label('Use another creator key' if replace else 'Bring your creator key').classes('panel-title')
            if replace:
                ui.label('Your catalog is signed with your current key: only it can publish new versions of your '
                         'characters, or withdraw them. With another key, you are another creator, with another '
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
            ui.notify(f'Your creator key is now {short_key(result.public_key)}', type='positive')
            return result
        return None

    def settings_panel(self, settings: Settings, form: Form) -> None:
        """The technical part of sharing: the characters and catalogs downloaded (shared in turn, the disk space
        they take), how others reach this computer, the relays. What's shown (the filters) is chosen from the
        sharing pages' Filter button; your creator name and key are in My publications."""
        sharing = self.sharing
        if sharing is None:
            ui.label(f'Sharing characters isn\'t available here. {self.problem or runtime_problem()}') \
                .classes('muted break-words').mark('sharing-unavailable')
            return

        ui.label('Catalogs and characters you download').classes('step-title mt-2')
        share = form.switch(settings.sharing, 'share_downloads', 'Share them in turn').mark('sharing-share-downloads')
        ui.label('While the app runs, others can get the catalogs you follow and the characters you downloaded from '
                 'too (they see this computer\'s internet address). It\'s how they stay available while their '
                 'creator is away. Off, they\'re kept current here, not shared; your characters stay.') \
            .classes('text-sm muted -mt-3 ml-12')

        async def share_changed(e) -> None:
            await sharing.set_share_downloads(bool(e.value))
        share.on_value_change(share_changed)
        ui.label(f'Catalogs here: {size_text(_folder_size(sharing.catalogs_folder) + _folder_size(sharing.pictures))} '
                 f'(at most {megabytes(cf.MAX_CATALOG_BYTES)} each).').classes('text-sm muted') \
            .mark('sharing-disk-space')

        self._connection(settings, form)

        ui.label('Relays').classes('step-title mt-2')
        ui.label('The servers where creators announce their catalogs, and where yours is announced. Several are '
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
                ui.label('None: no creators can be found, nor your catalog announced.').classes('text-sm text-negative')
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

def filters_summary(f: Filters) -> str:
    """Every filter, summed up beside the Filter button: 'NSFW hidden · 2 languages · 3 tags blocked'."""
    parts = ['NSFW shown' if f.show_nsfw else 'NSFW hidden']
    if len(f.languages) == 1:
        parts.append(f'{language_text(f.languages[0])} only')
    elif f.languages:
        parts.append(plural(len(f.languages), 'language'))
    if f.hidden_tags:
        parts.append(f'{plural(len(f.hidden_tags), "tag")} blocked')
    if f.hidden_words:
        parts.append(f'{plural(len(f.hidden_words), "term")} blocked')
    return ' · '.join(parts)


def search_field(placeholder: str, value: str, marker: str) -> ui.input:
    field = ui.input(placeholder=placeholder, value=value) \
        .props('clearable outlined dense debounce=300').classes('w-full').mark(marker)
    with field.add_slot('prepend'):
        ui.icon('search')
    return field


def empty_state(marker: str, message: str, text: str = '', *,
                button: tuple[str, str, Callable[[], Any]] | None = None) -> None:
    """Why a page shows nothing, and what to do about it: (label, icon, handler)."""
    with ui.column().classes('panel gap-2 items-start').mark(marker):
        ui.label(message).classes('panel-title')
        if text:
            ui.label(text).classes('muted')
        if button is not None:
            label, icon, handler = button
            ui.button(label, icon=icon, on_click=handler).props('outline no-caps') \
                .mark(f'{marker}-{label.lower().replace(" ", "-")}')


def _address(path: str, **params: str) -> str:
    text = urlencode({k: v for k, v in params.items() if v})
    return f'{path}?{text}' if text else path


def _folder_size(folder: Path) -> int:
    try:
        return sum(p.stat().st_size for p in folder.rglob('*') if p.is_file())
    except OSError:
        return 0
