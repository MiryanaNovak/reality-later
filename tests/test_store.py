"""What the app knows of shared cards (rpapp/publishing/store.py): notes, catalogs and their cards, the lists the
pages show (filters, counts, search), downloads, sources, deliveries; with the catalogs' test vectors."""
import json
from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip('coincurve', reason='coincurve (sharing cards) is installed for Python 3.13 and earlier')

from rpapp.publishing import catalog_format as cf
from rpapp.publishing import nostr
from rpapp.publishing.store import (
    KEEP_OPENED,
    CardQuery,
    Download,
    Filters,
    PublisherQuery,
    SharingStore,
    StoreError,
    fits,
    mentions,
    normalize_relay_url,
    search_words,
)

VECTORS = json.loads((Path(__file__).parent / 'card_catalogs.json').read_text(encoding='utf-8'))
NOW = VECTORS['now']
K1 = bytes.fromhex(VECTORS['keys']['publisher_1']['nostr_secret'])
P1 = VECTORS['keys']['publisher_1']['nostr_public']
P2 = VECTORS['keys']['publisher_2']['nostr_public']


def vector(name: str) -> dict:
    return next(v for v in VECTORS['valid'] if v['name'] == name)


def catalog(name: str) -> cf.Catalog:
    v = vector(name)
    return cf.check_catalog(v['catalog_json'].encode(), v['catalog_sig'].encode(), now=NOW)


def note(name: str) -> cf.CatalogNote:
    return cf.check_note(vector(name)['note']['event'], now=NOW)


def held(store: SharingStore, name: str, *, at: int = NOW) -> None:
    c = catalog(name)
    store.open_catalog(c.publisher_key, c.catalog_key, at=at)
    store.save_catalog(c, infohash=vector(name)['torrent']['infohash'], info=b'info', at=at)


@pytest.fixture
def store():
    s = SharingStore(':memory:')
    yield s
    s.close()


def test_notes_newest_kept(store):
    old, new = note('example'), note('new_version')
    assert store.save_note(new) and not store.save_note(old)  # (an older one doesn't replace it)
    kept = store.note(P1)
    assert (kept.seq, kept.name, kept.event_id) == (new.seq, 'Marie L.', new.event_id)
    assert kept.event.to_dict() == vector('new_version')['note']['event']
    same_second = cf.build_note(K1, catalog('example'), '0' * 40, created_at=new.created_at, aux=bytes(32))
    assert store.save_note(same_second) == (same_second.event_id < new.event_id)  # (the smaller id, as relays)


def test_publishers_from_notes_and_catalogs(store):
    store.save_note(note('example'))         # Marie: 1 SFW (en), 1 NSFW (fr)
    store.save_note(note('other_publisher'))  # the other: 1 NSFW, no language
    rows = store.publishers()
    assert [(r.publisher, r.shown) for r in rows] == [(P1, 1)]  # (NSFW hidden: the other has none to show)
    nsfw = Filters(show_nsfw=True)
    assert {r.publisher: r.shown for r in store.publishers(PublisherQuery(filters=nsfw))} == {P1: 2, P2: 1}
    french = Filters(show_nsfw=True, languages=('fr',))
    assert {r.publisher: r.shown for r in store.publishers(PublisherQuery(filters=french))} == {P1: 1, P2: 1}
    # (from a note: its counts aren't by rating and language at once, so it's a hint: at most the SFW ones, and
    # at most those in the languages chosen, or of none)
    assert store.publishers(PublisherQuery(filters=Filters(languages=('de',)))) == []
    assert [r.publisher for r in store.publishers(PublisherQuery(text='Mar', filters=nsfw))] == [P2, P1]
    assert [r.publisher for r in store.publishers(PublisherQuery(tag='university', filters=nsfw))] == [P1]
    assert store.publishers(PublisherQuery(exclude=(P1,))) == []

    held(store, 'example')  # (once its catalog is here, it's counted there, exactly)
    row = store.publisher(P1, Filters(show_nsfw=True, languages=('fr',)))
    assert (row.shown, row.name, row.followed) == (1, 'Marie', False)
    assert store.publisher(P1).tags == ('anime', 'roleplay', 'romance', 'slice-of-life', 'university')


