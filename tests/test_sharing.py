"""Card sharing by catalogs (rpapp/publishing/sharing.py, store.py, seeder.py): two or three apps on this computer,
their BitTorrent sessions on 127.0.0.1 (each told where the others are: no DHT, no trackers), and a relay of the
tests' own for the notes. And a private DHT, for the pointer."""
import asyncio
import io
import time
import uuid as uuids
from pathlib import Path

import pytest

pytest.importorskip('coincurve', reason='coincurve (sharing cards) is installed for Python 3.13 and earlier')
pytest.importorskip('libtorrent', reason='libtorrent (sharing files) is installed for Python 3.13 and earlier')

from fake_relay import FakeRelay
from PIL import Image

from rpapp.cards import card_data, card_png
from rpapp.characters import new_character
from rpapp.publishing import catalog_format as cf
from rpapp.publishing.seeder import TorrentSession
from rpapp.publishing.sharing import (
    NoCatalogFound,
    PublicationDraft,
    Sharing,
    SharingError,
)
from rpapp.publishing.store import CardQuery, Filters, PublisherQuery

# A private DHT, of sessions on this computer: libtorrent's rules against nodes of one address lifted (all of
# them are 127.0.0.1), its rate limit too (more than 5 requests a second from one address blocks it 5 minutes)
DHT_FREE = {'dht_restrict_routing_ips': False, 'dht_restrict_search_ips': False, 'dht_enforce_node_id': False,
            'dht_prefer_verified_node_ids': False, 'dht_bootstrap_nodes': '', 'dht_block_ratelimit': 10000,
            'dht_block_timeout': 0}


def card(name: str, *, scenario: str = '', color=(200, 80, 60)) -> bytes:
    """A PNG card with a picture of its own (a plain colour, its size enough to show)."""
    character = new_character(name)
    character.scenario = scenario or f'{name} waits.'
    out = io.BytesIO()
    Image.new('RGB', (64, 96), color).save(out, 'PNG')
    return card_png(card_data(character), out.getvalue())


def draft(name: str, **more) -> PublicationDraft:
    return PublicationDraft(**{'publisher_name': 'Marie', 'card_name': name, 'card_tags': ('fantasy',),
                               'language': 'en', **more})


class Importer:
    def __init__(self) -> None:
        self.added: list[tuple[str, bytes]] = []

    def __call__(self, file_name: str, content: bytes, languages=(), replace: str = '') -> tuple[str, str, str]:
        self.added.append((file_name, content))
        return replace or f'char-{len(self.added)}', f'Imported ({len(self.added)})', f'fingerprint-{len(self.added)}'


async def until(condition, seconds: float = 20.0, what='it') -> None:
    """Wait for a condition. `what`: what it is, for the failure (a function: called then, to say how things are)."""
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail(f'{what() if callable(what) else what} didn\'t happen within {seconds} seconds')
        await asyncio.sleep(0.05)


async def ready(got) -> None:
    """A catalog got: its task over, the catalog here."""
    await until(lambda: not got.running, what=lambda: f'getting the catalog ({got})')
    assert got.stage == 'ready', (got.stage, got.note, got.error)


class Apps:
    """Apps on this computer, each knowing where the others' BitTorrent sessions are."""
    def __init__(self, tmp_path: Path, relay: FakeRelay, *, dht: bool = False) -> None:
        self.tmp_path, self.relay, self.dht = tmp_path, relay, dht
        self.all: list[Sharing] = []

    def make(self, name: str, *, key_from: Sharing | None = None) -> Sharing:
        session = TorrentSession(listen='127.0.0.1:0', dht=self.dht, local_discovery=False, port_mapping=False,
                                 trackers=())  # (told where the others are once they all listen: started())
        session.settings.update(enable_outgoing_utp=False, enable_incoming_utp=False)
        if self.dht:
            session.settings.update(DHT_FREE, allow_multiple_connections_per_ip=True)
        session.find_timeout = session.stall_timeout = 10
        folder = self.tmp_path / name
        key_file = folder / 'key.txt'
        if key_from is not None:
            folder.mkdir(parents=True, exist_ok=True)
            key_file.write_bytes(key_from.key_file.read_bytes())
        app = Sharing(folder, key_file=key_file, default_relays=[self.relay.url], session=session)
        app.find_timeout = app.stall_timeout = 4  # (on this computer, peers connect within a second)
        app.look_again = (0.5,)
        app.dht_timeout = 5
        app.importer = Importer()
        session.start()
        self.all.append(app)
        return app

    async def started(self) -> None:
        """Once they all listen: each told where the others are, and started as the app starts it."""
        await until(lambda: all(a.session.port for a in self.all), what='the sessions listening')
        for app in self.all:
            app.session.peers = tuple(('127.0.0.1', o.session.port) for o in self.all if o is not app)
            if self.dht:
                for other in self.all:
                    app.session.add_dht_node(('127.0.0.1', other.session.port))
            await app.resume()

    async def close(self) -> None:
        for app in self.all:
            await app.close()


