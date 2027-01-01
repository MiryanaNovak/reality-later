"""What this computer knows of shared cards, in publishers' catalogs (docs/card-catalogs.md): an SQLite
database of its own, <data folder>/sharing/sharing.sqlite3.

- **notes**: each publisher's newest Nostr note (checked), to list publishers before following any;
- **catalogs**: the publishers whose catalog this computer has or wants (followed, opened lately, or its
  own), with the catalog held (its seq, its torrent's infohash and description) and its **cards**;
- **downloads**: the cards downloaded, and the character each became; **sources**: what the cards
  published from here were published from;
- **relays** (read, written to), **blocked** publishers, where this computer's notes arrived
  (**deliveries**), and the card files' torrents.

Everything in it about others comes from what was checked (catalog_format.check_note(), check_catalog()):
the catalog files themselves are on disk (the sharing service's), this has what's asked of them.

Its calls wait for the database (milliseconds): from asyncio code, they run in a thread, as the sharing
service does. A lock makes them safe from several threads. Its structure changes with the app's versions:
each change is a migration (MIGRATIONS), applied when it's opened (PRAGMA user_version).
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import unicodedata
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from .catalog_format import CardEntry, Catalog, CatalogNote, tag_key
from .nostr import Event, to_npub

MIGRATIONS = [
    # 1: all of it
    """
    CREATE TABLE relays (
        url             TEXT PRIMARY KEY,
        read            INTEGER NOT NULL DEFAULT 1 CHECK (read IN (0, 1)),     -- notes are read from it
        write           INTEGER NOT NULL DEFAULT 1 CHECK (write IN (0, 1)),    -- notes are sent to it
        added_at        INTEGER NOT NULL,
        last_attempt_at INTEGER,           -- when its notes were last asked for
        last_success_at INTEGER,           -- ... and last given
        last_error      TEXT               -- why not, the last time (NULL: they were)
    );
    CREATE TABLE blocked (
        publisher  TEXT PRIMARY KEY CHECK (length(publisher) = 64),
        name       TEXT NOT NULL DEFAULT '',   -- their name when they were blocked
        blocked_at INTEGER NOT NULL
    );
    -- Each publisher's newest note (checked), as received
    CREATE TABLE notes (
        publisher   TEXT PRIMARY KEY CHECK (length(publisher) = 64),
        event_id    TEXT NOT NULL,
        created_at  INTEGER NOT NULL,
        event_json  TEXT NOT NULL,
        name        TEXT NOT NULL,
        about       TEXT NOT NULL,
        catalog_key TEXT NOT NULL,
        infohash    TEXT NOT NULL,
        seq         INTEGER NOT NULL,
        sfw         INTEGER NOT NULL,
        nsfw        INTEGER NOT NULL,
        received_at INTEGER NOT NULL,
        search      TEXT NOT NULL          -- search_words(): its name and tags
    );
    CREATE TABLE note_languages (
        publisher TEXT NOT NULL REFERENCES notes (publisher) ON DELETE CASCADE,
        language  TEXT NOT NULL,
        count     INTEGER NOT NULL,
        PRIMARY KEY (publisher, language)
    ) WITHOUT ROWID;
    CREATE TABLE note_tags (
        publisher TEXT NOT NULL REFERENCES notes (publisher) ON DELETE CASCADE,
        tag       TEXT NOT NULL,
        position  INTEGER NOT NULL,        -- 0: its most used
        PRIMARY KEY (publisher, tag)
    ) WITHOUT ROWID;
    -- The publishers whose catalog this computer has or wants
    CREATE TABLE catalogs (
        publisher     TEXT PRIMARY KEY CHECK (length(publisher) = 64),
        catalog_key   TEXT NOT NULL CHECK (length(catalog_key) = 64),
        followed      INTEGER NOT NULL DEFAULT 0 CHECK (followed IN (0, 1)),
        followed_at   INTEGER,
        opened_at     INTEGER NOT NULL,    -- its page last opened (a catalog not followed goes 7 days later)
        link_infohash TEXT,                -- the infohash of the link it was followed by (tried last)
        link_name     TEXT NOT NULL DEFAULT '',
        seq           INTEGER,             -- the catalog held (NULL: none yet)
        infohash      TEXT,                -- its torrent's (v1)
        info          BLOB,                -- its torrent's info dictionary (bencoded): to share it again
        name          TEXT,
        about         TEXT,
        received_at   INTEGER,             -- when it came
        checked_at    INTEGER,             -- the DHT pointer, last asked
        seen_at       INTEGER,             -- its cards, last looked at: those added since are new
        search        TEXT NOT NULL DEFAULT ''  -- search_words(): its name and its cards' tags
    );
    CREATE TABLE cards (
        publisher      TEXT NOT NULL REFERENCES catalogs (publisher) ON DELETE CASCADE,
        uuid           TEXT NOT NULL,
        title          TEXT NOT NULL,
        published_name TEXT NOT NULL,
        published_at   INTEGER NOT NULL,
        rating         TEXT NOT NULL CHECK (rating IN ('sfw', 'nsfw')),
        spec           TEXT NOT NULL,
        sha256         TEXT NOT NULL,
        size           INTEGER NOT NULL,
        extension      TEXT NOT NULL,
        infohash       TEXT NOT NULL,
        description    TEXT NOT NULL,
        tags           TEXT NOT NULL,      -- JSON list
        language       TEXT,
        trackers       TEXT NOT NULL,      -- JSON list
        picture        TEXT,
        added_at       INTEGER NOT NULL,   -- when this computer first had the card
        updated_at     INTEGER NOT NULL,   -- ... and this version of it (its file)
        search         TEXT NOT NULL,      -- search_words(): its title, published name and tags
        PRIMARY KEY (publisher, uuid)
    ) WITHOUT ROWID;
    CREATE TABLE card_tags (
        publisher TEXT NOT NULL,
        uuid      TEXT NOT NULL,
        tag       TEXT NOT NULL,
        PRIMARY KEY (publisher, uuid, tag),
        FOREIGN KEY (publisher, uuid) REFERENCES cards (publisher, uuid) ON DELETE CASCADE
    ) WITHOUT ROWID;
    CREATE INDEX card_tags_by_tag ON card_tags (tag);
    -- What this computer did with them
    CREATE TABLE downloads (
        publisher     TEXT NOT NULL,
        uuid          TEXT NOT NULL,
        sha256        TEXT NOT NULL,       -- the version downloaded (its file)
        file_name     TEXT NOT NULL,
        infohash      TEXT NOT NULL,
        character_id  TEXT NOT NULL,
        fingerprint   TEXT NOT NULL DEFAULT '',
        downloaded_at INTEGER NOT NULL,
        PRIMARY KEY (publisher, uuid, sha256, character_id)
    ) WITHOUT ROWID;
    CREATE INDEX downloads_by_character ON downloads (character_id);
    CREATE TABLE sources (
        uuid         TEXT PRIMARY KEY,     -- a card published from here
        character_id TEXT NOT NULL,
        fingerprint  TEXT NOT NULL,
        recorded_at  INTEGER NOT NULL
    );
    CREATE TABLE torrents (
        infohash  TEXT PRIMARY KEY,        -- a card file's torrent: to share it again
        sha256    TEXT NOT NULL,
        file_name TEXT NOT NULL,
        metainfo  BLOB NOT NULL
    );
    CREATE TABLE deliveries (
        event_id        TEXT NOT NULL,     -- one of this computer's notes
        relay_url       TEXT NOT NULL,
        state           TEXT NOT NULL CHECK (state IN ('pending', 'accepted', 'refused', 'held')),
        attempts        INTEGER NOT NULL DEFAULT 0,
        last_attempt_at INTEGER,
        message         TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (event_id, relay_url)
    ) WITHOUT ROWID;
    CREATE TABLE state (
        name  TEXT PRIMARY KEY,            -- when things were last done: the pointer put, the note sent...
        value TEXT NOT NULL                -- JSON
    );
    """,
    # 2: tags matched by their key (catalog_format.tag_key(): 'callofduty' for 'call-of-duty' too)
    """
    ALTER TABLE card_tags ADD COLUMN key TEXT NOT NULL DEFAULT '';
    UPDATE card_tags SET key = tag_key(tag);
    CREATE INDEX card_tags_by_key ON card_tags (key);
    ALTER TABLE note_tags ADD COLUMN key TEXT NOT NULL DEFAULT '';
    UPDATE note_tags SET key = tag_key(tag);
    CREATE INDEX note_tags_by_key ON note_tags (key);
    """,
    # 3: when publishers last published, as this computer dates it (a card's date no later than when it first had
    # that version of it; a new version with the same file keeps the last date: its publisher's word only goes so
    # far), and what their note says of it (no later than when this computer first had that catalog version)
    """
    ALTER TABLE cards ADD COLUMN dated_at INTEGER NOT NULL DEFAULT 0;
    UPDATE cards SET dated_at = MIN(published_at, updated_at);
    ALTER TABLE notes ADD COLUMN published_sfw INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE notes ADD COLUMN published_nsfw INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE notes ADD COLUMN version_seen_at INTEGER NOT NULL DEFAULT 0;
    UPDATE notes SET version_seen_at = received_at;
    """,
]

KEEP_OPENED = 7 * 24 * 3600  # seconds: a catalog opened, not followed, is kept that long since last opened
MAX_PAGE = 500


class StoreError(Exception):
    """The database can't be opened: the message says why, and what to do."""


