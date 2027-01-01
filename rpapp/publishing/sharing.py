"""Card sharing by publishers' catalogs (docs/card-catalogs.md), for the app: publishers' notes from the relays,
following them, getting their catalogs and keeping them current, sharing them in turn, downloading cards, and
publishing this computer's own catalog.

One per data folder, made by the app at startup, if sharing can run on this computer
(publishing.runtime_problem()). In <data folder>/sharing/:

    sharing.sqlite3     what's known (store.py); a new one starts with DEFAULT_RELAYS (Settings changes them)
    catalogs/           the catalogs held, each version in its own folder: <catalog key>/<infohash>/catalog/...
                        (the torrent's files, as received or made here)
    pictures/           the catalogs' pictures as shown: checked, decoded and saved again (<sha256>.webp)
    files/              the card files shared: those published from here, and those downloaded (unless asked
                        not to), named <sha256>.<extension>
    downloading/        card files on their way (emptied when the app starts)

The publisher's key is elsewhere: in the settings folder (identity.py). Their catalog key is derived from it.

**Getting a catalog** (get_catalog(): opening a publisher's page, following them, an update): its latest version
is looked for in the DHT (the pointer), then in their Nostr note, then at the infohash of the link it was
followed by; the first that's newer than the one held is downloaded: its description checked
(check_torrent_files()), then catalog.json and catalog.sig, checked (check_catalog()); then only the pictures of
the cards shown (NSFW ones and those in other languages aren't downloaded, unless they're shown). The pictures
of the last version are put in the new one's folder first: only new ones come. Nobody sharing it: tried
again, for a day after opening the page (as long as they're followed, for those followed).

**Sharing in turn**: the catalogs held (followed, or opened lately) are shared while the app runs, if
`share_downloads` (Settings › Sharing: Share them in turn); this computer's own, always.

**Publishing** (publish(), withdraw(), set_profile()): this computer's catalog is made again with the change,
signed, shared, its DHT pointer put, its note sent. Before the first change, the current catalog of this key is
looked for (made on another computer, or this one before it was restored): its cards are kept.

**While the app runs** (maintain()): the pointer is put again every hour, the note sent again every day;
followed catalogs are checked for updates every 4 hours; followed publishers' notes are sent again to the
relays that lost them, every day; catalogs opened but not followed go 7 days later.

**PUBLIC_PUBLISHING** is True in the releases. Set to False (a version for trying things out), notes only go to
relays on this computer or its network; the others are "held". The tests always run with it False.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shutil
import tempfile
import time
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, TypeVar

from ..cards import CardError, SafeguardError, check_shared_card
from . import catalog_format as cf
from . import identity as keys
from . import moving
from .catalog_format import CardEntry, Catalog, CatalogLink, CatalogNote, Rejected
from .identity import Identity
from .nostr import Event
from .relay import Relay, RelayError, is_local
from .seeder import (
    DEFAULT_TRACKERS,
    FetchError,
    FetchProgress,
    TorrentSession,
    TorrentStatus,
)
from .store import CatalogInfo, Delivery, Download, Filters, SharingStore, fits
from .torrents import card_file

log = logging.getLogger(__name__)

# Tried from Paris in November 2026 (tools/try_relays.py --write): see service.py.
DEFAULT_RELAYS = (
    'wss://relay.damus.io',
    'wss://relay.primal.net',
    'wss://relay.nostr.net',
    'wss://nostr.oxtr.dev',
    'wss://offchain.pub',
    'wss://nostr-pub.wellorder.net',
)
NOTES_DUE_AFTER = 3600          # seconds: opening Shared cards asks the relays again when the last time is older
POINTER_EVERY = 3600            # the DHT pointer, put again (BEP 44: items may go after 2 hours)
NOTE_EVERY = 24 * 3600          # this computer's note, sent again (a new one: relays keep the newest)
UPDATE_EVERY = 4 * 3600         # a followed catalog's pointer, asked again
KEEP_ALIVE_EVERY = 24 * 3600    # followed publishers' notes, sent again where they're missing
TRY_FOR = 24 * 3600             # a catalog nobody shares, opened but not followed: tried again that long
LOOK_AGAIN = (60, 5 * 60, 15 * 60, 30 * 60)  # waits between tries, then every last one
MAINTAIN = 60.0                 # seconds between two looks at what's due
WATCH = 5.0                     # what BitTorrent says, read that often
PICTURES_POLL = 1.0             # pictures downloading: looked at that often
FIND_TIMEOUT = 120.0            # a catalog's torrent: nobody sharing it found by then, the next place is tried
STALL_TIMEOUT = 120.0           # nothing more of catalog.json received for that long: the same
NOTES_PAGE = 500
NOTES_PAGES = 20
RETRY_AFTER = (60, 5 * 60, 30 * 60, 2 * 3600, 6 * 3600)  # a note that didn't arrive, sent again after these

PUBLIC_PUBLISHING = True
HELD = ('Not sent: this version of the app only publishes to relays on this computer or its network (a version '
        'for trying things out).')
TRY_LATER = ('rate-limited:', 'error:')

T = TypeVar('T')


class SharingError(Exception):
    """Publishing (or following...) can't be done: the message says why, in plain words."""


class NoCatalogFound(SharingError):
    """Publishing for the first time from here, and no catalog of this key was found: making a new one would
    drop the cards published elsewhere with it, if there are any. publish(..., new_catalog=True) makes it."""


@dataclass(frozen=True, slots=True)
class PublicationDraft:
    """What the user writes to publish a card (the rest comes from the file and the key)."""
    publisher_name: str
    card_name: str
    card_description: str = ''
    card_tags: tuple[str, ...] = ()
    card_format: str = 'chara_card_v2'          # the card's `spec`: what this app exports
    content_rating: Literal['sfw', 'nsfw'] = 'sfw'
    language: str | None = None                 # a BCP-47 tag ('en', 'fr-CA'): its language is kept


@dataclass(frozen=True, slots=True)
class Published:
    action: Literal['new_card', 'new_version', 'resumed']   # resumed: the same as published already
    entry: CardEntry
    catalog: Catalog


@dataclass
class CatalogGet:
    """Getting a publisher's catalog, while it runs and once it's over (until the app stops)."""
    catalog_key: str
    publisher: str | None                 # None: a link without it, until the catalog says
    stage: Literal['looking', 'downloading', 'ready', 'unavailable', 'failed'] = 'looking'
    note: str = ''                        # what's going on, for people
    error: str = ''                       # failed: why
    progress: float = 0.0                 # downloading: catalog.json's
    updated: bool = False                 # ready: a newer catalog came (else: the one held is the latest)
    tries: int = 0                        # looks made so far
    follow: bool = False                  # (a link followed: followed once it's known whose)
    link_infohash: str | None = None
    link_name: str = ''
    until: float | None = None            # nobody sharing it: tried again until then (None: always)
    task: asyncio.Task | None = field(default=None, repr=False)

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()


@dataclass
class Fetch:
    """A card's download, while it runs and once it's over (until the app stops)."""
    publisher: str
    uuid: str
    stage: Literal['looking', 'downloading', 'adding', 'done', 'failed'] = 'looking'
    progress: float = 0.0
    peers: int = 0
    note: str = ''
    error: str = ''
    character_id: str = ''
    message: str = ''
    languages: tuple[str, ...] = ()
    replace: str = ''  # the character this version replaces, updated in place ('': added as another)
    task: asyncio.Task | None = field(default=None, repr=False)

    @property
    def running(self) -> bool:
        return self.stage not in ('done', 'failed')


# Adds a card file as a character: (file name, content, the user's languages, replace=the id of a character to
# update in place instead, or '') → (character id, what was done, its card's fingerprint as added). Called on the
# event loop, like the app's own Import.
Importer = Callable[..., tuple[str, str, str]]