@pytest.fixture
async def relay():
    async with FakeRelay() as fake:
        yield fake


@pytest.fixture
async def apps(tmp_path, relay):
    made = Apps(tmp_path, relay)
    yield made
    await made.close()


async def publisher_and_follower(apps: Apps) -> tuple[Sharing, Sharing]:
    marie, tom = apps.make('marie'), apps.make('tom')
    await apps.started()
    marie.create_identity()
    return marie, tom


async def published(app: Sharing, name: str, *, uuid: str | None = None, new_catalog: bool = True,
                    color=(200, 80, 60), **more):
    """A card published, and its catalog's note on the relay."""
    made = await app.publish(draft(name, **more), card(name, color=color), card_uuid=uuid or str(uuids.uuid4()),
                             new_catalog=new_catalog)
    await noted(app, made.catalog.seq)
    return made


async def noted(app: Sharing, seq: int) -> None:
    """Wait for the relay to have the app's note for its catalog of that seq."""
    relay = app.store.relays()[0].url

    async def there() -> bool:
        note = app.store.note(app.own_key())
        return note is not None and note.seq >= seq and any(
            d.state == 'accepted' and d.relay_url == relay for d in app.store.deliveries(note.event_id))
    deadline = time.monotonic() + 20
    while not await there():
        assert time.monotonic() < deadline, 'the note didn\'t reach the relay'
        await asyncio.sleep(0.05)


# --- publishing ----------------------------------------------------------------------------------------

async def test_publishing_makes_a_catalog(apps, relay):
    marie, tom = await publisher_and_follower(apps)
    tom.import_identity(marie.identity().nsec())  # (a key brought from elsewhere: its catalog is looked for)
    with pytest.raises(NoCatalogFound):  # (none found: making one would drop cards published elsewhere)
        await tom.publish(draft('Aria'), card('Aria'), card_uuid=str(uuids.uuid4()))
    first = await published(marie, 'Aria', new_catalog=False)  # (a key made here: nothing to look for)
    assert first.action == 'new_card' and [c.title for c in first.catalog.cards] == ['Aria']
    assert first.entry.picture and marie.picture_path(first.entry.picture)  # (the PNG's own, as shown)
    info = await marie.own_catalog()
    assert info.held and info.seq == first.catalog.seq and info.infohash in marie.session.sharing()
    folder = marie.catalogs_folder / info.catalog_key / info.infohash / 'catalog'
    assert sorted(p.name for p in folder.iterdir()) == ['catalog.json', 'catalog.sig', 'pictures']
    assert (marie.files / first.entry.file_name).is_file()  # (and its file shared)
    assert any(marie.session.status(first.entry.infohash) for _ in [0])
    await until(lambda: any(e['kind'] == cf.KIND_NOTE for e in relay.events.values()), what='the note sent')
    note, deliveries = await marie.own_note()
    assert note.seq == first.catalog.seq and note.infohash == info.infohash
    assert [d.state for d in deliveries] == ['accepted']
    link = cf.parse_link(await marie.link())
    assert (link.catalog_key, link.publisher_key, link.infohash) == (info.catalog_key, marie.own_key(), info.infohash)

    again = await marie.publish(draft('Aria'), card('Aria'), card_uuid=first.entry.uuid)
    assert again.action == 'resumed' and again.catalog.seq == first.catalog.seq  # (unchanged: no new version)
    second = await marie.publish(draft('Aria', card_description='Now longer.'), card('Aria'),
                                 card_uuid=first.entry.uuid)
    assert second.action == 'new_version' and second.catalog.seq > first.catalog.seq
    assert second.entry.published_at > first.entry.published_at
    with pytest.raises(cf.Rejected, match='card:too_long:title'):
        await marie.publish(draft('A' * 201), card('Long'), card_uuid=str(uuids.uuid4()))