@dataclass(frozen=True, slots=True)
class RelayInfo:
    url: str
    read: bool
    write: bool
    added_at: int
    last_attempt_at: int | None = None
    last_success_at: int | None = None
    last_error: str | None = None


# What a relay that refuses an event says when it may take it later (NIP-01's prefixes)
TRY_LATER = ('rate-limited:', 'error:')


@dataclass(frozen=True, slots=True)
class Delivery:
    """One of this computer's events, sent to a relay (or not yet)."""
    relay_url: str
    state: Literal['pending', 'accepted', 'refused', 'held']  # held: not sent (a version for trying things out)
    attempts: int
    last_attempt_at: int | None
    message: str

    @property
    def may_arrive(self) -> bool:
        return self.state == 'pending' or (self.state == 'refused' and self.message.startswith(TRY_LATER))


@dataclass(frozen=True, slots=True)
class BlockedPublisher:
    publisher: str
    name: str
    blocked_at: int

    @property
    def npub(self) -> str:
        return to_npub(self.publisher)


@dataclass(frozen=True, slots=True)
class NoteInfo:
    """A publisher's newest note, as kept."""
    publisher: str
    event_id: str
    created_at: int
    name: str
    about: str
    catalog_key: str
    infohash: str
    seq: int
    sfw: int
    nsfw: int
    languages: tuple[tuple[str, int], ...]
    tags: tuple[str, ...]
    received_at: int
    event: Event = field(repr=False, compare=False)
    published_sfw: int = 0        # when its newest SFW card was published, as the note says (0: none, not said)
    published_nsfw: int = 0
    version_seen_at: int = 0      # when this computer first had a note of this catalog version (its infohash)


@dataclass(frozen=True, slots=True)
class CatalogInfo:
    """A publisher whose catalog this computer has or wants."""
    publisher: str
    catalog_key: str
    followed: bool
    followed_at: int | None
    opened_at: int
    link_infohash: str | None
    link_name: str
    seq: int | None               # the catalog held: None, none yet
    infohash: str | None
    name: str | None
    about: str | None
    received_at: int | None
    checked_at: int | None
    seen_at: int | None

    @property
    def held(self) -> bool:
        return self.seq is not None


@dataclass(frozen=True, slots=True)
class PublisherRow:
    """A publisher, as Shared cards lists them: from their note, their catalog held, or both."""
    publisher: str
    name: str                     # the catalog's, if held (checked), else the note's
    about: str
    shown: int                    # their cards that fit the filters: counted in the catalog held, else
    #                               worked out from the note's counts (a hint)
    new: int                      # cards added since their cards were last looked at (followed ones)
    tags: tuple[str, ...]         # the catalog's, if held, else the note's (the most used first)
    note: NoteInfo | None
    catalog: CatalogInfo | None
    total: int = 0                # all their cards, whatever the filters: the catalog held's, else the note's
    latest: int = 0               # when they last published a card that fits the filters, as this computer
    #                               dates it (their catalog's dated_at, else their note's dates: 0, not known)

    @property
    def npub(self) -> str:
        return to_npub(self.publisher)

    @property
    def followed(self) -> bool:
        return self.catalog is not None and self.catalog.followed


@dataclass(frozen=True, slots=True)
class CardRow:
    publisher: str
    entry: CardEntry
    added_at: int
    updated_at: int
    publisher_name: str           # the catalog's (their current name)
    dated_at: int = 0             # when it was published, as this computer dates it (what it's sorted by)


@dataclass(frozen=True, slots=True)
class Download:
    """A card downloaded here (a version of it), and a character it became."""
    publisher: str
    uuid: str
    sha256: str
    file_name: str
    infohash: str
    character_id: str
    fingerprint: str
    downloaded_at: int


@dataclass(frozen=True, slots=True)
class Source:
    """What a card published from here was published from: a character, and its card's fingerprint then."""
    uuid: str
    character_id: str
    fingerprint: str
    recorded_at: int


@dataclass(frozen=True, slots=True)
class Filters:
    """Which cards are shown: NSFW ones or not; those in these languages (and those of no language), or all;
    not those with a tag hidden, nor those that mention words hidden."""
    show_nsfw: bool = False
    languages: tuple[str, ...] = ()
    hidden_tags: tuple[str, ...] = ()
    hidden_words: tuple[str, ...] = ()   # nor those whose name or description mentions one (as whole words)


@dataclass(frozen=True, slots=True)
class PublisherQuery:
    filters: Filters = Filters()
    text: str = ''                # words of their name or tags (from the start of words)
    tag: str = ''                 # one of their tags
    followed_only: bool = False
    unfollowed_only: bool = False # (Discover)
    include_hidden: bool = False  # those the filters leave no card of too (followed ones: not out of sight for good)
    exclude: tuple[str, ...] = () # (this computer's own keys)
    limit: int = 100
    offset: int = 0


