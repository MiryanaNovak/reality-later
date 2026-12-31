"""Moving from per-card announcements (docs/card-announcements.md) to catalogs (docs/card-catalogs.md), once, at
the first start of the version that uses catalogs (the sharing service does it: Sharing.move()).

From the old database (sharing/catalog.sqlite3), what's still needed comes over: the relays, the publishers
blocked, the cards downloaded (and the characters they became); this computer's own cards, the latest version
of each, go into its catalog (with the characters they were published from); its old announcements are
withdrawn, once (a withdrawal per key, as the old format has them: kind 5). The announcements received from
others are dropped: nobody follows anyone yet. Then the old database goes.

This reads the old database with SQL of its own (as its last version, 8, has it), so that nothing else of the
old format's code is needed.
"""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import nostr
from .catalog_format import CardEntry, language_code, normalize_tags, valid_trackers
from .nostr import Event
from .store import Download

OLD_NAME = 'catalog.sqlite3'
KIND_CARD = 2003                       # the old announcements' kind (NIP-35)
KIND_WITHDRAWAL = 5                    # NIP-09's deletion requests
MARKER = 'ai-roleplay-character-card'  # the old announcements' t tag
PER_WITHDRAWAL = 98                    # publications one withdrawal names (an event has 100 tags at most)
REASON = 'Moved: this card is now shared in its publisher\'s catalog.'


@dataclass
class OldCard:
    """One of this computer's cards, as its latest announcement had it."""
    publisher: str
    entry: CardEntry
    character_id: str = ''             # what it was published from
    fingerprint: str = ''


@dataclass
class Old:
    """What the old database has that's still needed."""
    relays: list[tuple[str, bool, bool, int]] = field(default_factory=list)   # url, read, write, added at
    blocked: list[tuple[str, str, int]] = field(default_factory=list)         # key, name, blocked at
    downloads: list[Download] = field(default_factory=list)
    own_cards: list[OldCard] = field(default_factory=list)                    # their latest versions
    own_events: dict[str, list[str]] = field(default_factory=dict)            # key → publications to withdraw


def old_database(folder: Path) -> Path | None:
    path = folder / OLD_NAME
    return path if path.is_file() else None


def read_old(path: Path, own_keys: tuple[str, ...]) -> Old:
    """What the old database at `path` has that's still needed (own_keys: this computer's keys, the one in
    use first). Opened read-only: it isn't changed."""
    db = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}
        old = Old()
        if 'relays' in tables:
            old.relays = [(r['url'], bool(r['read']), bool(r['write']), r['added_at'])
                          for r in db.execute('SELECT * FROM relays ORDER BY added_at, url')]
        if 'blocked_publishers' in tables:
            names = 'name' in {r[1] for r in db.execute('PRAGMA table_info(blocked_publishers)')}
            old.blocked = [(r['public_key'], r['name'] if names else '', r['blocked_at'])
                           for r in db.execute('SELECT * FROM blocked_publishers')]
        if 'publications' not in tables:
            return old
        if 'downloads' in tables:
            columns = {r[1] for r in db.execute('PRAGMA table_info(downloads)')}
            for r in db.execute('SELECT d.*, p.publisher_key, p.card_uuid, p.file_sha256 FROM downloads d '
                                'JOIN publications p ON p.event_id = d.event_id'):
                old.downloads.append(Download(
                    publisher=r['publisher_key'], uuid=r['card_uuid'], sha256=r['file_sha256'],
                    file_name=r['file_name'], infohash=r['infohash'], character_id=r['character_id'],
                    fingerprint=r['fingerprint'] if 'fingerprint' in columns else '',
                    downloaded_at=r['downloaded_at']))
        if not own_keys:
            return old
        marks = ','.join('?' * len(own_keys))
        live = 'live_publications' if 'live_publications' in tables else 'publications'
        for r in db.execute(f'SELECT event_id, publisher_key FROM {live} WHERE publisher_key IN ({marks}) '
                            f'ORDER BY created_at, event_id', own_keys):
            old.own_events.setdefault(r['publisher_key'], []).append(r['event_id'])
        sources = {}
        if 'publication_sources' in tables:
            sources = {r['event_id']: (r['character_id'], r['fingerprint'])
                       for r in db.execute('SELECT * FROM publication_sources')}
        latest = 'latest_publications' if 'latest_publications' in tables else live
        seen: set[str] = set()
        # (each card's latest version, of any of this computer's keys: the one in use first)
        rows = db.execute(f'SELECT event_id, publisher_key, card_uuid, event_json FROM {latest} '
                          f'WHERE publisher_key IN ({marks}) ORDER BY created_at DESC, event_id', own_keys)
        by_key = sorted(rows, key=lambda r: own_keys.index(r['publisher_key']))
        for r in by_key:
            if r['card_uuid'] in seen:
                continue
            entry = _entry(r['event_json'])
            if entry is None:
                continue
            seen.add(r['card_uuid'])
            character_id, fingerprint = sources.get(r['event_id'], ('', ''))
            old.own_cards.append(OldCard(r['publisher_key'], entry, character_id, fingerprint))
        return old
    finally:
        db.close()


def _entry(event_json: str) -> CardEntry | None:
    """A card, as an old announcement had it (None: not one, after all)."""
    try:
        event = json.loads(event_json)
        tags: dict[str, list[list[str]]] = {}
        for tag in event['tags']:
            if isinstance(tag, list) and tag and all(isinstance(t, str) for t in tag):
                tags.setdefault(tag[0], []).append(tag)

        def one(name: str, index: int = 1) -> str:
            return tags[name][0][index]
        file_name, size = one('file'), int(one('file', 2))
        rating = 'nsfw' if one('rating') == 'nsfw' or 'content-warning' in tags else 'sfw'
        language = next((t[1] for t in tags.get('l', []) if len(t) > 2 and t[2] == 'ISO-639-1'), None)
        return CardEntry(
            uuid=one('uuid'), title=one('title'), published_name=one('publisher'),
            published_at=int(event['created_at']), rating=rating, spec=one('spec'), sha256=one('sha256'),
            size=size, extension=file_name.rsplit('.', 1)[-1], infohash=one('x'), description=event['content'],
            tags=normalize_tags(t[1] for t in tags.get('t', []) if len(t) > 1 and t[1] != MARKER),
            language=language_code(language), trackers=valid_trackers(t[1] for t in tags.get('tracker', []) if len(t) > 1))
    except (KeyError, IndexError, ValueError, TypeError):
        return None


def withdrawals(event_ids: list[str], secret: bytes) -> list[Event]:
    """Withdrawals of these old announcements, signed by their key (several, if there are many)."""
    out = []
    for start in range(0, len(event_ids), PER_WITHDRAWAL):
        some = event_ids[start:start + PER_WITHDRAWAL]
        tags = [['e', i] for i in some] + [['k', str(KIND_CARD)], ['t', MARKER]]
        out.append(nostr.sign(secret, kind=KIND_WITHDRAWAL, tags=tags, content=REASON, created_at=int(time.time())))
    return out


def remove_old(path: Path) -> None:
    """The old database goes (with SQLite's files beside it)."""
    for suffix in ('', '-wal', '-shm'):
        Path(f'{path}{suffix}').unlink(missing_ok=True)