# --- following ----------------------------------------------------------------------------------------

async def test_following_a_publisher(apps, relay):
    marie, tom = await publisher_and_follower(apps)
    aria = await published(marie, 'Aria')
    hana = await published(marie, 'Hana', content_rating='nsfw', language='fr', color=(20, 160, 90))
    await tom.refresh_notes()
    listed = await tom.call(tom.store.publishers, PublisherQuery())
    assert [(p.name, p.shown) for p in listed] == [('Marie', 1)]  # (from the note: NSFW hidden)
    got = await tom.get_catalog(marie.own_key())
    await ready(got)
    cards = await tom.call(tom.store.cards, CardQuery(filters=tom.filters))
    assert [c.entry.title for c in cards] == ['Aria']
    await until(lambda: tom.picture_path(aria.entry.picture), what='Aria\'s picture')
    hana_picture = hana.entry.picture
    await asyncio.sleep(0.5)
    assert tom.picture_path(hana_picture) is None  # (an NSFW card's picture isn't downloaded while hidden)
    info = await tom.call(tom.store.catalog, marie.own_key())
    files = tom.catalogs_folder / info.catalog_key / info.infohash / 'catalog' / 'pictures'
    assert not (files / f'{hana_picture}.webp').exists()

    await tom.set_filters(Filters(show_nsfw=True))
    await until(lambda: tom.picture_path(hana_picture), what='Hana\'s picture, once NSFW cards are shown')
    shown = await tom.call(tom.store.publisher, marie.own_key(), Filters(show_nsfw=True, languages=('fr',)))
    assert shown.shown == 1  # (Hana: Aria is in English)


async def test_reload_while_looking_looks_again(apps, relay, monkeypatch):
    """Reload while the relays are being asked already: another look once it's over, for the notes sent since
    (the one running may have asked before them). Asked twice meanwhile: one more look, not two."""
    marie, tom = await publisher_and_follower(apps)
    gate = asyncio.Event()
    real = tom._notes_from

    async def slow(url, **kwargs):  # (the first look: it asked before Marie published, and takes its time)
        answer = await real(url, **kwargs)
        await gate.wait()
        return answer
    monkeypatch.setattr(tom, '_notes_from', slow)
    running = tom.refresh_notes()
    await until(lambda: tom.notes_answered, what='the relay answering the first look')
    await published(marie, 'Aria')  # (meanwhile)
    assert tom.refresh_notes(again=True) is running and tom.refresh_notes(again=True) is running  # (Reload, twice)
    gate.set()
    await running
    await until(lambda: tom._notes_task is not running, what='the look asked again')
    second = tom._notes_task
    await second
    listed = await tom.call(tom.store.publishers, PublisherQuery())
    assert [p.name for p in listed] == ['Marie']
    await asyncio.sleep(0.2)
    assert not tom.notes_running and tom._notes_task is second  # (once)


async def test_updates_withdrawals_and_downloads(apps, relay):
    marie, tom = await publisher_and_follower(apps)
    aria = await published(marie, 'Aria')
    mira = await published(marie, 'Mira')
    await tom.refresh_notes()
    await ready(await tom.follow(marie.own_key()))
    fetch = tom.download(marie.own_key(), aria.entry.uuid)
    await until(lambda: not fetch.running, what=lambda: f'the download ({fetch})')
    assert fetch.stage == 'done' and fetch.character_id == 'char-1', fetch.error
    assert tom.importer.added[0][0] == aria.entry.file_name
    downloads = await tom.call(tom.store.downloads, publisher=marie.own_key(), uuid=aria.entry.uuid)
    assert [d.sha256 for d in downloads] == [aria.entry.sha256]
    await until(lambda: tom.session.status(aria.entry.infohash) is not None, what='the download shared in turn')

    newer = await marie.publish(draft('Aria', card_description='A new chapter.'), card('Aria', scenario='Aria sings.'),
                                card_uuid=aria.entry.uuid)
    await noted(marie, newer.catalog.seq)
    withdrawn = await marie.withdraw([mira.entry.uuid])
    await noted(marie, withdrawn.seq)
    assert (marie.files / mira.entry.file_name).exists() is False  # (no longer shared, nor kept)

    await tom.maintain(now=time.time() + 5 * 3600)  # (4 hours later: followed catalogs looked at again)
    got = tom.catalog_state(marie.own_key())
    await ready(got)
    assert got.updated
    cards = {c.entry.uuid: c for c in await tom.call(tom.store.cards, CardQuery(followed_only=True))}
    assert list(cards) == [aria.entry.uuid]  # (Mira withdrawn: gone from the listings)
    assert cards[aria.entry.uuid].entry.sha256 == newer.entry.sha256 != aria.entry.sha256  # (a new version)
    await until(lambda: tom.session.status(aria.entry.infohash) is None,
                what='the old version\'s file no longer shared (no catalog lists it)')
    assert not (tom.files / aria.entry.file_name).exists()
    row = await tom.call(tom.store.publisher, marie.own_key(), tom.filters)
    assert row.followed and row.name == 'Marie'