@dataclass(frozen=True, slots=True)
class CardQuery:
    filters: Filters = Filters()
    publishers: tuple[str, ...] = ()   # theirs only (empty: every catalog held)
    followed_only: bool = False
    text: str = ''                     # words of the title, published name or tags
    tags: tuple[str, ...] = ()         # all of them
    language: str = ''
    new_only: bool = False             # added since their publisher's cards were last looked at
    limit: int = 100
    offset: int = 0


NO_FILTERS = Filters()
ALL_PUBLISHERS = PublisherQuery()
ALL_CARDS = CardQuery()


@dataclass(frozen=True, slots=True)
class SavedCatalog:
    """What a new version of a catalog changed: cards added, updated (a new file), and withdrawn."""
    added: tuple[str, ...]
    updated: tuple[str, ...]
    withdrawn: tuple[str, ...]


class SharingStore:
    def __init__(self, path: str | Path) -> None:
        """Open the database at `path` (made if there's none), up to date. ':memory:' for one in memory."""
        self.path = str(path)
        self._lock = threading.RLock()
        try:
            if self.path != ':memory:':
                Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
            self._db.row_factory = sqlite3.Row
            self._db.execute('PRAGMA busy_timeout = 5000')
            self._db.execute('PRAGMA foreign_keys = ON')
            self._db.create_function('tag_key', 1, tag_key, deterministic=True)
            self._db.create_function('mentions', 3, _mentions_sql, deterministic=True)
            if self.path != ':memory:':
                self._db.execute('PRAGMA journal_mode = WAL')
                self._db.execute('PRAGMA synchronous = NORMAL')
            self._migrate()
        except sqlite3.DatabaseError as e:
            raise StoreError(f'The database of shared cards ({self.path}) can\'t be opened ({e}). It holds what '
                             f'was downloaded of others\' catalogs, who you follow and who you blocked: deleting '
                             f'it starts a new one (follow them again).') from None

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # --- relays -------------------------------------------------------------------------------------

    def relays(self) -> tuple[RelayInfo, ...]:
        with self._lock:
            return tuple(RelayInfo(**_bools(dict(r), 'read', 'write'))
                         for r in self._db.execute('SELECT * FROM relays ORDER BY added_at, url'))

    def relay(self, url: str) -> RelayInfo | None:
        url = normalize_relay_url(url)
        return next((r for r in self.relays() if r.url == url), None)

    def add_relay(self, url: str, *, read: bool = True, write: bool = True, at: int | None = None) -> RelayInfo:
        """A relay to read notes from and send ours to; its address written one way (normalize_relay_url();
        ValueError if it isn't a relay's). Already there: its settings change."""
        url = normalize_relay_url(url)
        with self._write():
            self._db.execute('INSERT INTO relays (url, read, write, added_at) VALUES (?, ?, ?, ?) ON CONFLICT (url) '
                             'DO UPDATE SET read = excluded.read, write = excluded.write',
                             (url, int(read), int(write), _now(at)))
        return self.relay(url)

    def remove_relay(self, url: str) -> None:
        with self._write():
            self._db.execute('DELETE FROM relays WHERE url = ?', (normalize_relay_url(url),))

    def relay_result(self, url: str, *, error: str | None, at: int | None = None) -> None:
        """Its notes were asked for: given (error None), or not, and why."""
        at = _now(at)
        with self._write():
            if error is None:
                self._db.execute('UPDATE relays SET last_attempt_at = ?, last_success_at = ?, last_error = NULL '
                                 'WHERE url = ?', (at, at, url))
            else:
                self._db.execute('UPDATE relays SET last_attempt_at = ?, last_error = ? WHERE url = ?',
                                 (at, error[:500], url))

    # --- blocking -----------------------------------------------------------------------------------

    def block(self, publisher: str, *, name: str = '', at: int | None = None) -> None:
        """Block a publisher: their note and catalog go (what was downloaded of it stays, as characters), and
        what comes from them next is refused (is_blocked())."""
        with self._write():
            self._db.execute('INSERT INTO blocked (publisher, name, blocked_at) VALUES (?, ?, ?) '
                             'ON CONFLICT (publisher) DO NOTHING', (publisher, name, _now(at)))
            self._db.execute('DELETE FROM notes WHERE publisher = ?', (publisher,))
            self._db.execute('DELETE FROM catalogs WHERE publisher = ?', (publisher,))

    def unblock(self, publisher: str) -> None:
        with self._write():
            self._db.execute('DELETE FROM blocked WHERE publisher = ?', (publisher,))

    def blocked(self) -> tuple[BlockedPublisher, ...]:
        with self._lock:
            return tuple(BlockedPublisher(**dict(r)) for r in
                         self._db.execute('SELECT * FROM blocked ORDER BY blocked_at DESC, publisher'))

    def is_blocked(self, publisher: str) -> bool:
        with self._lock:
            return self._db.execute('SELECT 1 FROM blocked WHERE publisher = ?', (publisher,)).fetchone() is not None

    def blocked_keys(self) -> frozenset[str]:
        with self._lock:
            return frozenset(r[0] for r in self._db.execute('SELECT publisher FROM blocked'))

    # --- notes --------------------------------------------------------------------------------------

    def save_note(self, note: CatalogNote, *, at: int | None = None) -> bool:
        """A publisher's note (checked): kept if it's newer than theirs kept (created later; at the same
        second, the smaller id, as relays do), and they aren't blocked. Whether it was."""
        with self._write():
            if self._db.execute('SELECT 1 FROM blocked WHERE publisher = ?', (note.publisher_key,)).fetchone():
                return False
            row = self._db.execute('SELECT created_at, event_id, infohash, version_seen_at FROM notes '
                                   'WHERE publisher = ?', (note.publisher_key,)).fetchone()
            if row is not None and (row['created_at'], _neg(row['event_id'])) >= (note.created_at, _neg(note.event_id)):
                return False
            seen = row['version_seen_at'] if row is not None and row['infohash'] == note.infohash else _now(at)
            self._db.execute('DELETE FROM notes WHERE publisher = ?', (note.publisher_key,))
            self._db.execute(
                'INSERT INTO notes (publisher, event_id, created_at, event_json, name, about, catalog_key, infohash, '
                'seq, sfw, nsfw, received_at, search, published_sfw, published_nsfw, version_seen_at) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (note.publisher_key, note.event_id, note.created_at, note.event.to_json(), note.publisher_name,
                 note.about, note.catalog_key, note.infohash, note.seq, note.sfw, note.nsfw, _now(at),
                 search_words(' '.join([note.publisher_name, *_tag_words(note.tags)])), note.published_sfw,
                 note.published_nsfw, seen))
            self._db.executemany('INSERT INTO note_languages VALUES (?, ?, ?)',
                                 [(note.publisher_key, code, count) for code, count in note.languages])
            self._db.executemany('INSERT INTO note_tags (publisher, tag, position, key) VALUES (?, ?, ?, ?)',
                                 [(note.publisher_key, tag, i, tag_key(tag)) for i, tag in enumerate(note.tags)])
            return True

    def note(self, publisher: str) -> NoteInfo | None:
        with self._lock:
            row = self._db.execute('SELECT * FROM notes WHERE publisher = ?', (publisher,)).fetchone()
            return self._note(row) if row else None

    def notes(self, publishers: Iterable[str]) -> dict[str, NoteInfo]:
        keys = list(publishers)
        with self._lock:
            rows = self._db.execute(f'SELECT * FROM notes WHERE publisher IN ({_marks(keys)})', keys).fetchall()
            return {r['publisher']: self._note(r) for r in rows}

    def _note(self, row: sqlite3.Row) -> NoteInfo:
        languages = tuple((r[0], r[1]) for r in self._db.execute(
            'SELECT language, count FROM note_languages WHERE publisher = ? ORDER BY count DESC, language',
            (row['publisher'],)))
        tags = tuple(r[0] for r in self._db.execute(
            'SELECT tag FROM note_tags WHERE publisher = ? ORDER BY position', (row['publisher'],)))
        return NoteInfo(publisher=row['publisher'], event_id=row['event_id'], created_at=row['created_at'],
                        name=row['name'], about=row['about'], catalog_key=row['catalog_key'], infohash=row['infohash'],
                        seq=row['seq'], sfw=row['sfw'], nsfw=row['nsfw'], languages=languages, tags=tags,
                        received_at=row['received_at'], event=Event.from_json(row['event_json']),
                        published_sfw=row['published_sfw'], published_nsfw=row['published_nsfw'],
                        version_seen_at=row['version_seen_at'])

    # --- catalogs -----------------------------------------------------------------------------------

    def open_catalog(self, publisher: str, catalog_key: str, *, link_infohash: str | None = None,
                     link_name: str = '', at: int | None = None) -> CatalogInfo:
        """A publisher's catalog, wanted (their page opened, a link followed): kept KEEP_OPENED since `at`, or
        for as long as they're followed. Their catalog key, if it was known, doesn't change (a link or note
        saying otherwise is someone else's: refused, ValueError)."""
        with self._write():
            row = self._db.execute('SELECT catalog_key FROM catalogs WHERE publisher = ?', (publisher,)).fetchone()
            if row is not None and row[0] != catalog_key:
                raise ValueError('Another catalog key than the one known for this publisher.')
            self._db.execute(
                'INSERT INTO catalogs (publisher, catalog_key, opened_at, link_infohash, link_name) '
                'VALUES (?, ?, ?, ?, ?) ON CONFLICT (publisher) DO UPDATE SET opened_at = excluded.opened_at, '
                'link_infohash = COALESCE(excluded.link_infohash, link_infohash), '
                'link_name = CASE WHEN excluded.link_name != \'\' THEN excluded.link_name ELSE link_name END',
                (publisher, catalog_key, _now(at), link_infohash, link_name))
        return self.catalog(publisher)

    def follow(self, publisher: str, on: bool = True, *, at: int | None = None) -> None:
        with self._write():
            self._db.execute('UPDATE catalogs SET followed = ?, followed_at = ?, opened_at = ? WHERE publisher = ?',
                             (int(on), _now(at) if on else None, _now(at), publisher))

    def catalog(self, publisher: str) -> CatalogInfo | None:
        with self._lock:
            row = self._db.execute(f'SELECT {_CATALOG_COLUMNS} FROM catalogs WHERE publisher = ?',
                                   (publisher,)).fetchone()
            return CatalogInfo(**_bools(dict(row), 'followed')) if row else None

    def catalogs(self, *, followed_only: bool = False) -> tuple[CatalogInfo, ...]:
        with self._lock:
            rows = self._db.execute(f'SELECT {_CATALOG_COLUMNS} FROM catalogs'
                                    f'{" WHERE followed = 1" if followed_only else ""} ORDER BY publisher')
            return tuple(CatalogInfo(**_bools(dict(r), 'followed')) for r in rows)

    def catalog_torrent(self, publisher: str) -> tuple[str, bytes] | None:
        """The catalog held's torrent: (its infohash, its info dictionary), to share it again."""
        with self._lock:
            row = self._db.execute('SELECT infohash, info FROM catalogs WHERE publisher = ? AND info IS NOT NULL',
                                   (publisher,)).fetchone()
            return (row[0], bytes(row[1])) if row else None

    def save_catalog(self, catalog: Catalog, *, infohash: str, info: bytes, at: int | None = None) -> SavedCatalog:
        """A catalog (checked, newer than the one held: the caller's to check) becomes the one held: its cards
        replace those of the last, and what changed is said. Its publisher must be in catalogs
        (open_catalog()) with this catalog key: ValueError otherwise."""
        at = _now(at)
        with self._write():
            row = self._db.execute('SELECT catalog_key FROM catalogs WHERE publisher = ?',
                                   (catalog.publisher_key,)).fetchone()
            if row is None or row[0] != catalog.catalog_key:
                raise ValueError('That catalog isn\'t one this computer wants.')
            old = {r['uuid']: (r['sha256'], r['added_at'], r['updated_at'], r['dated_at']) for r in self._db.execute(
                'SELECT uuid, sha256, added_at, updated_at, dated_at FROM cards WHERE publisher = ?',
                (catalog.publisher_key,))}
            self._db.execute('DELETE FROM cards WHERE publisher = ?', (catalog.publisher_key,))
            added, updated = [], []
            for card in catalog.cards:
                was = old.get(card.uuid)
                dated_at = min(card.published_at, at)  # (no later than when this computer first had it)
                if was is None:
                    added.append(card.uuid)
                    added_at = updated_at = at
                else:
                    added_at, updated_at = was[1], was[2]
                    if was[0] != card.sha256:
                        updated.append(card.uuid)
                        updated_at = at
                    else:  # (the same file: not published again, whatever its date says)
                        dated_at = was[3]
                self._insert_card(catalog.publisher_key, card, added_at, updated_at, dated_at)
            search = search_words(' '.join([catalog.publisher_name, *_tag_words(t for t, _ in catalog.tags())]))
            self._db.execute('UPDATE catalogs SET seq = ?, infohash = ?, info = ?, name = ?, about = ?, received_at = ?, '
                             'search = ? WHERE publisher = ?',
                             (catalog.seq, infohash, info, catalog.publisher_name, catalog.about, at, search,
                              catalog.publisher_key))
        withdrawn = tuple(sorted(set(old) - {c.uuid for c in catalog.cards}))
        return SavedCatalog(tuple(added), tuple(updated), withdrawn)

    def _insert_card(self, publisher: str, c: CardEntry, added_at: int, updated_at: int, dated_at: int) -> None:
        self._db.execute(
            'INSERT INTO cards (publisher, uuid, title, published_name, published_at, rating, spec, sha256, size, '
            'extension, infohash, description, tags, language, trackers, picture, added_at, updated_at, search, '
            'dated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (publisher, c.uuid, c.title, c.published_name, c.published_at, c.rating, c.spec, c.sha256, c.size,
             c.extension, c.infohash, c.description, json.dumps(list(c.tags)), c.language,
             json.dumps(list(c.trackers)), c.picture, added_at, updated_at,
             search_words(' '.join([c.title, c.published_name, *_tag_words(c.tags)])), dated_at))
        self._db.executemany('INSERT INTO card_tags (publisher, uuid, tag, key) VALUES (?, ?, ?, ?)',
                             [(publisher, c.uuid, t, tag_key(t)) for t in c.tags])

    def set_checked(self, publisher: str, *, at: int | None = None) -> None:
        """Its DHT pointer was asked for."""
        with self._write():
            self._db.execute('UPDATE catalogs SET checked_at = ? WHERE publisher = ?', (_now(at), publisher))

    def set_seen(self, publisher: str, *, at: int | None = None) -> None:
        """Its cards were looked at: none is new any more."""
        with self._write():
            self._db.execute('UPDATE catalogs SET seen_at = ? WHERE publisher = ?', (_now(at), publisher))

    def forget_catalog(self, publisher: str) -> None:
        """No longer wanted (unfollowed and expired, or blocked): it goes, with its cards."""
        with self._write():
            self._db.execute('DELETE FROM catalogs WHERE publisher = ?', (publisher,))

    def expired(self, *, keep: tuple[str, ...] = (), now: int | None = None) -> tuple[str, ...]:
        """The publishers whose catalog, not followed, wasn't opened for KEEP_OPENED (but `keep`: this
        computer's own)."""
        with self._lock:
            rows = self._db.execute('SELECT publisher FROM catalogs WHERE followed = 0 AND opened_at < ?',
                                    (_now(now) - KEEP_OPENED,))
            return tuple(r[0] for r in rows if r[0] not in keep)

    # --- publishers and cards, as the pages list them -------------------------------------------------

    def publishers(self, query: PublisherQuery = ALL_PUBLISHERS) -> list[PublisherRow]:
        """Publishers known by their note or their catalog (not blocked; not `exclude`), those who last
        published first (latest), with how many of their cards fit the filters: those with none left out
        (unless include_hidden; and followed ones not known yet, by note or catalog). By their catalog, if held
        (exactly); else by what their note says: NSFW hidden, at least one SFW card; languages chosen, at least
        one card in one of them (or of none said); tags hidden, at least one tag that isn't."""
        sql, args = self._publishers_sql(query)
        with self._lock:
            rows = self._db.execute(f'{sql} ORDER BY latest DESC, p.publisher LIMIT ? OFFSET ?',
                                    [*args, min(query.limit, MAX_PAGE), query.offset]).fetchall()
            keys = [r['publisher'] for r in rows]
            notes = self.notes(keys)
            out = []
            for r in rows:
                catalog, note = self.catalog(r['publisher']), notes.get(r['publisher'])
                held = catalog is not None and catalog.held
                name = (catalog.name if held else None) or (note.name if note else None) or \
                    (catalog.link_name if catalog else '')
                about = (catalog.about if held else None) or (note.about if note else '')
                tags = self._catalog_tags(r['publisher']) if held or note is None else note.tags
                out.append(PublisherRow(publisher=r['publisher'], name=name, about=about or '', shown=r['shown'],
                                        new=r['new'], tags=tags, note=note, catalog=catalog, total=r['total'],
                                        latest=r['latest']))
            return out

    def count_publishers(self, query: PublisherQuery = ALL_PUBLISHERS) -> int:
        """How many publishers publishers() finds, all pages."""
        sql, args = self._publishers_sql(query)
        with self._lock:
            return self._db.execute(f'SELECT COUNT(*) FROM ({sql})', args).fetchone()[0]

    def _publishers_sql(self, query: PublisherQuery) -> tuple[str, list]:
        f = query.filters
        langs = list(f.languages)
        hidden = _keys(f.hidden_tags)
        words = _phrases_arg(f.hidden_words)
        fits_held = (f'{"" if f.show_nsfw else " AND k.rating = ?"}'
                     f'{f" AND (k.language IS NULL OR k.language IN ({_marks(langs)}))" if langs else ""}'
                     f'{f" AND NOT EXISTS ({_HIDDEN} AND t.key IN ({_marks(hidden)}))" if hidden else ""}'
                     f'{" AND NOT mentions(k.title, k.description, ?)" if words else ""}')
        args_fits: list = ([] if f.show_nsfw else ['sfw']) + langs + hidden + words
        shown_held = f'(SELECT COUNT(*) FROM cards k WHERE k.publisher = p.publisher{fits_held})'
        latest_held = (f'COALESCE(NULLIF((SELECT COALESCE(MAX(k.dated_at), 0) FROM cards k '
                       f'WHERE k.publisher = p.publisher{fits_held}), 0), '
                       f'(SELECT COALESCE(MAX(k.dated_at), 0) FROM cards k WHERE k.publisher = p.publisher))')
        by_rating = 'n.sfw + n.nsfw' if f.show_nsfw else 'n.sfw'
        if langs:
            in_langs = (f'(SELECT COALESCE(SUM(l.count), 0) FROM note_languages l WHERE l.publisher = p.publisher '
                        f'AND l.language IN ({_marks(langs)}))')
            unknown = ('MAX(0, n.sfw + n.nsfw - (SELECT COALESCE(SUM(l.count), 0) FROM note_languages l '
                       'WHERE l.publisher = p.publisher))')
            shown_note = f'MIN({by_rating}, {in_langs} + {unknown})'
            args_note: list = list(langs)
        else:
            shown_note, args_note = by_rating, []
        if hidden:  # (their tags all hidden: none of their cards can show)
            shown_note = (f'CASE WHEN NOT EXISTS (SELECT 1 FROM note_tags t WHERE t.publisher = p.publisher) '
                          f'OR EXISTS (SELECT 1 FROM note_tags t WHERE t.publisher = p.publisher '
                          f'AND t.key NOT IN ({_marks(hidden)})) THEN {shown_note} ELSE 0 END')
            args_note = hidden + args_note
        latest_note = ('MIN(MAX(n.published_sfw, n.published_nsfw), n.version_seen_at)' if f.show_nsfw
                       else 'MIN(n.published_sfw, n.version_seen_at)')
        new = ('(SELECT COUNT(*) FROM cards k WHERE k.publisher = p.publisher AND c.followed = 1 '
               'AND k.added_at > COALESCE(c.seen_at, c.followed_at, 0))')
        where, args_where = ['p.publisher NOT IN (SELECT publisher FROM blocked)'], []
        if query.exclude:
            where.append(f'p.publisher NOT IN ({_marks(query.exclude)})')
            args_where += list(query.exclude)
        if query.followed_only:
            where.append('c.followed = 1')
        if query.unfollowed_only:
            where.append('COALESCE(c.followed, 0) = 0')
        for term in search_terms(query.text):
            where.append('(instr(COALESCE(c.search, \'\'), ?) > 0 OR instr(COALESCE(n.search, \'\'), ?) > 0)')
            args_where += [' ' + term, ' ' + term]
        if query.tag:
            where.append('(p.publisher IN (SELECT publisher FROM note_tags WHERE key = ?) '
                         'OR p.publisher IN (SELECT publisher FROM card_tags WHERE key = ?))')
            args_where += [tag_key(query.tag)] * 2
        if not query.include_hidden:
            where.append('(shown > 0 OR (c.followed = 1 AND c.seq IS NULL AND n.publisher IS NULL))')
        sql = (f'SELECT p.publisher, '
               f'CASE WHEN c.seq IS NOT NULL THEN {shown_held} ELSE COALESCE({shown_note}, 0) END AS shown, '
               f'CASE WHEN c.seq IS NOT NULL THEN {latest_held} ELSE COALESCE({latest_note}, 0) END AS latest, '
               f'CASE WHEN c.seq IS NOT NULL THEN (SELECT COUNT(*) FROM cards k WHERE k.publisher = p.publisher) '
               f'ELSE COALESCE(n.sfw + n.nsfw, 0) END AS total, {new} AS new '
               f'FROM (SELECT publisher FROM notes UNION SELECT publisher FROM catalogs) p '
               f'LEFT JOIN notes n ON n.publisher = p.publisher LEFT JOIN catalogs c ON c.publisher = p.publisher '
               f'WHERE {" AND ".join(where)}')
        return sql, [*args_fits, *args_note, *args_fits, *args_where]
    def publisher(self, publisher: str, filters: Filters = NO_FILTERS) -> PublisherRow | None:
        """One publisher, as publishers() lists them (even with no card that fits the filters)."""
        with self._lock:
            note, catalog = self.note(publisher), self.catalog(publisher)
            if (note is None and catalog is None) or self.is_blocked(publisher):
                return None
            shown = self._shown(publisher, filters, note, catalog)
            held = catalog is not None and catalog.held
            name = (catalog.name if held else None) or (note.name if note else None) or \
                (catalog.link_name if catalog else '')
            new = 0
            if catalog is not None and catalog.followed:
                new = self._db.execute('SELECT COUNT(*) FROM cards WHERE publisher = ? AND added_at > ?',
                                       (publisher, catalog.seen_at or catalog.followed_at or 0)).fetchone()[0]
            if held:
                dated = self._db.execute('SELECT * FROM cards WHERE publisher = ?', (publisher,)).fetchall()
                total = len(dated)
                latest = max((r['dated_at'] for r in dated if fits(_entry(r), filters)), default=0) or \
                    max((r['dated_at'] for r in dated), default=0)
            else:
                total = note.sfw + note.nsfw if note else 0
                latest = _note_latest(note, filters) if note else 0
            return PublisherRow(publisher=publisher, name=name or '', about=((catalog.about if held else None)
                                                                             or (note.about if note else '') or ''),
                                shown=shown, new=new,
                                tags=self._catalog_tags(publisher) if held or note is None else note.tags,
                                note=note, catalog=catalog, total=total, latest=latest)

    def _shown(self, publisher: str, f: Filters, note: NoteInfo | None, catalog: CatalogInfo | None) -> int:
        if catalog is not None and catalog.held:
            return sum(1 for c in self._cards_of(publisher) if fits(c, f))
        if note is None:
            return 0
        hidden = set(_keys(f.hidden_tags))
        if hidden and note.tags and all(tag_key(t) in hidden for t in note.tags):
            return 0
        by_rating = note.sfw + (note.nsfw if f.show_nsfw else 0)
        if not f.languages:
            return by_rating
        counts = dict(note.languages)
        unknown = max(0, note.sfw + note.nsfw - sum(counts.values()))
        return min(by_rating, sum(counts.get(code, 0) for code in f.languages) + unknown)

    def _catalog_tags(self, publisher: str) -> tuple[str, ...]:
        rows = self._db.execute('SELECT tag, COUNT(*) AS n FROM card_tags WHERE publisher = ? GROUP BY tag '
                                'ORDER BY n DESC, tag LIMIT 80', (publisher,))
        return tuple(r[0] for r in rows)

    def _cards_of(self, publisher: str) -> list[CardEntry]:
        return [_entry(r) for r in self._db.execute('SELECT * FROM cards WHERE publisher = ?', (publisher,))]

    def cards(self, query: CardQuery = ALL_CARDS) -> list[CardRow]:
        """Cards of the catalogs held (not blocked), by the query's filters, the most recently published first
        (as this computer dates them: dated_at)."""
        where, args = self._cards_where(query)
        sql = (f'SELECT k.*, c.name AS catalog_name FROM cards k JOIN catalogs c ON c.publisher = k.publisher '
               f'WHERE {" AND ".join(where)} ORDER BY k.dated_at DESC, k.publisher, k.uuid LIMIT ? OFFSET ?')
        with self._lock:
            rows = self._db.execute(sql, [*args, min(query.limit, MAX_PAGE), query.offset]).fetchall()
            return [CardRow(publisher=r['publisher'], entry=_entry(r), added_at=r['added_at'],
                            updated_at=r['updated_at'], publisher_name=r['catalog_name'] or '',
                            dated_at=r['dated_at']) for r in rows]

    def count_cards(self, query: CardQuery = ALL_CARDS) -> int:
        """How many cards cards() finds, all pages."""
        where, args = self._cards_where(query)
        with self._lock:
            return self._db.execute(f'SELECT COUNT(*) FROM cards k JOIN catalogs c ON c.publisher = k.publisher '
                                    f'WHERE {" AND ".join(where)}', args).fetchone()[0]

    def card_languages(self, query: CardQuery = ALL_CARDS) -> list[str]:
        """The languages of the cards the query finds (its own language aside), the most cards first: those a
        list of cards can be narrowed to."""
        where, args = self._cards_where(replace(query, language=''))
        sql = (f'SELECT k.language, COUNT(*) AS n FROM cards k JOIN catalogs c ON c.publisher = k.publisher '
               f'WHERE {" AND ".join(where)} AND k.language IS NOT NULL GROUP BY k.language '
               f'ORDER BY n DESC, k.language')
        with self._lock:
            return [r['language'] for r in self._db.execute(sql, args).fetchall()]

    @staticmethod
    def _cards_where(query: CardQuery) -> tuple[list[str], list]:
        f = query.filters
        where, args = ['k.publisher NOT IN (SELECT publisher FROM blocked)'], []
        if not f.show_nsfw:
            where.append('k.rating = \'sfw\'')
        if f.languages:
            where.append(f'(k.language IS NULL OR k.language IN ({_marks(f.languages)}))')
            args += list(f.languages)
        if hidden := _keys(f.hidden_tags):
            where.append(f'NOT EXISTS ({_HIDDEN} AND t.key IN ({_marks(hidden)}))')
            args += hidden
        if words := _phrases_arg(f.hidden_words):
            where.append('NOT mentions(k.title, k.description, ?)')
            args += words
        if query.publishers:
            where.append(f'k.publisher IN ({_marks(query.publishers)})')
            args += list(query.publishers)
        if query.followed_only:
            where.append('c.followed = 1')
        for term in search_terms(query.text):
            where.append('instr(k.search, ?) > 0')
            args.append(' ' + term)
        for tag in query.tags:
            where.append('EXISTS (SELECT 1 FROM card_tags t WHERE t.publisher = k.publisher AND t.uuid = k.uuid '
                         'AND t.key = ?)')
            args.append(tag_key(tag))
        if query.language:
            where.append('k.language = ?')
            args.append(query.language)
        if query.new_only:
            where.append('c.followed = 1 AND k.added_at > COALESCE(c.seen_at, c.followed_at, 0)')
        return where, args

    def card(self, publisher: str, uuid: str) -> CardRow | None:
        with self._lock:
            r = self._db.execute('SELECT k.*, c.name AS catalog_name FROM cards k JOIN catalogs c '
                                 'ON c.publisher = k.publisher WHERE k.publisher = ? AND k.uuid = ?',
                                 (publisher, uuid)).fetchone()
            return CardRow(publisher=r['publisher'], entry=_entry(r), added_at=r['added_at'],
                           updated_at=r['updated_at'], publisher_name=r['catalog_name'] or '',
                           dated_at=r['dated_at']) if r else None

    def catalog_cards(self, publisher: str) -> list[CardEntry]:
        """All the cards of a catalog held, as they are in it."""
        with self._lock:
            return sorted(self._cards_of(publisher), key=lambda c: (-c.published_at, c.uuid))

    def card_tags(self, query: CardQuery = ALL_CARDS, *, limit: int = 100) -> list[tuple[str, int]]:
        """The tags of the cards a query finds (all of them, not a page), with how many have each."""
        rows = self.cards(CardQuery(**{**_fields(query), 'limit': MAX_PAGE, 'offset': 0}))
        counted: dict[str, int] = {}
        for row in rows:
            for tag in row.entry.tags:
                counted[tag] = counted.get(tag, 0) + 1
        return sorted(counted.items(), key=lambda item: (-item[1], item[0]))[:limit]

    def known_tags(self, *, limit: int = 5000) -> list[tuple[str, int]]:
        """The tags on this computer, for completing those typed: of the cards of the catalogs held, and of the
        notes of publishers whose catalog isn't (not blocked publishers'), with how many cards have each (a note's
        tag counts once), the most first."""
        sql = ('SELECT tag, SUM(n) AS n FROM ('
               'SELECT tag, COUNT(*) AS n FROM card_tags WHERE publisher NOT IN (SELECT publisher FROM blocked) '
               'GROUP BY tag UNION ALL '
               'SELECT tag, 1 FROM note_tags WHERE publisher NOT IN (SELECT publisher FROM blocked) '
               'AND publisher NOT IN (SELECT publisher FROM catalogs WHERE seq IS NOT NULL)) '
               'GROUP BY tag ORDER BY n DESC, tag LIMIT ?')
        with self._lock:
            return [(r[0], r[1]) for r in self._db.execute(sql, (limit,))]

    def pictures_in_use(self) -> set[str]:
        """The SHA-256 of the pictures any catalog held names."""
        with self._lock:
            return {r[0] for r in self._db.execute('SELECT DISTINCT picture FROM cards WHERE picture IS NOT NULL')}

    def card_files_listed(self) -> dict[str, tuple[str, str, int, tuple[str, ...]]]:
        """The card files the catalogs held list: file name → (infohash, sha256, size, trackers)."""
        with self._lock:
            return {f'{r["sha256"]}.{r["extension"]}': (r['infohash'], r['sha256'], r['size'],
                                                        tuple(json.loads(r['trackers'])))
                    for r in self._db.execute('SELECT sha256, extension, infohash, size, trackers FROM cards')}

    # --- what this computer did ----------------------------------------------------------------------

    def record_download(self, d: Download) -> None:
        with self._write():
            self._db.execute('INSERT OR REPLACE INTO downloads VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                             (d.publisher, d.uuid, d.sha256, d.file_name, d.infohash, d.character_id, d.fingerprint,
                              d.downloaded_at))

    def downloads(self, *, publisher: str | None = None, uuid: str | None = None,
                  character_id: str | None = None) -> tuple[Download, ...]:
        """Downloads, the newest first, by publisher, card or character."""
        where, args = [], []
        for column, value in (('publisher', publisher), ('uuid', uuid), ('character_id', character_id)):
            if value is not None:
                where.append(f'{column} = ?')
                args.append(value)
        with self._lock:
            rows = self._db.execute(f'SELECT * FROM downloads{" WHERE " + " AND ".join(where) if where else ""} '
                                    f'ORDER BY downloaded_at DESC, sha256', args)
            return tuple(Download(**dict(r)) for r in rows)

    def forget_downloads(self, publisher: str, uuid: str, character_id: str, *, but: str) -> None:
        """A character replaced by a card's new version (`but`: its file's sha256): the versions it was, forgotten."""
        with self._write():
            self._db.execute('DELETE FROM downloads WHERE publisher = ? AND uuid = ? AND character_id = ? '
                             'AND sha256 != ?', (publisher, uuid, character_id, but))

    def downloaded_cards(self) -> set[tuple[str, str]]:
        """(publisher, uuid) of every card downloaded, any version."""
        with self._lock:
            return {(r[0], r[1]) for r in self._db.execute('SELECT DISTINCT publisher, uuid FROM downloads')}

    def record_source(self, uuid: str, character_id: str, fingerprint: str, *, at: int | None = None) -> None:
        with self._write():
            self._db.execute('INSERT OR REPLACE INTO sources VALUES (?, ?, ?, ?)',
                             (uuid, character_id, fingerprint, _now(at)))

    def source(self, uuid: str) -> Source | None:
        with self._lock:
            row = self._db.execute('SELECT * FROM sources WHERE uuid = ?', (uuid,)).fetchone()
            return Source(**dict(row)) if row else None

    def sources(self, *, character_id: str | None = None) -> tuple[Source, ...]:
        with self._lock:
            rows = self._db.execute('SELECT * FROM sources' + (' WHERE character_id = ?' if character_id else '') +
                                    ' ORDER BY recorded_at DESC', (character_id,) if character_id else ())
            return tuple(Source(**dict(r)) for r in rows)

    def save_torrent(self, infohash: str, sha256: str, file_name: str, metainfo: bytes) -> None:
        with self._write():
            self._db.execute('INSERT OR REPLACE INTO torrents VALUES (?, ?, ?, ?)',
                             (infohash, sha256, file_name, metainfo))

    def metainfo(self, infohash: str) -> bytes | None:
        with self._lock:
            row = self._db.execute('SELECT metainfo FROM torrents WHERE infohash = ?', (infohash,)).fetchone()
            return bytes(row[0]) if row else None

    def forget_torrents(self, keep: Iterable[str]) -> None:
        """The card files' torrents but those (infohashes) go."""
        keep = list(keep)
        with self._write():
            self._db.execute(f'DELETE FROM torrents WHERE infohash NOT IN ({_marks(keep)})', keep)

    def record_delivery(self, event_id: str, relay_url: str, state: str, *, message: str = '',
                        attempted: bool = True, at: int | None = None) -> None:
        with self._write():
            self._db.execute(
                'INSERT INTO deliveries (event_id, relay_url, state, attempts, last_attempt_at, message) '
                'VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (event_id, relay_url) DO UPDATE SET state = excluded.state, '
                'attempts = attempts + excluded.attempts, last_attempt_at = COALESCE(excluded.last_attempt_at, '
                'last_attempt_at), message = excluded.message',
                (event_id, relay_url, state, int(attempted), _now(at) if attempted else None, message[:500]))

    def deliveries(self, event_id: str) -> tuple[Delivery, ...]:
        with self._lock:
            rows = self._db.execute('SELECT relay_url, state, attempts, last_attempt_at, message FROM deliveries '
                                    'WHERE event_id = ? ORDER BY relay_url', (event_id,))
            return tuple(Delivery(**dict(r)) for r in rows)

    def forget_deliveries(self, event_id: str) -> None:
        """Where an event went (this computer's last note, replaced by a new one) is no longer kept."""
        with self._write():
            self._db.execute('DELETE FROM deliveries WHERE event_id = ?', (event_id,))

    def get(self, name: str, default: Any = None) -> Any:
        with self._lock:
            row = self._db.execute('SELECT value FROM state WHERE name = ?', (name,)).fetchone()
            return json.loads(row[0]) if row else default

    def set(self, name: str, value: Any) -> None:
        with self._write():
            self._db.execute('INSERT OR REPLACE INTO state VALUES (?, ?)', (name, json.dumps(value)))

    # --- the database -------------------------------------------------------------------------------

    @contextmanager
    def _write(self) -> Iterator[None]:
        with self._lock:
            self._db.execute('BEGIN IMMEDIATE')
            try:
                yield
            except BaseException:
                self._db.execute('ROLLBACK')
                raise
            self._db.execute('COMMIT')

    def _migrate(self) -> None:
        version = self._db.execute('PRAGMA user_version').fetchone()[0]
        self.created = version == 0  # (a new one: the app adds its default relays)
        if version > len(MIGRATIONS):
            raise StoreError(f'The database of shared cards ({self.path}) was made by a newer version of the app: '
                             f'update it, or delete the database to start a new one.')
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            try:
                self._db.executescript(f'BEGIN IMMEDIATE; {script}; PRAGMA user_version = {number}; COMMIT;')
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute('ROLLBACK')
                raise