def test_cards_of_the_catalogs_held(store):
    held(store, 'example')
    held(store, 'other_publisher')
    titles = lambda **q: [c.entry.title for c in store.cards(CardQuery(**q))]
    assert titles() == ['Reika Shichijo']
    assert titles(filters=Filters(show_nsfw=True)) == ['Reika (alt)', 'Reika Shichijo', 'Hana']
    assert titles(filters=Filters(show_nsfw=True, languages=('fr',))) == ['Reika (alt)', 'Hana']  # (none: shown)
    assert titles(filters=Filters(show_nsfw=True), text='shichi') == ['Reika Shichijo']
    assert titles(filters=Filters(show_nsfw=True), tags=('romance',)) == ['Hana']
    assert titles(filters=Filters(show_nsfw=True), language='en') == ['Reika Shichijo']
    assert titles(filters=Filters(show_nsfw=True), publishers=(P2,)) == ['Reika (alt)']
    row = store.card(P1, catalog('example').cards[0].uuid)
    assert row.entry == catalog('example').cards[0] and row.publisher_name == 'Marie'
    assert store.card_tags(CardQuery(filters=Filters(show_nsfw=True)))[0] == ('anime', 1)
    assert store.card_languages(CardQuery(filters=Filters(show_nsfw=True))) == ['en', 'fr']
    assert store.card_languages(CardQuery(filters=Filters(show_nsfw=True), language='fr')) == ['en', 'fr']
    assert store.card_languages() == ['en']  # (NSFW hidden: Hana's French isn't there)
    assert store.pictures_in_use() == {catalog('example').cards[0].picture}


def test_a_new_version_of_a_catalog(store):
    held(store, 'example', at=1000)
    store.follow(P1, at=1001)
    saved = store.save_catalog(catalog('new_version'), infohash=vector('new_version')['torrent']['infohash'],
                               info=b'x', at=2000)
    reika, hana = (c.uuid for c in catalog('example').cards)
    mira = next(c.uuid for c in catalog('new_version').cards if c.title == 'Mira')
    assert saved.added == (mira,) and saved.withdrawn == (hana,)
    assert saved.updated == ()  # (Reika's file is the same: a new description isn't a new version of its file)
    row = store.card(P1, reika)
    assert row.added_at == 1000 and row.entry.description.endswith('Now with a rival.')
    assert [c.entry.title for c in store.cards(CardQuery(new_only=True))] == ['Mira']  # (new since followed)
    assert store.publisher(P1).new == 1
    store.set_seen(P1, at=3000)
    assert store.publisher(P1).new == 0 and store.cards(CardQuery(new_only=True)) == []
    with pytest.raises(ValueError):  # (not a catalog this computer wants: the other publisher's)
        store.save_catalog(catalog('other_publisher'), infohash='0' * 40, info=b'')


def test_cards_dated_as_this_computer_had_them(store):
    """A card's date: no later than when this computer first had that version of it; a new version with the same
    file keeps its date, whatever its catalog says (a publisher's word only goes so far)."""
    held(store, 'example', at=NOW)
    reika, hana = catalog('example').cards
    assert store.card(P1, reika.uuid).dated_at == reika.published_at  # (before it came)
    later = NOW + 10
    store.save_catalog(catalog('new_version'), infohash=vector('new_version')['torrent']['infohash'], info=b'x',
                       at=later)
    again = next(c for c in catalog('new_version').cards if c.uuid == reika.uuid)
    assert again.published_at > reika.published_at and again.sha256 == reika.sha256
    assert store.card(P1, reika.uuid).dated_at == reika.published_at  # (the same file: not published again)
    mira = next(c for c in catalog('new_version').cards if c.title == 'Mira')
    assert store.card(P1, mira.uuid).dated_at == mira.published_at
    assert [c.entry.title for c in store.cards()][0] == 'Mira'  # (the most recently published first)

    early = SharingStore(':memory:')
    held(early, 'example', at=1000)  # (this computer had it before the dates its catalog says)
    assert {c.dated_at for c in early.cards(CardQuery(filters=Filters(show_nsfw=True)))} == {1000}
    early.close()