async def test_publishing_from_a_restored_computer_keeps_the_cards(apps, relay):
    marie, tom = await publisher_and_follower(apps)
    aria = await published(marie, 'Aria')
    await tom.refresh_notes()
    await ready(await tom.follow(marie.own_key()))
    await until(lambda: tom.picture_path(aria.entry.picture), what='the follower\'s picture')
    await marie.close()  # (her computer gone: her key restored from its backup on another one)
    apps.all.remove(marie)
    again = apps.make('marie-again', key_from=marie)
    await apps.started()
    hana = await again.publish(draft('Hana'), card('Hana', color=(10, 10, 200)), card_uuid=str(uuids.uuid4()))
    assert [c.title for c in hana.catalog.cards] == ['Hana', 'Aria']  # (Aria kept: found where her catalog is)
    assert hana.catalog.card(aria.entry.uuid).picture == aria.entry.picture  # (its picture too, from the follower)
    assert hana.catalog.seq > aria.catalog.seq
    assert not (again.files / aria.entry.file_name).exists()  # (published from another computer: not here)


async def test_unfollowing_blocking_and_expiry(apps, relay):
    marie, tom = await publisher_and_follower(apps)
    aria = await published(marie, 'Aria')
    await tom.refresh_notes()
    await ready(await tom.follow(marie.own_key()))
    info = await tom.call(tom.store.catalog, marie.own_key())
    await until(lambda: tom.picture_path(aria.entry.picture), what='the picture')
    await tom.unfollow(marie.own_key())
    assert await tom.call(tom.store.catalog, marie.own_key()) is None
    assert not (tom.catalogs_folder / info.catalog_key).exists() and tom.picture_path(aria.entry.picture) is None
    assert info.infohash not in tom.session.sharing()

    await ready(await tom.get_catalog(marie.own_key()))  # (opened, not followed: kept 7 days)
    await tom.maintain(now=time.time() + 6 * 24 * 3600)
    assert await tom.call(tom.store.catalog, marie.own_key()) is not None
    await tom.maintain(now=time.time() + 8 * 24 * 3600)
    assert await tom.call(tom.store.catalog, marie.own_key()) is None

    await tom.block(marie.own_key())
    assert await tom.call(tom.store.publishers) == []
    with pytest.raises(SharingError, match='blocked'):
        await tom.get_catalog(marie.own_key())
    await tom.refresh_notes()
    assert await tom.call(tom.store.note, marie.own_key()) is None  # (refused from then on)
    await tom.unblock(marie.own_key())
    await until(lambda: tom.store.note(marie.own_key()) is not None, what='the note got again')


async def test_following_by_link(apps, relay):
    marie, tom = await publisher_and_follower(apps)
    aria = await published(marie, 'Aria')
    link = await marie.link()
    relay.forget(kind=cf.KIND_NOTE)  # (no note anywhere: the link's infohash leads to it)
    got = await tom.follow_link(link)
    await ready(got)
    info = await tom.call(tom.store.catalog, marie.own_key())
    assert info.followed and info.link_name == 'Marie' and info.held
    assert [c.entry.title for c in await tom.call(tom.store.cards, CardQuery())] == ['Aria']
    with pytest.raises(cf.Rejected, match='not_a_link'):
        await tom.follow_link('https://example.invalid')
    # (a link without the publisher's key: the catalog says whose it is)
    sam = apps.make('sam')
    await apps.started()
    bare = cf.CatalogLink(info.catalog_key, None, info.infohash).text()
    got = await sam.follow_link(bare)
    await ready(got)
    assert got.publisher == marie.own_key()
    assert (await sam.call(sam.store.catalog, marie.own_key())).followed
    assert aria.entry.uuid in {c.entry.uuid for c in await sam.call(sam.store.cards, CardQuery())}