_HIDDEN = 'SELECT 1 FROM card_tags t WHERE t.publisher = k.publisher AND t.uuid = k.uuid'
_CATALOG_COLUMNS = ('publisher, catalog_key, followed, followed_at, opened_at, link_infohash, link_name, seq, infohash, '
                    'name, about, received_at, checked_at, seen_at')


def fits(card: CardEntry, filters: Filters) -> bool:
    """Whether a card is shown: NSFW only if they are; in one of the languages, or of none, if any is chosen;
    none of its tags hidden (by tag_key(): hiding 'call-of-duty' hides 'callofduty'); none of the words hidden
    in its name or description."""
    if card.rating == 'nsfw' and not filters.show_nsfw:
        return False
    if filters.hidden_tags and {tag_key(t) for t in card.tags} & set(_keys(filters.hidden_tags)):
        return False
    if filters.hidden_words and mentions(card.title, card.description, filters.hidden_words):
        return False
    return not filters.languages or card.language is None or card.language in filters.languages


def _note_latest(note: NoteInfo, f: Filters) -> int:
    """When a publisher last published, as their note says (the SFW date only, with NSFW hidden), and no later
    than when this computer first had a note of that catalog version."""
    said = max(note.published_sfw, note.published_nsfw) if f.show_nsfw else note.published_sfw
    return min(said, note.version_seen_at)