def test_when_publishers_last_published(store):
    """Publishers by when they last published: their catalog's dates, else their note's (the SFW date, with
    NSFW hidden), no later than when this computer first had that catalog version."""
    store.save_note(note('example'), at=NOW)                # P1: SFW 2026-01-01, NSFW 2025-12-31
    store.save_note(note('other_publisher'), at=NOW)        # P2: NSFW 2026-04-01 only
    everyone = PublisherQuery(filters=Filters(show_nsfw=True))
    assert [(r.publisher, r.latest, r.total) for r in store.publishers(everyone)] == [
        (P2, 1775001600, 1), (P1, 1767225600, 2)]
    assert [(r.publisher, r.latest) for r in store.publishers()] == [(P1, 1767225600)]  # (NSFW hidden: P2 gone)

    capped = SharingStore(':memory:')
    capped.save_note(note('example'), at=1000)  # (had before the date it says)
    assert capped.publishers()[0].latest == 1000
    newer = cf.build_note(K1, catalog('example'), note('example').infohash, created_at=NOW, aux=bytes(32))
    capped.save_note(newer, at=NOW)  # (sent again, the same catalog version: still first had at 1000)
    assert capped.note(P1).version_seen_at == 1000 and capped.publisher(P1).latest == 1000
    capped.close()

    held(store, 'new_version')  # (their catalog: its dates)
    assert store.publisher(P1, Filters(show_nsfw=True)).latest == 1779278400
    assert store.publisher(P1).total == 2


def test_publishers_followed_or_not(store):
    """Discover: those not followed; Following: those followed, and those the filters hide among them."""
    store.save_note(note('example'), at=NOW)
    store.save_note(note('other_publisher'), at=NOW)
    held(store, 'example')
    store.follow(P1)
    shown = Filters(show_nsfw=True)
    assert [r.publisher for r in store.publishers(PublisherQuery(filters=shown, unfollowed_only=True))] == [P2]
    assert [r.publisher for r in store.publishers(PublisherQuery(filters=shown, followed_only=True))] == [P1]
    hiding = Filters(show_nsfw=True, hidden_words=('reika', 'hana'))  # (both their cards)
    assert store.publishers(PublisherQuery(filters=hiding, followed_only=True)) == []
    [hidden] = store.publishers(PublisherQuery(filters=hiding, followed_only=True, include_hidden=True))
    assert (hidden.publisher, hidden.shown, hidden.total) == (P1, 0, 2)
    all_tags = Filters(show_nsfw=True, hidden_tags=tuple(note('example').tags))
    assert store.publisher(P1, all_tags).shown == 0  # (their catalog: none of their cards left)
    store.follow(P1, False)
    store.forget_catalog(P1)
    assert [r.publisher for r in store.publishers(PublisherQuery(filters=all_tags))] == [P2]  # (by note: all hidden)
    assert store.publisher(P1, all_tags).shown == 0


def test_catalogs_kept_followed_or_opened(store):
    c = catalog('example')
    store.open_catalog(P1, c.catalog_key, at=1000)
    with pytest.raises(ValueError):  # (another catalog key for the same publisher: not theirs)
        store.open_catalog(P1, '0' * 64)
    assert not store.catalog(P1).held
    assert store.expired(now=1000 + KEEP_OPENED - 1) == ()
    assert store.expired(now=1000 + KEEP_OPENED + 1) == (P1,)
    assert store.expired(keep=(P1,), now=1000 + KEEP_OPENED + 1) == ()  # (this computer's own)
    store.follow(P1, at=1500)
    assert store.expired(now=10 ** 10) == ()
    store.open_catalog(P1, c.catalog_key, link_infohash='ab' * 20, link_name='Marie', at=2000)
    info = store.catalog(P1)
    assert (info.followed, info.link_infohash, info.link_name, info.opened_at) == (True, 'ab' * 20, 'Marie', 2000)
    assert [r.name for r in store.publishers(PublisherQuery(followed_only=True))] == ['Marie']  # (none here yet)
    store.forget_catalog(P1)
    assert store.catalog(P1) is None