async def test_followers_keep_notes_on_the_relays(apps, relay):
    marie, tom = await publisher_and_follower(apps)
    await published(marie, 'Aria')
    await tom.refresh_notes()
    await ready(await tom.follow(marie.own_key()))
    note = await tom.call(tom.store.note, marie.own_key())
    assert relay.forget(id=note.event_id) == 1  # (the relay lost it)
    assert await tom.keep_notes_alive() == 1
    assert note.event_id in relay.events  # (sent again by the follower: still the publisher's, signed by them)
    assert await tom.keep_notes_alive() == 0  # (there: nothing to send)


async def test_a_catalog_nobody_shares(apps, relay):
    marie, tom = await publisher_and_follower(apps)
    await published(marie, 'Aria')
    await tom.refresh_notes()
    await marie.close()  # (the publisher away, and nobody else has it)
    apps.all.remove(marie)
    tom.look_again = (60,)
    got = await tom.get_catalog(marie.own_key())
    await until(lambda: got.stage == 'unavailable', what=lambda: f'nobody found ({got})')
    assert got.running and 'keeps trying' in got.note
    assert not list((tom.catalogs_folder).rglob('catalog.json'))  # (nothing kept of what didn't come)


async def test_a_newer_catalog_not_found_yet(apps, relay):
    """A newer version out, that nobody is found sharing: the one held stays, and the newer one is looked for again
    (not given up on, as if the one held were the latest)."""
    marie, tom = await publisher_and_follower(apps)
    first = await published(marie, 'Aria')
    await tom.refresh_notes()
    await ready(await tom.get_catalog(marie.own_key()))
    newer = await published(marie, 'Bram', new_catalog=False)
    newer_infohash = marie.store.catalog(marie.own_key()).infohash

    real, missed = tom._try_catalog, []

    async def not_found_once(got, infohash, seq, where):
        if not missed:
            missed.append(infohash)
            return 'not_found'
        return await real(got, infohash, seq, where)
    tom._try_catalog = not_found_once
    tom.look_again = (1,)
    got = await tom.get_catalog(marie.own_key())
    await until(lambda: got.stage == 'unavailable' or missed and not got.running, what=lambda: f'a miss ({got})')
    assert got.running and 'keeps trying' in got.note  # (the newer one looked for again)
    assert tom.store.catalog(marie.own_key()).seq == first.catalog.seq  # (the one held, meanwhile)
    await ready(got)
    assert got.updated and missed == [newer_infohash]
    assert tom.store.catalog(marie.own_key()).seq == newer.catalog.seq


async def test_a_catalog_refused(apps, relay, tmp_path):
    marie, tom = await publisher_and_follower(apps)
    await published(marie, 'Aria')
    await tom.refresh_notes()
    sam = apps.make('sam')  # (a publisher claiming to be Marie: their catalog key, but not hers)
    await apps.started()
    sam.create_identity()
    fake = await published(sam, 'Fake')
    note = await tom.call(tom.store.note, marie.own_key())
    info = await sam.own_catalog()
    await tom.call(tom.store.open_catalog, marie.own_key(), note.catalog_key, link_infohash=info.infohash)
    relay.forget(kind=cf.KIND_NOTE)
    await tom.call(lambda: tom.store._db.execute('DELETE FROM notes'))
    got = await tom.get_catalog(marie.own_key())
    await until(lambda: got.stage == 'unavailable', what=lambda: f'refused ({got})')
    assert await tom.call(tom.store.cards) == [] and fake.entry.title == 'Fake'