def _keys(tags: Iterable[str]) -> list[str]:
    """Tags as they're matched (tag_key()), each once, none empty."""
    return list(dict.fromkeys(k for t in tags if (k := tag_key(t))))


def _tag_words(tags: Iterable[str]) -> list[str]:
    """Tags as they're searched: their words, and the tag without its dashes ('call-of-duty': call, of, duty and
    callofduty), so that 'callofduty' typed finds it."""
    out: list[str] = []
    for tag in tags:
        out.append(tag)
        if '-' in tag:
            out.append(tag.replace('-', ''))
    return out


def _entry(r: sqlite3.Row) -> CardEntry:
    return CardEntry(uuid=r['uuid'], title=r['title'], published_name=r['published_name'],
                     published_at=r['published_at'], rating=r['rating'], spec=r['spec'], sha256=r['sha256'],
                     size=r['size'], extension=r['extension'], infohash=r['infohash'], description=r['description'],
                     tags=tuple(json.loads(r['tags'])), language=r['language'],
                     trackers=tuple(json.loads(r['trackers'])), picture=r['picture'])


def _bools(row: dict, *names: str) -> dict:
    for name in names:
        row[name] = bool(row[name])
    return row


def _fields(query: Any) -> dict:
    return {name: getattr(query, name) for name in query.__dataclass_fields__}