def test_blocking(store):
    store.save_note(note('example'))
    held(store, 'example')
    store.block(P1, name='Marie', at=5)
    assert store.note(P1) is None and store.catalog(P1) is None and store.cards() == []
    assert not store.save_note(note('new_version'))  # (refused from then on)
    assert [(b.publisher, b.name) for b in store.blocked()] == [(P1, 'Marie')] and store.is_blocked(P1)
    assert store.blocked_keys() == {P1}
    store.unblock(P1)
    assert store.save_note(note('new_version'))


def test_downloads_sources_torrents_deliveries_and_state(store):
    d = Download(publisher=P1, uuid='u', sha256='a' * 64, file_name='a.png', infohash='b' * 40, character_id='c1',
                 fingerprint='f', downloaded_at=10)
    store.record_download(d)
    store.record_download(replace(d, character_id='c2', downloaded_at=20))
    assert [x.character_id for x in store.downloads(publisher=P1)] == ['c2', 'c1']
    assert store.downloads(character_id='c1') == (d,) and store.downloaded_cards() == {(P1, 'u')}
    store.record_source('u', 'c1', 'f1', at=1)
    store.record_source('u', 'c3', 'f3', at=2)
    assert store.source('u').character_id == 'c3' and [s.uuid for s in store.sources(character_id='c3')] == ['u']
    store.save_torrent('b' * 40, 'a' * 64, 'a.png', b'meta')
    assert store.metainfo('b' * 40) == b'meta'
    store.forget_torrents(keep=[])
    assert store.metainfo('b' * 40) is None
    store.record_delivery('e1', 'wss://a', 'pending', message='down', at=1)
    store.record_delivery('e1', 'wss://a', 'accepted', at=2)
    assert [(x.state, x.attempts) for x in store.deliveries('e1')] == [('accepted', 2)]
    store.record_delivery('e1', 'wss://b', 'held', attempted=False)
    assert [x.attempts for x in store.deliveries('e1')] == [2, 0]
    store.forget_deliveries('e1')
    assert store.deliveries('e1') == ()
    assert store.get('pointer', {}) == {}
    store.set('pointer', {'at': 1, 'seq': 2})
    assert store.get('pointer') == {'at': 1, 'seq': 2}


def test_relays(store):
    store.add_relay('WSS://Relay.Example.com/', at=1)
    store.add_relay('ws://127.0.0.1:7000', write=False, at=2)
    assert [(r.url, r.read, r.write) for r in store.relays()] == [
        ('wss://relay.example.com', True, True), ('ws://127.0.0.1:7000', True, False)]
    store.relay_result('wss://relay.example.com', error='down', at=5)
    assert store.relay('wss://relay.example.com').last_error == 'down'
    store.relay_result('wss://relay.example.com', error=None, at=6)
    assert store.relay('wss://relay.example.com').last_success_at == 6
    store.remove_relay('wss://relay.example.com/')
    assert [r.url for r in store.relays()] == ['ws://127.0.0.1:7000']
    for bad in ('https://relay.example.com', 'wss://user:pw@relay.example.com', 'wss://'):
        with pytest.raises(ValueError):
            normalize_relay_url(bad)


def test_search_words():
    assert search_words('Jean-Luc Café') == ' jean luc cafe '
    assert search_words('東京') == ' 東 京 '


def test_a_damaged_database(tmp_path):
    path = tmp_path / 'sharing.sqlite3'
    path.write_bytes(b'not a database' * 100)
    with pytest.raises(StoreError, match='deleting it starts a new one'):
        SharingStore(path)


def test_made_by_a_newer_version(tmp_path):
    path = tmp_path / 'sharing.sqlite3'
    SharingStore(path).close()
    import sqlite3
    with sqlite3.connect(path) as db:
        db.execute('PRAGMA user_version = 99')
    with pytest.raises(StoreError, match='newer version'):
        SharingStore(path)


def test_the_example_npub():
    assert nostr.to_npub(P1).startswith('npub1')