async def pointed(app: Sharing, reader: Sharing, seq: int) -> None:
    """The app's pointer put (again, until the DHT's nodes have met), until the reader finds that seq there."""
    me = app.identity()
    info = await app.own_catalog()
    for _ in range(30):
        await app._put_pointer(me, seq, info.infohash)
        item = await reader.session.get_item(bytes.fromhex(info.catalog_key), cf.SALT.encode(), timeout=3)
        if item is not None and cf.read_pointer(item.value).seq == seq:
            return
        await asyncio.sleep(0.2)
    pytest.fail('the pointer never reached the other session')


async def test_the_dht_pointer_leads_to_the_latest_catalog(tmp_path, relay):
    apps = Apps(tmp_path, relay, dht=True)
    try:
        marie, tom = await publisher_and_follower(apps)
        apps.make('node')  # (a third DHT node: two alone don't make a DHT)
        await apps.started()
        aria = await published(marie, 'Aria')
        await tom.refresh_notes()
        relay.forget(kind=cf.KIND_NOTE)  # (no note: the pointer alone says where it is)
        await pointed(marie, tom, aria.catalog.seq)
        got = await tom.follow(marie.own_key())
        await ready(got)
        assert (await tom.call(tom.store.catalog, marie.own_key())).seq == aria.catalog.seq
        pointer = await marie.call(marie.store.get, 'pointer')
        assert pointer['seq'] == aria.catalog.seq

        newer = await marie.publish(draft('Aria', card_description='Again.'), card('Aria', scenario='New.'),
                                    card_uuid=aria.entry.uuid)
        relay.forget(kind=cf.KIND_NOTE)
        await pointed(marie, tom, newer.catalog.seq)
        await tom.maintain(now=time.time() + 5 * 3600)
        got = tom.catalog_state(marie.own_key())
        await ready(got)
        assert got.updated and (await tom.call(tom.store.catalog, marie.own_key())).seq == newer.catalog.seq
    finally:
        await apps.close()


async def test_after_a_restart_everything_is_shared_again(apps, relay):
    marie, tom = await publisher_and_follower(apps)
    aria = await published(marie, 'Aria')
    await tom.refresh_notes()
    await ready(await tom.follow(marie.own_key()))
    fetch = tom.download(marie.own_key(), aria.entry.uuid)
    await until(lambda: not fetch.running, what='the download')
    await until(lambda: tom.picture_path(aria.entry.picture), what='the picture')
    mine = await marie.own_catalog()
    theirs = await tom.call(tom.store.catalog, marie.own_key())
    for app in (marie, tom):
        await app.close()
        apps.all.remove(app)
    marie2, tom2 = apps.make('marie'), apps.make('tom')  # (the same folders, and keys)
    await apps.started()
    assert mine.infohash in marie2.session.sharing() and aria.entry.infohash in marie2.session.sharing()
    assert marie2.session.status(mine.infohash).state == 'seeding'  # (its .torrent made again, the same)
    assert theirs.infohash in tom2.session.sharing() and aria.entry.infohash in tom2.session.sharing()
    await until(lambda: tom2.session.status(theirs.infohash).progress > 0, what='the catalog checked')
    assert tom2.picture_path(aria.entry.picture)
    sam = apps.make('sam')  # (someone new gets it from the follower alone: the publisher gone)
    await apps.started()
    await marie2.close()
    apps.all.remove(marie2)
    await sam.refresh_notes()
    await ready(await sam.get_catalog(marie.own_key()))
    assert [c.entry.title for c in await sam.call(sam.store.cards, CardQuery())] == ['Aria']


async def test_not_sharing_in_turn(apps, relay):
    marie, tom = await publisher_and_follower(apps)
    aria = await published(marie, 'Aria')
    await tom.set_share_downloads(False)
    await tom.refresh_notes()
    await ready(await tom.follow(marie.own_key()))
    info = await tom.call(tom.store.catalog, marie.own_key())
    await until(lambda: tom.picture_path(aria.entry.picture), what='the picture')
    await until(lambda: info.infohash not in tom.session.sharing(), what='the catalog no longer shared')
    fetch = tom.download(marie.own_key(), aria.entry.uuid)
    await until(lambda: not fetch.running, what='the download')
    assert fetch.stage == 'done' and not (tom.files / aria.entry.file_name).exists()
    assert aria.entry.infohash not in tom.session.sharing()
    await tom.set_share_downloads(True)  # (on again: the catalog shared; the card isn't here to share)
    assert info.infohash in tom.session.sharing()