def _marks(values: Iterable) -> str:
    return ','.join('?' * len(list(values)))


def _now(at: int | None) -> int:
    return int(time.time()) if at is None else at


def _neg(event_id: str) -> tuple[int, ...]:
    """For comparing notes of the same second: the smaller id wins, as relays keep it."""
    return tuple(-b for b in bytes.fromhex(event_id))


def normalize_relay_url(url: str) -> str:
    """A relay's address, written one way: wss://relay.example.com (ws:// too, for a relay on this computer
    or network). ValueError if it isn't one."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    if scheme not in ('wss', 'ws') or not parts.hostname or parts.username or parts.password or parts.fragment:
        raise ValueError(f'not a relay\'s address (wss://...): {url!r}')
    try:
        port = parts.port
    except ValueError:
        raise ValueError(f'not a relay\'s address (its port): {url!r}') from None
    host = parts.hostname.lower()
    host = f'[{host}]' if ':' in host else host
    path = parts.path.rstrip('/')
    text = f'{scheme}://{host}{f":{port}" if port else ""}{path}{f"?{parts.query}" if parts.query else ""}'
    if len(text) > 256 or any(c.isspace() for c in text):
        raise ValueError(f'not a relay\'s address: {url!r}')
    return text


_WORD = re.compile(r'[^\W_]+')
_SPACELESS_RANGES = ('\u0e00-\u0eff\u1000-\u109f\u1100-\u11ff\u1780-\u17ff\u3040-\u30ff\u3130-\u318f'
                     '\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff\U00020000-\U0003134f')
_SPACELESS = re.compile(f'[{_SPACELESS_RANGES}]')
_SPACELESS_LETTER = re.compile(f'[{_SPACELESS_RANGES}]|[^{_SPACELESS_RANGES}]+')


def fold(text: str) -> str:
    """Text as it's searched: without case or accents ('Café' → 'cafe')."""
    decomposed = unicodedata.normalize('NFKD', text)
    return unicodedata.normalize('NFC', ''.join(c for c in decomposed if not unicodedata.combining(c))).casefold()