class Sharing:
    def __init__(self, data_dir: str | Path, *, key_file: str | Path | None = None,
                 default_relays: Iterable[str] = DEFAULT_RELAYS, session: TorrentSession | None = None,
                 public_publishing: bool | None = None) -> None:
        self.folder = Path(data_dir) / 'sharing'
        self.files = self.folder / 'files'
        self.downloading = self.folder / 'downloading'
        self.catalogs_folder = self.folder / 'catalogs'
        self.pictures = self.folder / 'pictures'
        self.key_file = Path(key_file) if key_file else self.folder / keys.KEY_FILE_NAME
        self.public_publishing = PUBLIC_PUBLISHING if public_publishing is None else public_publishing
        self.store = SharingStore(self.folder / 'sharing.sqlite3')
        if self.store.created and moving.old_database(self.folder) is None:  # (else: the old one's, by move())
            for url in default_relays:
                self.store.add_relay(url)
        self.session = session or TorrentSession()
        self.find_timeout, self.stall_timeout = FIND_TIMEOUT, STALL_TIMEOUT  # (shorter in tests)
        self.dht_timeout: float | None = None   # (the session's, unless set: tests)
        self.look_again = LOOK_AGAIN
        self.filters = Filters()                 # which cards are shown: the app sets it (set_filters())
        self.share_downloads = True              # Settings › Sharing (set_share_downloads())
        self.importer: Importer | None = None
        self.gets: dict[str, CatalogGet] = {}    # catalog key → getting it
        self.fetches: dict[tuple[str, str], Fetch] = {}
        self.seeding_problems: dict[str, str] = {}  # card file name → why it isn't shared
        self.bad_pictures: set[str] = set()      # pictures that aren't (refused: the card is shown without)
        self.notes_progress: dict[str, int] = {}
        self.notes_error = ''
        self.notes_relays: tuple[str, ...] = ()   # the relays the last look asked
        self.notes_answered: set[str] = set()     # ... those of them that answered
        self.notes_started_at: float | None = None
        self.notes_finished_at: float | None = None
        self._notes_task: asyncio.Task | None = None
        self._notes_again = False                # (another look asked for while one runs: refresh_notes())
        self._files_lock = asyncio.Lock()
        self._own_lock = asyncio.Lock()          # (this computer's catalog changes one change at a time)
        self._note_lock = asyncio.Lock()         # (and its notes are made one at a time: each after the last)
        self._pending_pictures: set[str] = set() # publishers whose wanted pictures aren't all here
        self._card_torrents: dict[str, str] = {} # infohash → file name: the card files shared (not catalogs)
        self.relay_timeout = 20.0
        self._background: set[asyncio.Task] = set()
        self._loops: list[asyncio.Task] = []

    async def call(self, function: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """A store call (or any that waits on the disk), in a thread."""
        return await asyncio.to_thread(function, *args, **kwargs)

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task

    # --- the publisher's key ----------------------------------------------------------------------

    def identity(self) -> Identity | None:
        return keys.load_identity(self.key_file)

    def create_identity(self, *, replace: bool = False) -> Identity:
        """A new publisher key, made here: it has no catalog anywhere yet (none is looked for before its first)."""
        made = keys.create_identity(self.key_file, replace=replace)
        self.store.set('made_here', made.public_key)
        return made

    def import_identity(self, text: str, *, replace: bool = False) -> Identity:
        return keys.import_identity(self.key_file, text, replace=replace)

    def own_key(self) -> str | None:
        try:
            me = self.identity()
        except keys.IdentityError:
            return None
        return me.public_key if me else None

    # --- notes: who publishes -----------------------------------------------------------------------

    @property
    def notes_running(self) -> bool:
        return self._notes_task is not None and not self._notes_task.done()

    def notes_due(self, *, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return not self.notes_running and (self.notes_finished_at is None
                                           or now - self.notes_finished_at > NOTES_DUE_AFTER)

    def refresh_notes(self, *, again: bool = False) -> asyncio.Task:
        """Ask the relays read for publishers' notes, in the background; the one running already, if there's one
        (`again`, asked by someone, as Reload: another after it, for the notes sent since it began). A followed
        publisher whose note says their catalog is newer: it's got."""
        if self.notes_running:
            if again and not self._notes_again:
                self._notes_again = True
                self._notes_task.add_done_callback(lambda _: self._refresh_again())
            return self._notes_task
        self.notes_progress, self.notes_error, self.notes_answered = {}, '', set()
        self.notes_started_at = time.time()
        self._notes_task = asyncio.create_task(self._refresh_notes())
        return self._notes_task

    def _refresh_again(self) -> None:
        self._notes_again = False
        self.refresh_notes()

    async def _refresh_notes(self) -> int:
        try:
            relays = [r.url for r in await self.call(self.store.relays) if r.read]
            self.notes_relays = tuple(relays)
            counts = await asyncio.gather(*(self._notes_from(url) for url in relays))
            await self._updates_from_notes()
            return sum(counts)
        except Exception as e:  # (a bug, or the disk: said on the page rather than lost)
            log.exception('Asking for publishers\' notes failed')
            self.notes_error = str(e) or type(e).__name__
            return 0
        finally:
            self.notes_finished_at = time.time()

    async def _notes_from(self, url: str, *, authors: Iterable[str] | None = None) -> int:
        """One relay's notes (those of `authors` only, if given), checked, the newest of each publisher kept.
        How many were new."""
        flt = cf.note_filter(limit=NOTES_PAGE, **({'authors': list(authors)} if authors is not None else {}))
        kept, seen = 0, 0
        try:
            async with Relay(url, timeout=self.relay_timeout) as relay:
                until = None
                for _ in range(NOTES_PAGES):
                    page = await relay.query([{**flt, **({'until': until} if until else {})}], max_events=NOTES_PAGE)
                    for data in page:
                        try:
                            note = cf.check_note(data, blocked=await self.call(self.store.blocked_keys))
                        except Rejected:
                            continue
                        kept += await self.call(self.store.save_note, note)
                    seen += len(page)
                    self.notes_progress[url] = seen
                    oldest = min((d.get('created_at', 0) for d in page if isinstance(d, dict)), default=None)
                    if len(page) < NOTES_PAGE or oldest is None or oldest == until:
                        break
                    until = oldest
            await self.call(self.store.relay_result, url, error=None)
            if authors is None:
                self.notes_answered.add(url)
        except RelayError as e:
            await self.call(self.store.relay_result, url, error=str(e))
        return kept

    async def _updates_from_notes(self) -> None:
        for info in await self.call(self.store.catalogs, followed_only=True):
            note = await self.call(self.store.note, info.publisher)
            if note is not None and (info.seq is None or note.seq > info.seq):
                self._start_get(info.catalog_key, info.publisher, followed=True)

    # --- publishers and their catalogs ----------------------------------------------------------------

    async def get_catalog(self, publisher: str) -> CatalogGet:
        """Get a publisher's latest catalog, in the background (its note, or a link followed, said where):
        CatalogGet says how far it is. The one running already, if there's one. Their catalog is kept for 7
        days (KEEP_OPENED), or for as long as they're followed."""
        if await self.call(self.store.is_blocked, publisher):
            raise SharingError('You blocked this creator.')
        note = await self.call(self.store.note, publisher)
        info = await self.call(self.store.catalog, publisher)
        key = info.catalog_key if info else note.catalog_key if note else None
        if key is None:
            raise SharingError('Nothing says where this creator\'s catalog is: their note isn\'t here.')
        try:
            await self.call(self.store.open_catalog, publisher, key)
        except ValueError:
            raise SharingError('This creator\'s note names another catalog key than theirs.') from None
        return self._start_get(key, publisher, followed=info.followed if info else False)

    async def follow(self, publisher: str) -> CatalogGet:
        """Follow a publisher: their catalog is kept current and shared in turn; got now if it isn't here (and
        tried again for as long as they're followed, if nobody shares it)."""
        got = await self.get_catalog(publisher)
        await self.call(self.store.follow, publisher, True)
        got.until = None
        return got

    async def unfollow(self, publisher: str) -> None:
        """No longer follow a publisher: their catalog goes, with its pictures, and is no longer shared. Cards
        downloaded stay, as characters."""
        info = await self.call(self.store.catalog, publisher)
        if info is None or publisher == self.own_key():
            return
        await self._forget(info)

    async def follow_link(self, text: str) -> CatalogGet:
        """Follow a publisher by their catalog link (Rejected if it isn't one). Their catalog is got as from
        their page; followed once it's known whose it is (links without the publisher's key: once their
        catalog is here)."""
        link = cf.parse_link(text)
        if link.publisher_key is not None:
            if await self.call(self.store.is_blocked, link.publisher_key):
                raise SharingError('You blocked this creator.')
            try:
                await self.call(self.store.open_catalog, link.publisher_key, link.catalog_key,
                                link_infohash=link.infohash, link_name=link.name)
            except ValueError:
                raise SharingError('This link\'s catalog key isn\'t the one this creator uses: it isn\'t theirs.') \
                    from None
            await self.call(self.store.follow, link.publisher_key, True)
        got = self._start_get(link.catalog_key, link.publisher_key, link=link, followed=True)
        got.follow, got.until = True, None
        return got

    def catalog_state(self, publisher: str) -> CatalogGet | None:
        """How getting their catalog goes, this time the app runs (None: it wasn't asked for)."""
        info = self.store.catalog(publisher)
        if info is not None:
            return self.gets.get(info.catalog_key)
        return next((g for g in self.gets.values() if g.publisher == publisher), None)

    def _start_get(self, key: str, publisher: str | None, *, link: CatalogLink | None = None,
                   followed: bool | None = None) -> CatalogGet:
        """(On the event loop: it makes a task. `followed`: whether the publisher is, if known.)"""
        got = self.gets.get(key)
        if got is not None and got.running:
            return got
        got = CatalogGet(catalog_key=key, publisher=publisher, until=time.time() + TRY_FOR,
                         link_infohash=link.infohash if link else None, link_name=link.name if link else '')
        if followed:
            got.until = None
        got.task = asyncio.create_task(self._get(got))
        self.gets[key] = got
        return got

    async def _get(self, got: CatalogGet) -> None:
        tries = 0
        try:
            while True:
                if await self._get_once(got):
                    return
                if got.until is not None and time.time() > got.until:
                    got.note = 'Nobody shared it for a day: open their page again to try again.'
                    return
                wait = self.look_again[min(tries, len(self.look_again) - 1)]
                tries += 1
                await asyncio.sleep(wait)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # (a bug, or the disk: said on the page rather than lost)
            log.exception('Getting the catalog %s failed', got.catalog_key)
            got.stage, got.error = 'failed', f'It couldn\'t be got: {e}'

    async def _get_once(self, got: CatalogGet) -> bool:
        """One look for the latest catalog, and its download: whether it's over (the latest is here)."""
        got.stage, got.note, got.progress = 'looking', 'Looking for their catalog…', 0.0
        got.tries += 1
        info = await self.call(self.store.catalog, got.publisher) if got.publisher else None
        held_seq = info.seq if info else None
        held_infohash = info.infohash if info else None
        newer_missed = False  # (a newer version known to be out, that nobody was found sharing)
        for infohash, seq, where in await self._candidates(got, info):
            if infohash == held_infohash or (seq is not None and held_seq is not None and seq <= held_seq):
                continue
            outcome = await self._try_catalog(got, infohash, seq, where)
            if outcome == 'done':
                got.stage, got.updated = 'ready', True
                got.note = ''
                return True
            newer_missed = newer_missed or (outcome == 'not_found' and seq is not None)
        if info is not None and info.held and not newer_missed:
            got.stage, got.note = 'ready', ''
            return True
        if info is not None and info.held:  # (the one held stays; the newer one is looked for again)
            got.stage, got.note = 'unavailable', 'Nobody sharing a newer version was found: the app keeps trying.'
            return False
        got.stage = 'unavailable'
        got.note = ('Nobody sharing it was found: its creator, and those who follow them, may be away. The app '
                    'keeps trying.')
        return False

    async def _candidates(self, got: CatalogGet, info: CatalogInfo | None) -> list[tuple[str, int | None, str]]:
        """Where the latest catalog may be: (infohash, seq or None, where it's said), the DHT pointer first, then
        the note, then the link."""
        found: list[tuple[str, int | None, str]] = []
        if self.session.dht:
            item = await self.session.get_item(bytes.fromhex(got.catalog_key), cf.SALT.encode(),
                                               **({'timeout': self.dht_timeout} if self.dht_timeout else {}))
            if got.publisher:
                await self.call(self.store.set_checked, got.publisher)
            if item is not None:
                try:
                    pointer = cf.read_pointer(item.value)
                    found.append((pointer.infohash, pointer.seq, 'pointer'))
                except Rejected:
                    log.info('A catalog pointer that isn\'t one: %s', got.catalog_key)
        if got.publisher:
            held = info.seq if info else None
            note = await self.call(self.store.note, got.publisher)
            # (the relays asked for their newest note: when none is here, when the one here isn't newer than the
            # catalog held, or when it led nowhere before; not when the pointer says where the newest is)
            stale = note is None or (held is not None and note.seq <= held) or got.tries > 1
            if stale and not any(seq is not None and (held is None or seq > held) for _, seq, _ in found):
                await self._notes_of(got.publisher)
                note = await self.call(self.store.note, got.publisher)
            if note is not None and note.catalog_key == got.catalog_key:
                found.append((note.infohash, note.seq, 'note'))
        link = got.link_infohash or (info.link_infohash if info else None)
        if link:
            found.append((link, None, 'link'))
        seen: set[str] = set()
        return [c for c in found if not (c[0] in seen or seen.add(c[0]))]

    async def _try_catalog(self, got: CatalogGet, infohash: str, seq: int | None, where: str) -> str:
        """Download a catalog by its infohash, and check it: 'done' (it's the one held now), 'not_found' (nobody
        sharing it), or 'refused' (not a valid catalog: deleted)."""
        folder = self.catalogs_folder / got.catalog_key / infohash
        session = self.session
        session.add_partial(folder, infohash=infohash, want=[cf.JSON_NAME, cf.SIGNATURES_NAME])
        keep = False
        try:
            started = time.monotonic()
            while (files := session.torrent_files(infohash)) is None:
                if error := session.torrent_error(infohash):
                    log.info('Catalog %s: %s', infohash, error)
                    return 'not_found'
                if time.monotonic() - started > self.find_timeout:
                    log.info('Catalog %s (from the %s): nobody sharing it found', infohash, where)
                    return 'not_found'
                await asyncio.sleep(PICTURES_POLL / 4)
            try:
                cf.check_torrent_files(session.torrent_name(infohash) or '', files)
            except Rejected as e:
                log.warning('A catalog\'s torrent refused (%s, from the %s): %s', infohash, where, e)
                return 'refused'
            got.stage, got.note = 'downloading', 'Downloading their catalog…'
            info = await self.call(self.store.catalog, got.publisher) if got.publisher else None
            if info is not None and info.infohash and await asyncio.to_thread(
                    _reuse_pictures, self.catalogs_folder / got.catalog_key / info.infohash, folder, files):
                session.recheck(infohash)
            wanted = {cf.JSON_NAME, cf.SIGNATURES_NAME}
            changed, received = time.monotonic(), -1
            while not wanted <= session.completed_files(infohash):
                if error := session.torrent_error(infohash):
                    log.info('Catalog %s: %s', infohash, error)
                    return 'not_found'
                status = session.status(infohash)
                done = int(status.progress * 1000) if status else 0
                if done != received:
                    received, changed = done, time.monotonic()
                elif time.monotonic() - changed > self.stall_timeout:
                    return 'not_found'
                got.progress = status.progress if status else 0.0
                await asyncio.sleep(PICTURES_POLL / 4)
            root = folder / cf.TORRENT_NAME
            data = await asyncio.to_thread((root / cf.JSON_NAME).read_bytes)
            signatures = await asyncio.to_thread((root / cf.SIGNATURES_NAME).read_bytes)
            try:
                catalog = cf.check_catalog(data, signatures, catalog_key=got.catalog_key, publisher_key=got.publisher,
                                           held_seq=info.seq if info else None,
                                           blocked=await self.call(self.store.blocked_keys))
                if where == 'pointer' and seq is not None and catalog.seq != seq:
                    raise Rejected('pointer_mismatch', f'{catalog.seq}, the pointer says {seq}')
                cf.check_contents(catalog, [p for p, _ in files])
            except Rejected as e:
                log.warning('A catalog refused (%s, from the %s): %s', infohash, where, e)
                return 'refused'
            publisher = catalog.publisher_key
            if got.publisher is None:  # (a link without the publisher's key: now it's known)
                if await self.call(self.store.is_blocked, publisher):
                    return 'refused'
                await self.call(self.store.open_catalog, publisher, got.catalog_key,
                                link_infohash=got.link_infohash, link_name=got.link_name)
                if got.follow:
                    await self.call(self.store.follow, publisher, True)
                got.publisher = publisher
                info = await self.call(self.store.catalog, publisher)
            description = session.info_section(infohash) or b''
            old = info.infohash if info else None
            await self.call(self.store.save_catalog, catalog, infohash=infohash, info=description)
            keep = True
            if old and old != infohash:
                await self._drop_version(got.catalog_key, old)
            await self._want_pictures(publisher)  # (a catalog not shared in turn goes once they're here)
            if not self._share_catalog(publisher) and publisher not in self._pending_pictures:
                await session.remove(infohash)
            await self._tidy_files()
            return 'done'
        finally:
            if not keep:
                await session.remove(infohash, delete_files=True)
                await asyncio.to_thread(shutil.rmtree, folder, True)

    async def _drop_version(self, key: str, infohash: str) -> None:
        await self.session.remove(infohash)
        await asyncio.to_thread(shutil.rmtree, self.catalogs_folder / key / infohash, True)

    def _share_catalog(self, publisher: str) -> bool:
        """Whether a catalog held is shared from here: this computer's own, always; others', while
        share_downloads."""
        return publisher == self.own_key() or self.share_downloads

    async def _forget(self, info: CatalogInfo) -> None:
        """A catalog no longer wanted (unfollowed, expired, blocked): it goes, with its files."""
        got = self.gets.pop(info.catalog_key, None)
        if got is not None and got.task is not None and not got.task.done():
            got.task.cancel()
        if info.infohash:
            await self.session.remove(info.infohash)
        await self.call(self.store.forget_catalog, info.publisher)
        await asyncio.to_thread(shutil.rmtree, self.catalogs_folder / info.catalog_key, True)
        self._pending_pictures.discard(info.publisher)
        await self._tidy_pictures()
        await self._tidy_files()

    async def block(self, publisher: str) -> None:
        """Block a publisher: their note and catalog go, and their card files are no longer shared from here
        (characters had from them stay)."""
        info = await self.call(self.store.catalog, publisher)
        row = await self.call(self.store.publisher, publisher)
        await self.call(self.store.block, publisher, name=row.name if row else '')
        if info is not None:
            await self._forget(info)

    async def unblock(self, publisher: str) -> None:
        await self.call(self.store.unblock, publisher)
        self._spawn(self._notes_of(publisher))

    async def _notes_of(self, publisher: str) -> None:
        """A publisher's note, asked of the relays read."""
        relays = [r.url for r in await self.call(self.store.relays) if r.read]
        await asyncio.gather(*(self._notes_from(url, authors=[publisher]) for url in relays))

    # --- pictures -----------------------------------------------------------------------------------

    def picture_path(self, sha256: str | None) -> Path | None:
        """A card's picture, as shown (checked, saved again), if it's here."""
        if not sha256:
            return None
        path = self.pictures / f'{sha256}.webp'
        return path if path.is_file() else None

    async def set_filters(self, filters: Filters) -> None:
        """Which cards are shown (Settings): the pictures of those shown now are downloaded."""
        self.filters = filters
        for info in await self.call(self.store.catalogs):
            if info.held:
                await self._want_pictures(info.publisher)

    async def _want_pictures(self, publisher: str) -> None:
        """Ask for the pictures of a catalog's cards shown that aren't here yet."""
        info = await self.call(self.store.catalog, publisher)
        if info is None or not info.infohash:
            return
        own = publisher == self.own_key()
        wanted = {c.picture for c in await self.call(self.store.catalog_cards, publisher)
                  if c.picture and (own or fits(c, self.filters)) and c.picture not in self.bad_pictures
                  and not (self.pictures / f'{c.picture}.webp').is_file()}
        if not wanted:
            return
        if info.infohash not in self.session.sharing():
            if (description := await self.call(self.store.catalog_torrent, publisher)) is None:
                return
            self.session.add_partial(self.catalogs_folder / info.catalog_key / info.infohash, info=description[1],
                                     want=[cf.JSON_NAME, cf.SIGNATURES_NAME])
        self.session.want_files(info.infohash, [f'{cf.PICTURES}/{sha}.webp' for sha in wanted])
        self._pending_pictures.add(publisher)
        self._start_loops()

    async def _tend_pictures(self) -> None:
        """Pictures that came: checked, saved again as shown. A catalog not shared from here goes from the
        session once they're all here."""
        for publisher in list(self._pending_pictures):
            info = await self.call(self.store.catalog, publisher)
            if info is None or not info.infohash:
                self._pending_pictures.discard(publisher)
                continue
            own = publisher == self.own_key()
            cards = await self.call(self.store.catalog_cards, publisher)
            wanted = {c.picture for c in cards if c.picture and (own or fits(c, self.filters))
                      and c.picture not in self.bad_pictures}
            done = self.session.completed_files(info.infohash)
            root = self.catalogs_folder / info.catalog_key / info.infohash / cf.TORRENT_NAME
            left = set()
            for sha in wanted:
                if (self.pictures / f'{sha}.webp').is_file():
                    continue
                if f'{cf.PICTURES}/{sha}.webp' not in done:
                    left.add(sha)
                    continue
                await asyncio.to_thread(self._show_picture, root / cf.PICTURES / f'{sha}.webp', sha)
            if not left:
                self._pending_pictures.discard(publisher)
                if not self._share_catalog(publisher):
                    await self.session.remove(info.infohash)

    def _show_picture(self, path: Path, sha256: str) -> None:
        try:
            shown = cf.check_picture(path.read_bytes(), sha256)
        except (Rejected, OSError) as e:
            log.info('A catalog\'s picture refused (%s): %s', sha256, e)
            self.bad_pictures.add(sha256)
            return
        self.pictures.mkdir(parents=True, exist_ok=True)
        _write_atomically(self.pictures / f'{sha256}.webp', shown)

    async def _tidy_pictures(self) -> None:
        in_use = await self.call(self.store.pictures_in_use)
        if self.pictures.is_dir():
            for path in await asyncio.to_thread(lambda: list(self.pictures.iterdir())):
                if path.suffix == '.webp' and path.stem not in in_use:
                    await asyncio.to_thread(path.unlink, True)

    # --- publishing ---------------------------------------------------------------------------------

    def catalog_key(self) -> cf.CatalogKey | None:
        try:
            me = self.identity()
        except keys.IdentityError:
            return None
        return cf.catalog_key(me.secret) if me else None

    async def own_catalog(self) -> CatalogInfo | None:
        key = self.own_key()
        return await self.call(self.store.catalog, key) if key else None

    async def publish(self, draft: PublicationDraft, content: bytes, *, card_uuid: str, picture: bytes | None = None,
                      source: tuple[str, str] | None = None, new_catalog: bool = False) -> Published:
        """Publish a card file (a new card, or a new version of the one with that UUID) in this computer's
        catalog, and share it. `picture`: the card's picture for the catalog (any picture: made into the
        catalog's WebP); None: a PNG card's own, or the last version's. `source`: the character it's published
        from, and its card's fingerprint. Rejected if the card breaks a rule of the format (a title too long...);
        NoCatalogFound the first time, if this key's catalog isn't found (new_catalog: make a new one);
        SharingError if it can't be done."""
        me = self._me()
        await shared_card_or_error(content, doing='published')
        file = await asyncio.to_thread(card_file, content)
        made_picture = None
        if picture is not None or file.extension == 'png':
            try:
                made_picture = await asyncio.to_thread(cf.make_picture, picture if picture is not None else content)
            except ValueError:
                if picture is not None:
                    raise SharingError('Its picture isn\'t one this app can read (try PNG, JPEG or WebP).') from None
        async with self._own_lock:
            current = await self._current_own(me, new_catalog=new_catalog)
            entries = {c.uuid: c for c in current.cards} if current else {}
            last = entries.get(card_uuid)
            pictures = await asyncio.to_thread(self._own_pictures, current)
            sha = None
            if made_picture is not None:
                sha = hashlib.sha256(made_picture).hexdigest()
                pictures[sha] = made_picture
            elif last is not None:
                sha = last.picture
            entry = CardEntry(
                uuid=card_uuid, title=draft.card_name, published_name=draft.publisher_name,
                published_at=max(int(time.time()), (last.published_at + 1) if last else 0),
                rating=draft.content_rating, spec=draft.card_format, sha256=file.sha256, size=file.size,
                extension=file.extension, infohash=file.infohash, description=draft.card_description,
                tags=tuple(draft.card_tags), language=draft.language, trackers=DEFAULT_TRACKERS, picture=sha)
            unchanged = last is not None and _same(last, entry) and current.publisher_name == \
                cf.tidy(draft.publisher_name).strip()
            async with self._files_lock:
                await asyncio.to_thread(_keep_file, self.files, file.name, file.sha256, content)
                await self.call(self.store.save_torrent, file.infohash, file.sha256, file.name, file.metainfo())
            if source is not None:
                await self.call(self.store.record_source, card_uuid, *source)
            if unchanged:
                await self._share_own(me)
                await self._tidy_files()
                return Published('resumed', last, current)
            entries[card_uuid] = entry
            try:
                catalog = await self._make_own(me, list(entries.values()), name=draft.publisher_name,
                                               about=current.about if current else '', pictures=pictures,
                                               previous=current)
            finally:
                await self._tidy_files()  # (its file shared: or not, if it was refused)
        made = catalog.card(card_uuid)
        return Published('new_version' if last else 'new_card', made, catalog)

    async def withdraw(self, uuids: Iterable[str]) -> Catalog:
        """Withdraw cards from this computer's catalog: its next version doesn't list them (those who have them
        keep them), and their files are no longer shared from here."""
        me = self._me()
        gone = set(uuids)
        async with self._own_lock:
            current = await self._current_own(me, new_catalog=False)
            if current is None or not gone & {c.uuid for c in current.cards}:
                raise SharingError('Those cards aren\'t in your catalog.')
            pictures = await asyncio.to_thread(self._own_pictures, current)
            catalog = await self._make_own(me, [c for c in current.cards if c.uuid not in gone],
                                           name=current.publisher_name, about=current.about, pictures=pictures,
                                           previous=current)
        await self._tidy_files()
        return catalog

    async def set_profile(self, name: str, about: str) -> Catalog:
        """The name and the about text of this computer's catalog (and its note): a new version of it."""
        me = self._me()
        async with self._own_lock:
            current = await self._current_own(me, new_catalog=True)
            pictures = await asyncio.to_thread(self._own_pictures, current)
            return await self._make_own(me, list(current.cards) if current else [], name=name, about=about,
                                        pictures=pictures, previous=current)

    def _me(self) -> Identity:
        me = self.identity()
        if me is None:
            raise SharingError('You need a creator key to publish: make one in My publications.')
        if problem := torrent_problem():
            raise SharingError(f'Cards can\'t be shared from this computer: {problem}.')
        return me

    async def _current_own(self, me: Identity, *, new_catalog: bool) -> Catalog | None:
        """This key's current catalog: the one held, or the one found (the DHT pointer, then the note: made on
        another computer, or here before a restore). None: there's none, and `new_catalog` says to start one."""
        key = cf.catalog_key(me.secret)
        info = await self.call(self.store.catalog, me.public_key)
        if (info is None or not info.held) and await self.call(self.store.get, 'made_here') == me.public_key:
            return None  # (a key made here: there's no catalog of it anywhere)
        if info is None or not info.held:
            await self.call(self.store.open_catalog, me.public_key, key.hex)
            got = self._start_get(key.hex, me.public_key)
            got.until = time.time()  # (one look: not tried again)
            if got.task is not None:
                await asyncio.shield(got.task)
            info = await self.call(self.store.catalog, me.public_key)
            if info is not None and info.held:  # (found: its pictures too, before it's made again)
                deadline = time.monotonic() + self.stall_timeout
                while me.public_key in self._pending_pictures and time.monotonic() < deadline:
                    await self._tend_pictures()
                    await asyncio.sleep(PICTURES_POLL / 4)
        if info is not None and info.held:
            return await asyncio.to_thread(self._read_own, info)
        if not new_catalog:
            raise NoCatalogFound('No catalog of your creator key was found. If you published characters with it from '
                                 'another computer, publishing from here now would make a new catalog without them: '
                                 'start that computer\'s app first, so that its catalog is shared, then publish.')
        return None

    def _read_own(self, info: CatalogInfo) -> Catalog:
        root = self.catalogs_folder / info.catalog_key / info.infohash / cf.TORRENT_NAME
        return cf.check_catalog((root / cf.JSON_NAME).read_bytes(), (root / cf.SIGNATURES_NAME).read_bytes(),
                                catalog_key=info.catalog_key, publisher_key=info.publisher)

    def _own_pictures(self, current: Catalog | None) -> dict[str, bytes]:
        """The pictures of this computer's catalog, from its folder (those here: one got from elsewhere may lack
        some, not yet downloaded)."""
        if current is None:
            return {}
        info = self.store.catalog(current.publisher_key)
        if info is None or not info.infohash:
            return {}
        root = self.catalogs_folder / info.catalog_key / info.infohash / cf.TORRENT_NAME / cf.PICTURES
        found = {}
        for sha in current.pictures():
            path = root / f'{sha}.webp'
            if path.is_file() and hashlib.sha256(data := path.read_bytes()).hexdigest() == sha:
                found[sha] = data
        return found

    async def _make_own(self, me: Identity, cards: list[CardEntry], *, name: str, about: str,
                        pictures: dict[str, bytes], previous: Catalog | None) -> Catalog:
        """A new version of this computer's catalog: made, kept, shared; its pointer put and its note sent in
        the background."""
        key = cf.catalog_key(me.secret)
        cards = [c if c.picture is None or c.picture in pictures else _without_picture(c) for c in cards]
        # (never before its newest card: one published on a computer whose clock is ahead, say)
        seq = max([cf.next_seq(previous.seq if previous else None), *(c.published_at for c in cards)])
        catalog = await asyncio.to_thread(cf.build_catalog, me.secret, name=name, about=about, cards=cards, seq=seq)
        files = await asyncio.to_thread(cf.catalog_files, catalog, pictures)
        torrent = await asyncio.to_thread(cf.catalog_torrent, files)
        folder = self.catalogs_folder / key.hex / torrent.infohash
        await asyncio.to_thread(_write_files, folder / cf.TORRENT_NAME, files)
        info = await self.call(self.store.open_catalog, me.public_key, key.hex)
        await self.call(self.store.save_catalog, catalog, infohash=torrent.infohash, info=torrent.info)
        self.session.add_partial(folder, metainfo=torrent.metainfo(), seed_mode=True)
        if info.infohash and info.infohash != torrent.infohash:
            await self._drop_version(key.hex, info.infohash)
        for sha, data in pictures.items():
            if sha in catalog.pictures() and not (self.pictures / f'{sha}.webp').is_file():
                await asyncio.to_thread(self._show_picture_bytes, data, sha)
        self._spawn(self._announce(me, catalog, torrent.infohash))
        return catalog

    def _show_picture_bytes(self, data: bytes, sha256: str) -> None:
        self.pictures.mkdir(parents=True, exist_ok=True)
        _write_atomically(self.pictures / f'{sha256}.webp', cf.check_picture(data, sha256))

    async def _share_own(self, me: Identity) -> None:
        """This computer's catalog, shared (if it isn't: one got from elsewhere, or after a restart)."""
        info = await self.call(self.store.catalog, me.public_key)
        if info is None or not info.infohash or info.infohash in self.session.sharing():
            return
        current = await asyncio.to_thread(self._read_own, info)
        pictures = await asyncio.to_thread(self._own_pictures, current)
        if pictures.keys() >= current.pictures():  # (all here: its .torrent made again, the same)
            files = await asyncio.to_thread(cf.catalog_files, current, pictures)
            torrent = await asyncio.to_thread(cf.catalog_torrent, files)
            self.session.add_partial(self.catalogs_folder / info.catalog_key / info.infohash,
                                     metainfo=torrent.metainfo(), seed_mode=True)
        else:  # (some pictures still to come: from those who share it)
            self.session.add_partial(self.catalogs_folder / info.catalog_key / info.infohash,
                                     info=(await self.call(self.store.catalog_torrent, me.public_key))[1],
                                     want=[cf.JSON_NAME, cf.SIGNATURES_NAME,
                                           *(f'{cf.PICTURES}/{s}.webp' for s in current.pictures())])
            self._pending_pictures.add(me.public_key)

    async def _announce(self, me: Identity, catalog: Catalog, infohash: str) -> None:
        """Put the DHT pointer, and send the note: what tells followers there's a new version."""
        await asyncio.gather(self._put_pointer(me, catalog.seq, infohash), self._send_note(me, catalog, infohash))

    async def _put_pointer(self, me: Identity, seq: int, infohash: str) -> int:
        if not self.session.dht:
            return 0
        key = cf.catalog_key(me.secret)
        try:
            nodes = await self.session.put_item(key.libtorrent_secret(), key.public_key, cf.pointer_value(infohash, seq),
                                                cf.SALT.encode(),
                                                **({'timeout': self.dht_timeout} if self.dht_timeout else {}))
        except Exception:  # (libtorrent refuses it: said in the log, tried again within the hour)
            log.warning('Putting the catalog pointer failed', exc_info=True)
            nodes = 0
        await self.call(self.store.set, 'pointer', {'at': int(time.time()), 'seq': seq, 'nodes': nodes})
        return nodes

    async def _send_note(self, me: Identity, catalog: Catalog, infohash: str) -> CatalogNote:
        """This computer's note for its catalog: dated after the last (relays keep the newest; of two of the same
        second, the smaller id: maybe the older)."""
        async with self._note_lock:
            last = await self.call(self.store.note, me.public_key)
            if last is not None and last.seq > catalog.seq:  # (a newer catalog's note went first: this one is old)
                return cf.check_note(last.event)
            note = cf.build_note(me.secret, catalog, infohash,
                                 created_at=max(int(time.time()), last.created_at + 1 if last else 0))
            await self.call(self.store.save_note, note)
            await self.call(self.store.set, 'note', {'at': note.created_at, 'event_id': note.event_id})
            await self.call(self.store.forget_deliveries, last.event_id if last else '')
        await self.deliver(note.event)
        return note

    async def deliver(self, event: Event, *, only: Iterable[str] | None = None) -> tuple[Delivery, ...]:
        """Send one of this computer's events to the relays written to (or `only` those), where it hasn't
        arrived yet; each answer kept."""
        done = {d.relay_url for d in await self.call(self.store.deliveries, event.id) if d.state == 'accepted'}
        chosen = None if only is None else set(only)
        relays = [r.url for r in await self.call(self.store.relays)
                  if r.write and r.url not in done and (chosen is None or r.url in chosen)]
        await asyncio.gather(*(self._send(url, [event]) for url in relays))
        return await self.call(self.store.deliveries, event.id)

    async def _send(self, url: str, events: list[Event], *, record: bool = True) -> None:
        if not self.public_publishing and not is_local(url):
            if record:
                for event in events:
                    await self.call(self.store.record_delivery, event.id, url, 'held', message=HELD, attempted=False)
            return
        left = list(events)
        try:
            async with Relay(url, timeout=self.relay_timeout) as relay:
                while left:
                    accepted, said = await relay.publish(left[0])
                    if record:
                        await self.call(self.store.record_delivery, left[0].id, url,
                                        'accepted' if accepted else 'refused', message=said)
                    left.pop(0)
        except RelayError as e:
            if record:
                for event in left:
                    await self.call(self.store.record_delivery, event.id, url, 'pending', message=str(e))

    async def own_note(self) -> tuple[CatalogNote | None, tuple[Delivery, ...]]:
        """This computer's note, as last sent, and where it arrived."""
        key = self.own_key()
        note = await self.call(self.store.note, key) if key else None
        if note is None:
            return None, ()
        checked = cf.check_note(note.event)
        return checked, await self.call(self.store.deliveries, note.event_id)

    async def link(self) -> str | None:
        """This computer's catalog link (None: no catalog yet)."""
        info = await self.own_catalog()
        if info is None or not info.held:
            return None
        return CatalogLink(info.catalog_key, info.publisher, info.infohash, info.name or '').text()

    # --- relays -------------------------------------------------------------------------------------

    async def add_relay(self, url: str) -> None:
        """A relay added (Settings): notes are read from it, and this computer's sent to it (in the background).
        ValueError if it isn't a relay's address."""
        info = await self.call(self.store.add_relay, url)
        me = self.own_key()
        if info.write and me and (note := await self.call(self.store.note, me)) is not None:
            self._spawn(self._send(info.url, [note.event]))

    # --- sharing card files -------------------------------------------------------------------------

    async def _tidy_files(self) -> None:
        """Share the card files that should be (this computer's cards; those downloaded and still listed in a
        catalog held, while share_downloads), and no others; delete those no longer needed."""
        async with self._files_lock:
            wanted = await self.call(self._wanted_files)
            for infohash in list(self.session.sharing()):
                metainfo_name = self._card_torrents.get(infohash)
                if metainfo_name is not None and metainfo_name not in wanted:
                    self.session.stop(infohash)
                    del self._card_torrents[infohash]
            for name, infohash in wanted.items():
                if infohash in self.session.sharing():
                    continue
                path = self.files / name
                if not await asyncio.to_thread(_has_hash, path, name.split('.')[0]):
                    self.seeding_problems[name] = (f'Its file is missing or changed ({path}): publish the card '
                                                   f'again, or download it again, to share it.')
                    continue
                metainfo = await self.call(self.store.metainfo, infohash)
                if metainfo is None:
                    continue
                self.session.seed(metainfo, self.files, trackers=DEFAULT_TRACKERS)
                self._card_torrents[infohash] = name
                self.seeding_problems.pop(name, None)
            if self.files.is_dir():
                for path in await asyncio.to_thread(lambda: list(self.files.iterdir())):
                    if path.is_file() and path.name not in wanted and _CARD_FILE(path.name):
                        await asyncio.to_thread(path.unlink, True)

    def _wanted_files(self) -> dict[str, str]:
        """file name → infohash: the card files shared from here."""
        own = self.own_key()
        wanted: dict[str, str] = {}
        if own and (info := self.store.catalog(own)) is not None and info.held:
            for c in self.store.catalog_cards(own):
                if self.store.metainfo(c.infohash) is not None:  # (published from here; not from another computer)
                    wanted[c.file_name] = c.infohash
        if self.share_downloads:
            listed = self.store.card_files_listed()
            for d in self.store.downloads():
                if d.file_name in listed and (card := self.store.card(d.publisher, d.uuid)) is not None \
                        and card.entry.sha256 == d.sha256:
                    wanted[d.file_name] = d.infohash
        return wanted

    def sharing_status(self, file_name: str, infohash: str) -> TorrentStatus | str | None:
        """How a card file is shared from here: its torrent's status, why it isn't, or None."""
        if file_name in self.seeding_problems:
            return self.seeding_problems[file_name]
        return self.session.status(infohash)

    async def set_share_downloads(self, on: bool) -> None:
        """Share in turn the cards downloaded and the catalogs followed, or not (the characters stay)."""
        self.share_downloads = on
        own = self.own_key()
        for info in await self.call(self.store.catalogs):
            if info.publisher == own or not info.infohash:
                continue
            if on and info.held and info.infohash not in self.session.sharing():
                self.session.add_partial(self.catalogs_folder / info.catalog_key / info.infohash,
                                         info=(await self.call(self.store.catalog_torrent, info.publisher))[1],
                                         want=[cf.JSON_NAME, cf.SIGNATURES_NAME])
                await self._want_pictures(info.publisher)
            elif not on and info.publisher not in self._pending_pictures:
                await self.session.remove(info.infohash)
        await self._tidy_files()

    # --- downloading cards --------------------------------------------------------------------------

    def download(self, publisher: str, uuid: str, *, languages: Iterable[str] = (), replace: str = '') -> Fetch:
        """Download a card (its latest version) and add it as a new character, in the background; or, `replace`
        (a character's id: one downloaded from it before), update that character in place with it."""
        fetch = self.fetches.get((publisher, uuid))
        if fetch is not None and fetch.running:
            return fetch
        if self.importer is None:
            raise SharingError('Cards can\'t be added as characters here.')
        fetch = Fetch(publisher, uuid, languages=tuple(languages), replace=replace)
        fetch.task = asyncio.create_task(self._download(fetch))
        self.fetches[(publisher, uuid)] = fetch
        return fetch

    async def _download(self, fetch: Fetch) -> None:
        try:
            await self._fetch(fetch)
        except (SharingError, FetchError) as e:
            fetch.stage, fetch.error = 'failed', str(e)
        except asyncio.CancelledError:
            fetch.stage, fetch.error = 'failed', 'Stopped: the app was closing.'
            raise
        except Exception as e:
            log.exception('Downloading %s failed', fetch.uuid)
            fetch.stage, fetch.error = 'failed', f'It couldn\'t be downloaded: {e}'

    async def _fetch(self, fetch: Fetch) -> None:
        row = await self.call(self.store.card, fetch.publisher, fetch.uuid)
        if row is None:
            raise SharingError('It isn\'t in its creator\'s catalog any more: it was withdrawn.')
        c = row.entry
        kept = self.files / c.file_name
        got: Path | None = None
        if await asyncio.to_thread(_has_hash, kept, c.sha256):
            content = await asyncio.to_thread(kept.read_bytes)
        else:
            if problem := torrent_problem():
                raise SharingError(f'Cards can\'t be downloaded on this computer: {problem}.')
            got = await self.session.fetch(c.infohash, self.downloading, name=c.file_name, size=c.size,
                                           trackers=c.trackers, on_progress=lambda now: _progressed(fetch, now))
            content = await asyncio.to_thread(got.read_bytes)
            file = await asyncio.to_thread(card_file, content)
            if (file.sha256, file.infohash, file.name) != (c.sha256, c.infohash, c.file_name):
                await asyncio.to_thread(got.unlink, missing_ok=True)
                raise SharingError('The file received isn\'t the one its catalog lists: it was deleted.')
        fetch.stage = 'adding'
        try:
            await shared_card_or_error(content, doing='added', file_name=c.file_name)
        except SharingError:
            if got is not None:
                await asyncio.to_thread(got.unlink, missing_ok=True)
            raise
        try:
            character_id, message, fingerprint = self.importer(c.file_name, content, fetch.languages,
                                                               replace=fetch.replace)
        except Exception as e:  # noqa: BLE001 (cards.CardError: not a card this app reads; or the disk)
            if got is not None:
                await asyncio.to_thread(got.unlink, missing_ok=True)
            raise SharingError(f'It can\'t be added as a character: {e}') from None
        await self.call(self.store.record_download, Download(
            publisher=fetch.publisher, uuid=c.uuid, sha256=c.sha256, file_name=c.file_name, infohash=c.infohash,
            character_id=character_id, fingerprint=fingerprint, downloaded_at=int(time.time())))
        if fetch.replace and character_id == fetch.replace:  # (the version it had: no longer its)
            await self.call(self.store.forget_downloads, fetch.publisher, c.uuid, character_id, but=c.sha256)
        if self.share_downloads:
            async with self._files_lock:
                if got is not None:
                    self.files.mkdir(parents=True, exist_ok=True)
                    await asyncio.to_thread(os.replace, got, kept)
                file = await asyncio.to_thread(card_file, content)
                await self.call(self.store.save_torrent, file.infohash, file.sha256, file.name, file.metainfo())
            await self._tidy_files()
        elif got is not None:
            await asyncio.to_thread(got.unlink, missing_ok=True)
        fetch.character_id, fetch.message, fetch.stage = character_id, message, 'done'

    # --- while the app runs ---------------------------------------------------------------------------

    async def resume(self) -> None:
        """When the app starts: what's left of downloads stopped midway deleted; this computer's catalog shared,
        and those followed (while share_downloads), with their card files; then what's due, done as it comes
        (maintain())."""
        await asyncio.to_thread(shutil.rmtree, self.downloading, True)
        self._start_loops(maintain=True)
        if moving.old_database(self.folder) is not None:  # (once: in the background, it may look for a while)
            self._spawn(self.move())
        if torrent_problem():
            return
        me = self.identity() if self.own_key() else None
        if me is not None:
            await self._share_own(me)
        if self.share_downloads:
            for info in await self.call(self.store.catalogs):
                if info.held and info.publisher != (me.public_key if me else None) \
                        and info.infohash not in self.session.sharing():
                    description = await self.call(self.store.catalog_torrent, info.publisher)
                    if description is not None:
                        self.session.add_partial(self.catalogs_folder / info.catalog_key / info.infohash,
                                                 info=description[1], want=[cf.JSON_NAME, cf.SIGNATURES_NAME])
        for info in await self.call(self.store.catalogs):
            if info.held:
                await self._want_pictures(info.publisher)
        await self._tidy_files()

    def _start_loops(self, *, maintain: bool = False) -> None:
        """What runs while the app does: what BitTorrent says read, pictures that came shown; and what's due
        (maintain(): from resume(), when the app starts)."""
        if not self._loops:
            self._loops = [asyncio.create_task(self._every(WATCH, self._watch)),
                           asyncio.create_task(self._every(PICTURES_POLL, self._tend_pictures))]
        if maintain and len(self._loops) == 2:
            self._loops.append(asyncio.create_task(self._every(MAINTAIN, self.maintain)))

    async def move(self) -> bool:
        """Once, from per-card announcements to catalogs (moving.py): what the old database has that's still
        needed comes over, this computer's cards go into its catalog, its old announcements are withdrawn, and
        the old database goes. Whether there was anything to move (done, or left for the next start: this
        computer's cards can't be shared now)."""
        path = moving.old_database(self.folder)
        if path is None:
            return False
        try:
            me = self.identity()
        except keys.IdentityError:
            me = None
        replaced = keys.replaced_identities(self.key_file)
        own = tuple(i.public_key for i in ([me] if me else []) + replaced)
        old = await asyncio.to_thread(moving.read_old, path, own)
        for url, read, write, added_at in old.relays:
            try:
                await self.call(self.store.add_relay, url, read=read, write=write, at=added_at)
            except ValueError:
                pass
        for key, name, blocked_at in old.blocked:
            await self.call(self.store.block, key, name=name, at=blocked_at)
        for download in old.downloads:
            await self.call(self.store.record_download, download)
        if me is not None and old.own_cards:
            if torrent_problem():
                return True  # (tried again when the app starts next: cards can't be shared from here now)
            await self._move_cards(me, old)
        events = [e for identity in ([me] if me else []) + replaced
                  for e in moving.withdrawals(old.own_events.get(identity.public_key, []), identity.secret)]
        if events:
            await self.call(self.store.set, 'withdrawals', {'until': int(time.time()) + 7 * 24 * 3600,
                                                            'events': [e.to_dict() for e in events]})
            for event in events:
                self._spawn(self.deliver(event))
        await asyncio.to_thread(moving.remove_old, path)
        return True

    async def _move_cards(self, me: Identity, old: moving.Old) -> None:
        """This computer's cards, from its old announcements, into its catalog (with those of a catalog of its key
        found elsewhere: the newest version of each)."""
        async with self._own_lock:
            current = await self._current_own(me, new_catalog=True)
            entries = {c.uuid: c for c in current.cards} if current else {}
            pictures = await asyncio.to_thread(self._own_pictures, current)
            for card in old.own_cards:
                entry = card.entry
                if entry.uuid in entries and entries[entry.uuid].published_at >= entry.published_at:
                    continue
                path = self.files / entry.file_name
                if await asyncio.to_thread(_has_hash, path, entry.sha256):
                    content = await asyncio.to_thread(path.read_bytes)
                    file = await asyncio.to_thread(card_file, content)
                    await self.call(self.store.save_torrent, file.infohash, file.sha256, file.name, file.metainfo())
                    if entry.extension == 'png':
                        try:
                            picture = await asyncio.to_thread(cf.make_picture, content)
                            sha = hashlib.sha256(picture).hexdigest()
                            pictures[sha] = picture
                            entry = replace(entry, picture=sha)
                        except ValueError:
                            pass
                entries[entry.uuid] = entry
                if card.character_id:
                    await self.call(self.store.record_source, entry.uuid, card.character_id, card.fingerprint)
            newest = max(old.own_cards, key=lambda c: c.entry.published_at)
            name = current.publisher_name if current else newest.entry.published_name
            await self._make_own(me, list(entries.values()), name=name, about=current.about if current else '',
                                 pictures=pictures, previous=current)
        await self._tidy_files()

    async def _retry_withdrawals(self, now: float) -> None:
        """The old announcements' withdrawals (move()): sent again where they didn't arrive, for a week."""
        pending = await self.call(self.store.get, 'withdrawals')
        if not pending:
            return
        if now > pending['until']:
            await self.call(self.store.set, 'withdrawals', None)
            return
        for data in pending['events']:
            event = Event.from_dict(data)
            due = [d.relay_url for d in await self.call(self.store.deliveries, event.id)
                   if d.may_arrive and (d.last_attempt_at or 0) + RETRY_AFTER[
                       min(max(d.attempts, 1), len(RETRY_AFTER)) - 1] <= now]
            if due:
                self._spawn(self.deliver(event, only=due))

    async def maintain(self, *, now: float | None = None) -> None:
        """What's due: this computer's pointer and note; followed catalogs' updates; followed publishers'
        notes kept on the relays; catalogs opened, not followed, gone after 7 days."""
        now = time.time() if now is None else now
        me = None
        try:
            me = self.identity()
        except keys.IdentityError:
            pass
        if me is not None and (info := await self.call(self.store.catalog, me.public_key)) is not None and info.held:
            pointer = await self.call(self.store.get, 'pointer', {})
            note = await self.call(self.store.get, 'note', {})
            if now - pointer.get('at', 0) >= POINTER_EVERY or now - note.get('at', 0) >= NOTE_EVERY:
                current = await asyncio.to_thread(self._read_own, info)
                if now - pointer.get('at', 0) >= POINTER_EVERY:
                    self._spawn(self._put_pointer(me, current.seq, info.infohash))
                if now - note.get('at', 0) >= NOTE_EVERY:
                    self._spawn(self._send_note(me, current, info.infohash))
            await self._retry_note(me, now)
        await self._retry_withdrawals(now)
        for info in await self.call(self.store.catalogs, followed_only=True):
            if (info.checked_at or 0) + UPDATE_EVERY <= now and not (
                    (g := self.gets.get(info.catalog_key)) and g.running):
                await self.call(self.store.set_checked, info.publisher, at=int(now))
                self._start_get(info.catalog_key, info.publisher, followed=True)
        if now - (await self.call(self.store.get, 'kept_alive', 0)) >= KEEP_ALIVE_EVERY:
            await self.call(self.store.set, 'kept_alive', int(now))
            self._spawn(self.keep_notes_alive())
        for publisher in await self.call(self.store.expired, keep=(me.public_key,) if me else (), now=int(now)):
            if (info := await self.call(self.store.catalog, publisher)) is not None:
                await self._forget(info)

    async def _retry_note(self, me: Identity, now: float) -> None:
        note = await self.call(self.store.note, me.public_key)
        if note is None:
            return
        due = []
        for d in await self.call(self.store.deliveries, note.event_id):
            if d.may_arrive and (d.last_attempt_at or 0) + RETRY_AFTER[min(max(d.attempts, 1), len(RETRY_AFTER)) - 1] \
                    <= now:
                due.append(d.relay_url)
        if due:
            self._spawn(self.deliver(note.event, only=due))

    async def keep_notes_alive(self) -> int:
        """Followed publishers' newest notes, sent again to the relays written to that don't have them (or have
        an older one): so they stay findable while their publishers are away. How many were sent."""
        followed = [i.publisher for i in await self.call(self.store.catalogs, followed_only=True)]
        notes = await self.call(self.store.notes, followed)
        if not notes:
            return 0
        relays = [r.url for r in await self.call(self.store.relays) if r.write]
        sent = await asyncio.gather(*(self._keep_alive_on(url, notes) for url in relays))
        return sum(sent)

    async def _keep_alive_on(self, url: str, notes: dict) -> int:
        if not self.public_publishing and not is_local(url):
            return 0
        try:
            async with Relay(url, timeout=self.relay_timeout) as relay:
                there = await relay.query([cf.note_filter(authors=list(notes), limit=len(notes))],
                                          max_events=len(notes) * 2)
                newest: dict[str, int] = {}
                for data in there:
                    if isinstance(data, dict) and isinstance(data.get('pubkey'), str):
                        newest[data['pubkey']] = max(newest.get(data['pubkey'], 0), int(data.get('created_at', 0)))
                missing = [n.event for k, n in notes.items() if newest.get(k, 0) < n.created_at]
                for event in missing:
                    await relay.publish(event)
                return len(missing)
        except RelayError as e:
            log.info('Keeping notes on %s: %s', url, e)
            return 0

    async def _every(self, seconds: float, job: Callable[[], Any]) -> None:
        while True:
            await asyncio.sleep(seconds)
            try:
                await job()
            except Exception:  # (the disk...: tried again next time)
                log.warning('Card sharing\'s %s failed', getattr(job, '__name__', 'work'), exc_info=True)

    async def _watch(self) -> None:
        if self.session.started:
            self.session.poll()

    async def close(self) -> None:
        tasks = [self._notes_task, *self._loops, *self._background, *(g.task for g in self.gets.values()),
                 *(f.task for f in self.fetches.values())]
        for task in tasks:
            if task is not None and not task.done():
                task.cancel()
                with suppress(BaseException):  # (cancelled, or failed: either way, over)
                    await task
        self.session.close()
        self.store.close()


# --- helpers -----------------------------------------------------------------------------------------

async def shared_card_or_error(content: bytes, *, doing: str, file_name: str = 'card.png') -> None:
    """A card file within the safeguards for shared cards (cards.check_shared_card); SharingError if it isn't."""
    try:
        await asyncio.to_thread(check_shared_card, file_name, content, size_limit=cf.MAX_FILE_BYTES)
    except SafeguardError as e:
        raise SharingError(f'It can\'t be {doing}: {e}.') from None
    except CardError as e:
        raise SharingError(f'It can\'t be {doing}: it isn\'t a card this app reads ({e}).') from None


def torrent_problem() -> str:
    from .seeder import torrent_problem as problem
    return problem()


def _same(a: CardEntry, b: CardEntry) -> bool:
    """The same card as published, but its date."""
    return replace(cf.tidy_entry(a), published_at=0) == replace(cf.tidy_entry(b), published_at=0)


def _without_picture(c: CardEntry) -> CardEntry:
    return replace(c, picture=None)


def _progressed(fetch: Fetch, now: FetchProgress) -> None:
    fetch.stage = 'downloading' if now.stage == 'downloading' else 'looking'
    fetch.progress, fetch.peers, fetch.note = now.progress, now.peers, now.note


def _has_hash(path: Path, sha256: str) -> bool:
    try:
        digest = hashlib.sha256()
        with path.open('rb') as f:
            for block in iter(lambda: f.read(1 << 20), b''):
                digest.update(block)
        return digest.hexdigest() == sha256
    except OSError:
        return False


def _CARD_FILE(name: str) -> bool:
    stem, _, extension = name.partition('.')
    return len(stem) == 64 and extension in cf.EXTENSIONS and all(c in '0123456789abcdef' for c in stem)


def _keep_file(folder: Path, name: str, sha256: str, content: bytes) -> None:
    path = folder / name
    if _has_hash(path, sha256):
        return
    folder.mkdir(parents=True, exist_ok=True)
    _write_atomically(path, content)
    if not _has_hash(path, sha256):
        raise SharingError(f'The card\'s file couldn\'t be kept ({path}): it isn\'t what was written.')


def _write_atomically(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(content)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _write_files(root: Path, files: dict[str, bytes]) -> None:
    for path, content in files.items():
        target = root / path
        if target.is_file() and target.stat().st_size == len(content) and target.read_bytes() == content:
            continue
        _write_atomically(target, content)


def _reuse_pictures(old: Path, new: Path, files: list[tuple[str, int]]) -> bool:
    """The pictures of a catalog's last version, put in its new version's folder (linked, or copied): only
    new ones are downloaded. Whether any was."""
    placed = False
    for path, _ in files:
        if not path.startswith(f'{cf.PICTURES}/'):
            continue
        source, target = old / cf.TORRENT_NAME / path, new / cf.TORRENT_NAME / path
        if source.is_file() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(source, target)
            except OSError:
                shutil.copyfile(source, target)
            placed = True
    return placed
