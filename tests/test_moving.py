"""Moving from per-card announcements to catalogs, once (rpapp/publishing/moving.py, Sharing.move()): an old
database (as the old app's last version left it: written here with its SQL, the old code being gone), its
announcements those of tests/card_announcements.json."""
import asyncio
import base64
import json
import sqlite3
from pathlib import Path

import pytest

pytest.importorskip('coincurve', reason='coincurve (sharing cards) is installed for Python 3.13 and earlier')
pytest.importorskip('libtorrent', reason='libtorrent (sharing files) is installed for Python 3.13 and earlier')

from fake_relay import FakeRelay  # noqa: E402

from rpapp.publishing import identity, moving, nostr  # noqa: E402
from rpapp.publishing.seeder import TorrentSession  # noqa: E402
from rpapp.publishing.sharing import Sharing  # noqa: E402

VECTORS = json.loads((Path(__file__).parent / 'card_announcements.json').read_text(encoding='utf-8'))
K1 = bytes.fromhex(VECTORS['keys']['publisher_1']['secret'])
FILE = base64.b64decode(VECTORS['file']['base64'])
OLD_SCHEMA = """
CREATE TABLE publications (event_id TEXT PRIMARY KEY, publisher_key TEXT NOT NULL, card_uuid TEXT NOT NULL,
    created_at INTEGER NOT NULL, file_sha256 TEXT NOT NULL, event_json TEXT NOT NULL);
CREATE TABLE withdrawals (event_id TEXT PRIMARY KEY, publisher_key TEXT NOT NULL);
CREATE TABLE withdrawn_events (withdrawal_id TEXT NOT NULL, event_id TEXT NOT NULL);
CREATE VIEW live_publications AS SELECT p.* FROM publications p
    WHERE NOT EXISTS (SELECT 1 FROM withdrawn_events w JOIN withdrawals d ON d.event_id = w.withdrawal_id
                      WHERE w.event_id = p.event_id AND d.publisher_key = p.publisher_key);
CREATE VIEW latest_publications AS SELECT p.* FROM live_publications p
    WHERE NOT EXISTS (SELECT 1 FROM live_publications q WHERE q.publisher_key = p.publisher_key
                      AND q.card_uuid = p.card_uuid AND (q.created_at > p.created_at
                      OR (q.created_at = p.created_at AND q.event_id < p.event_id)));
CREATE TABLE blocked_publishers (public_key TEXT PRIMARY KEY, blocked_at INTEGER NOT NULL, name TEXT NOT NULL DEFAULT '');
CREATE TABLE relays (url TEXT PRIMARY KEY, read INTEGER NOT NULL DEFAULT 1, write INTEGER NOT NULL DEFAULT 1,
    added_at INTEGER NOT NULL);
CREATE TABLE downloads (character_id TEXT PRIMARY KEY, event_id TEXT NOT NULL, infohash TEXT NOT NULL,
    file_name TEXT NOT NULL, downloaded_at INTEGER NOT NULL, fingerprint TEXT NOT NULL DEFAULT '');
CREATE TABLE publication_sources (event_id TEXT PRIMARY KEY, character_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
    recorded_at INTEGER NOT NULL);
"""


def vector(name):
    return next(v for v in VECTORS['valid'] if v['name'] == name)