def search_words(text: str | None) -> str:
    """Text as it's searched: folded, cut into words, each preceded by a space, so that a word typed is found
    at the start of one: instr(text, ' ' + typed). Each letter of the scripts written without spaces
    (Chinese, Japanese, Thai...) is a word."""
    words: list[str] = []
    for word in _WORD.findall(fold(text or '')):
        words += _SPACELESS_LETTER.findall(word) if _SPACELESS.search(word) else [word]
    return ' ' + ' '.join(words) + ' '


def search_terms(text: str | None) -> list[str]:
    return list(dict.fromkeys(search_words(text).split()))


def mentions(title: str, description: str, phrases: Iterable[str]) -> bool:
    """Whether a card's name or description mentions one of the phrases, as whole words, whatever their case
    and accents: 'call of duty' in 'Ghost (Call of Duty: MW2)', not 'duty' in 'dutyful'."""
    text = search_words(f'{title}\n{description}')
    return any(words.strip() and words in text for words in map(search_words, phrases))


def _mentions_sql(title: str | None, description: str | None, phrases: str) -> int:
    return int(mentions(title or '', description or '', json.loads(phrases)))


def _phrases_arg(phrases: Iterable[str]) -> list[str]:
    """The words hidden, as mentions() takes them in SQL (one JSON argument; none: no argument)."""
    phrases = [p for p in phrases if p.strip()]
    return [json.dumps(phrases)] if phrases else []