def test_hidden_tags(store):
    held(store, 'example')
    shown = Filters(show_nsfw=True, hidden_tags=('romance',))
    assert [c.entry.title for c in store.cards(CardQuery(filters=shown))] == ['Reika Shichijo']
    assert store.publisher(P1, shown).shown == 1
    assert [r.shown for r in store.publishers(PublisherQuery(filters=shown))] == [1]


def test_tags_are_matched_without_their_dashes(store):
    """'sliceoflife', 'Slice of Life' or 'slice-of-life': one tag, to hide, filter by or search."""
    held(store, 'example')  # (Hana: romance, slice-of-life)
    titles = lambda **q: [c.entry.title for c in store.cards(CardQuery(**q))]
    for hidden in ('sliceoflife', 'Slice of Life', 'SLICE_OF_LIFE'):
        assert titles(filters=Filters(show_nsfw=True, hidden_tags=(hidden,))) == ['Reika Shichijo'], hidden
    assert titles(filters=Filters(show_nsfw=True), tags=('sliceoflife',)) == ['Hana']
    assert titles(filters=Filters(show_nsfw=True), text='sliceoflife') == ['Hana']  # (searched as one word too)
    assert titles(filters=Filters(show_nsfw=True), text='slice') == ['Hana']
    assert [r.publisher for r in store.publishers(PublisherQuery(filters=Filters(show_nsfw=True),
                                                                 tag='SliceOfLife'))] == [P1]
    assert ('slice-of-life', 1) in store.known_tags() and ('anime', 1) in store.known_tags()


def test_words_hidden(store):
    """Cards whose name or description mentions a word hidden, as whole words, whatever the case and accents."""
    held(store, 'example')  # (Reika Shichijo; Hana, NSFW)
    reika = catalog('example').cards[0]
    shown = lambda *words: [c.entry.title for c in store.cards(CardQuery(filters=Filters(show_nsfw=True,
                                                                                         hidden_words=words)))]
    assert shown() == ['Reika Shichijo', 'Hana']
    assert shown('HANA') == ['Reika Shichijo']
    assert shown('reika shichijo') == ['Hana'] and shown('shichi') == ['Reika Shichijo', 'Hana']  # (whole words)
    assert shown('', '  ') == ['Reika Shichijo', 'Hana']
    hidden = Filters(show_nsfw=True, hidden_words=('hana',))
    assert store.publisher(P1, hidden).shown == 1
    assert [r.shown for r in store.publishers(PublisherQuery(filters=hidden))] == [1]
    assert not fits(catalog('example').cards[1], hidden) and fits(reika, hidden)
    assert mentions('Ghost', 'Simon Riley, from Call of Duty: MW2.', ['call of duty'])
    assert not mentions('Ghost', 'A dutiful soldier.', ['duty'])
    assert mentions('Café', '', ['CAFE'])


def test_tags_matched_in_an_earlier_database(tmp_path):
    """A database of the first version: its tags are given their keys as it's opened."""
    import sqlite3

    from rpapp.publishing.store import MIGRATIONS
    made = SharingStore(':memory:')
    held(made, 'example')
    path = tmp_path / 'sharing.sqlite3'
    db = sqlite3.connect(path, isolation_level=None)
    db.executescript(f'BEGIN; {MIGRATIONS[0]}; PRAGMA user_version = 1; COMMIT;')  # (the first version's)
    for table in ('catalogs', 'cards', 'card_tags'):
        columns = ', '.join(r[1] for r in db.execute(f'PRAGMA table_info({table})'))  # (the first version's)
        values = made._db.execute(f'SELECT {columns} FROM {table}').fetchall()
        db.executemany(f'INSERT INTO {table} ({columns}) VALUES ({",".join("?" * len(values[0]))})',
                       [tuple(v) for v in values])
    db.close()
    made.close()

    store = SharingStore(path)
    hidden = Filters(show_nsfw=True, hidden_tags=('sliceoflife',))
    assert [c.entry.title for c in store.cards(CardQuery(filters=hidden))] == ['Reika Shichijo']
    assert store._db.execute('PRAGMA user_version').fetchone()[0] == len(MIGRATIONS)
    store.close()