def old_database(folder: Path, relay_url: str) -> None:
    """The old app's sharing folder: its database, the card file it published, its key."""
    sharing = folder / 'sharing'
    (sharing / 'files').mkdir(parents=True)
    (sharing / 'files' / VECTORS['file']['name']).write_bytes(FILE)
    db = sqlite3.connect(sharing / moving.OLD_NAME)
    db.executescript(OLD_SCHEMA)
    for name in ('example', 'new_version', 'other_publisher'):
        e, x = vector(name)['event'], vector(name)['expected']
        db.execute('INSERT INTO publications VALUES (?, ?, ?, ?, ?, ?)',
                   (e['id'], e['pubkey'], x['card_uuid'], e['created_at'], x['sha256'], json.dumps(e)))
    other = vector('other_publisher')
    db.execute('INSERT INTO downloads VALUES (?, ?, ?, ?, ?, ?)',
               ('char-reika-alt', other['event']['id'], other['expected']['infohash'], other['expected']['file_name'],
                1775200000, 'fp-alt'))
    db.execute('INSERT INTO publication_sources VALUES (?, ?, ?, ?)', (vector('new_version')['event']['id'],
                                                                       'char-reika', 'fp-reika', 1773599400))
    db.execute('INSERT INTO blocked_publishers VALUES (?, ?, ?)', ('ab' * 32, 1700000000, 'Spammer'))
    db.execute('INSERT INTO relays VALUES (?, 1, 1, 1600000000)', (relay_url,))
    db.commit()
    db.close()


async def test_moving_once(tmp_path):
    async with FakeRelay() as relay:
        old_database(tmp_path, relay.url)
        key_file = identity.key_path(tmp_path)
        identity.import_identity(key_file, nostr.to_nsec(K1))  # (the key that published them)
        session = TorrentSession(listen='127.0.0.1:0', dht=False, local_discovery=False, port_mapping=False,
                                 trackers=())
        sharing = Sharing(tmp_path, key_file=key_file, default_relays=['wss://never.example'], session=session)
        sharing.find_timeout, sharing.relay_timeout = 2, 5
        try:
            assert [r.url for r in sharing.store.relays()] == []  # (not the defaults: the old database's, coming)
            assert await sharing.move()
            assert not (tmp_path / 'sharing' / moving.OLD_NAME).exists()  # (gone, once)
            assert not await sharing.move()
            assert [r.url for r in sharing.store.relays()] == [relay.url]
            assert [(b.publisher, b.name) for b in sharing.store.blocked()] == [('ab' * 32, 'Spammer')]
            other = vector('other_publisher')['expected']
            [download] = sharing.store.downloads(character_id='char-reika-alt')
            assert (download.publisher, download.uuid, download.sha256, download.fingerprint) == \
                (other['publisher_key'], other['card_uuid'], other['sha256'], 'fp-alt')

            me = nostr.public_key(K1)
            [card] = sharing.store.catalog_cards(me)  # (its latest version, in the catalog)
            latest = vector('new_version')['expected']
            assert (card.uuid, card.title, card.description, card.published_at, card.tags) == \
                (latest['card_uuid'], latest['title'], latest['description'], latest['created_at'],
                 tuple(latest['tags']))
            assert card.picture and sharing.picture_path(card.picture)  # (from the PNG card's own)
            assert sharing.store.source(card.uuid).character_id == 'char-reika'
            assert card.infohash in sharing.session.sharing()  # (its file shared, from here)
            assert sharing.store.catalog(me).seq >= latest['created_at']

            async def arrived() -> bool:
                kinds = sorted(e['kind'] for e in relay.events.values())
                return kinds == [5, 32003]
            for _ in range(200):
                if await arrived():
                    break
                await asyncio.sleep(0.05)
            [withdrawal] = [e for e in relay.events.values() if e['kind'] == 5]
            assert {t[1] for t in withdrawal['tags'] if t[0] == 'e'} == {vector('example')['event']['id'],
                                                                         vector('new_version')['event']['id']}
            assert ['t', moving.MARKER] in withdrawal['tags'] and withdrawal['pubkey'] == me
            assert sharing.store.get('withdrawals')['events'][0]['id'] == withdrawal['id']
        finally:
            await sharing.close()


def test_reading_an_old_database_without_a_key(tmp_path):
    old_database(tmp_path, 'ws://127.0.0.1:1')
    old = moving.read_old(tmp_path / 'sharing' / moving.OLD_NAME, ())
    assert old.own_cards == [] and len(old.downloads) == 1 and old.relays and old.blocked


def test_a_damaged_announcement_is_skipped():
    assert moving._entry('{"not": "an event"}') is None
    assert moving._entry('not json') is None
