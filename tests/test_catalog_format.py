"""Publishers' catalogs, without the app: the format (docs/card-catalogs.md) against its test vectors
(tests/card_catalogs.json), the catalog key, the hybrid torrent (and libtorrent making the same), the DHT
pointer (in a private DHT of libtorrent sessions), the Nostr note, the link, and the pictures."""
import base64
import hashlib
import io
import json
import time
from pathlib import Path

import pytest

pytest.importorskip('coincurve', reason='coincurve (sharing cards) is installed for Python 3.13 and earlier')

from PIL import Image

from rpapp.publishing import catalog_format as cf
from rpapp.publishing import nostr, torrents
from rpapp.publishing.catalog_format import CardEntry, Rejected

VECTORS = json.loads((Path(__file__).parent / 'card_catalogs.json').read_text(encoding='utf-8'))
NOW = VECTORS['now']
KEYS = VECTORS['keys']
K1 = bytes.fromhex(KEYS['publisher_1']['nostr_secret'])
K2 = bytes.fromhex(KEYS['publisher_2']['nostr_secret'])
ZERO = bytes(32)
PICTURES = {name: base64.b64decode(data) for name, data in VECTORS['pictures'].items()}


def vector(name: str) -> dict:
    return next(v for v in VECTORS['valid'] if v['name'] == name)


def files_of(item: dict) -> tuple[bytes, bytes]:
    data = item['catalog_json'].encode('utf-8') if item.get('catalog_json') is not None \
        else base64.b64decode(item['catalog_json_base64'])
    return data, item['catalog_sig'].encode('utf-8')


def as_expected(c: cf.Catalog) -> dict:
    """A catalog, in the vectors' words."""
    return {'publisher_key': c.publisher_key, 'publisher_name': c.publisher_name, 'about': c.about,
            'catalog_key': c.catalog_key, 'seq': c.seq, 'cards': [entry_expected(e) for e in c.cards]}


def entry_expected(e: CardEntry) -> dict:
    return {'uuid': e.uuid, 'title': e.title, 'published_name': e.published_name, 'published_at': e.published_at,
            'rating': e.rating, 'spec': e.spec, 'sha256': e.sha256, 'size': e.size, 'extension': e.extension,
            'infohash': e.infohash, 'description': e.description, 'tags': list(e.tags), 'language': e.language,
            'trackers': list(e.trackers), 'picture': e.picture}


def entry_from(expected: dict) -> CardEntry:
    return CardEntry(**{**expected, 'tags': tuple(expected['tags']), 'trackers': tuple(expected['trackers'])})


def note_expected(n: cf.CatalogNote) -> dict:
    return {'publisher_key': n.publisher_key, 'created_at': n.created_at, 'publisher_name': n.publisher_name,
            'about': n.about, 'catalog_key': n.catalog_key, 'infohash': n.infohash, 'seq': n.seq, 'sfw': n.sfw,
            'nsfw': n.nsfw, 'published': [n.published_sfw, n.published_nsfw],
            'languages': [list(x) for x in n.languages], 'tags': list(n.tags)}


def picture_files(item: dict) -> dict[str, bytes]:
    by_sha = {hashlib.sha256(data).hexdigest(): data for data in PICTURES.values()}
    return {path: by_sha[path.removeprefix('pictures/').removesuffix('.webp')]
            for path, _ in item['torrent']['files'] if path.startswith('pictures/')}


# --- the vectors ------------------------------------------------------------------------------------

@pytest.mark.parametrize('item', VECTORS['valid'], ids=lambda v: v['name'])
def test_valid_catalogs(item):
    data, sig = files_of(item)
    catalog = cf.check_catalog(data, sig, now=NOW, **item['check'])
    assert as_expected(catalog) == item['expected']
    assert catalog.json == data and catalog.signatures_file() == sig  # (kept as received: what's signed)


@pytest.mark.parametrize('item', VECTORS['invalid'], ids=lambda v: v['name'])
def test_invalid_catalogs(item):
    data, sig = files_of(item)
    with pytest.raises(Rejected) as rejected:
        cf.check_catalog(data, sig, now=NOW, **item['check'])
    assert rejected.value.code == item['error']


def test_the_keys():
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    for k in KEYS.values():
        secret = bytes.fromhex(k['nostr_secret'])
        key = cf.catalog_key(secret)
        assert key.seed.hex() == k['catalog_seed'] and key.hex == k['catalog_public']
        assert key.seed == HKDF(hashes.SHA256(), 32, None, cf.KEY_INFO).derive(secret)  # (RFC 5869, another's)
        assert key.libtorrent_secret().hex() == k['libtorrent_secret']
        assert cf.link_message(key.public_key).hex() == k['link_message']
        assert cf.sign_link(secret, key.public_key, aux=ZERO).hex() == k['link_signature']
        assert nostr.public_key(secret) == k['nostr_public']
        assert 'seed' not in repr(key) and k['catalog_seed'] not in repr(key)
    assert cf.catalog_key(K1) == cf.catalog_key(K1)  # (always the same)


def test_building_makes_the_vectors_again():
    for name, secret in (('example', K1), ('new_version', K1), ('other_publisher', K2), ('empty', K2)):
        item = vector(name)
        expected = item['expected']
        catalog = cf.build_catalog(secret, name=expected['publisher_name'], about=expected['about'],
                                   seq=expected['seq'], cards=[entry_from(e) for e in expected['cards']], aux=ZERO)
        assert catalog.json == item['catalog_json'].encode('utf-8'), name
        assert catalog.signatures_file() == item['catalog_sig'].encode('utf-8'), name


def test_the_link_signature_is_random():
    expected = vector('example')['expected']
    a, b = (cf.build_catalog(K1, name='Marie', seq=expected['seq'], cards=[]) for _ in range(2))
    assert a.json == b.json and a.signature == b.signature  # (Ed25519: one signature)
    assert a.link != b.link  # (BIP-340, with random extra bytes: two valid ones)
    for c in (a, b):
        cf.check_catalog(c.json, c.signatures_file(), now=NOW)


@pytest.mark.parametrize('name', ['example', 'new_version', 'other_publisher', 'empty'])
def test_the_torrent(name):
    item = vector(name)
    data, sig = files_of(item)
    catalog = cf.check_catalog(data, sig, now=NOW)
    files = cf.catalog_files(catalog, {hashlib.sha256(p).hexdigest(): p for p in PICTURES.values()})
    assert [[p, len(c)] for p, c in sorted(files.items())] == item['torrent']['files']
    torrent = cf.catalog_torrent(files)
    assert torrent.info.hex() == item['torrent']['info_hex']
    assert (torrent.infohash, torrent.infohash_v2) == (item['torrent']['infohash'], item['torrent']['infohash_v2'])
    assert {r.hex(): v.hex() for r, v in torrent.piece_layers.items()} == item['torrent']['piece_layers']
    assert torrent.metainfo() == torrents.bencode({'info': cf.bdecode(torrent.info),
                                                   'piece layers': torrent.piece_layers})
    cf.check_torrent_files('catalog', item['torrent']['files'])
    cf.check_contents(catalog, files)


def test_libtorrent_makes_the_same_torrents(tmp_path):
    lt = pytest.importorskip('libtorrent', reason='libtorrent (sharing files) is installed for Python 3.13 and earlier')
    item = vector('new_version')
    data, sig = files_of(item)
    samples = [{'catalog.json': data, 'catalog.sig': sig, **picture_files(item)},
               # (and sizes around a block: one byte, a block, a block and a byte, several)
               {'catalog.json': b'{' * (torrents.BLOCK * 3 + 1), 'catalog.sig': b's',
                'pictures/' + 'a' * 64 + '.webp': b'p' * torrents.BLOCK,
                'pictures/' + 'b' * 64 + '.webp': b'q' * (torrents.BLOCK + 1),
                'pictures/' + 'c' * 64 + '.webp': b'r' * (torrents.BLOCK * 6 - 1)}]
    for n, files in enumerate(samples):
        folder = tmp_path / str(n)
        for path, content in files.items():
            (folder / 'catalog' / path).parent.mkdir(parents=True, exist_ok=True)
            (folder / 'catalog' / path).write_bytes(content)
        made = lt.create_torrent([lt.create_file_entry(f'catalog/{p}', len(c)) for p, c in files.items()],
                                 torrents.BLOCK)
        lt.set_piece_hashes(made, str(folder))
        generated = made.generate()
        ours = cf.catalog_torrent(files)
        assert ours.info == lt.bencode(generated[b'info'])
        assert ours.piece_layers == dict(generated.get(b'piece layers', {}))
        info = lt.torrent_info(ours.metainfo())  # (libtorrent reads ours, v1 and v2)
        assert str(info.info_hashes().v1) == ours.infohash and str(info.info_hashes().v2) == ours.infohash_v2


@pytest.mark.parametrize('item', VECTORS['invalid_torrents'], ids=lambda v: v['name'])
def test_invalid_torrents(item):
    with pytest.raises(Rejected) as rejected:
        cf.check_torrent_files(item['torrent_name'], item['files'])
    assert rejected.value.code == item['error']


def test_too_many_pictures_and_a_missing_one():
    files = [['catalog.json', 100], ['catalog.sig', 100]]
    cf.check_torrent_files('catalog', files + [[f'pictures/{i:064x}.webp', 1000] for i in range(cf.MAX_CARDS)])
    with pytest.raises(Rejected, match='too_many_pictures'):
        cf.check_torrent_files('catalog', files + [[f'pictures/{i:064x}.webp', 1000] for i in range(cf.MAX_CARDS + 1)])
    item = VECTORS['missing_picture']
    data, sig = files_of(vector('example'))
    with pytest.raises(Rejected) as rejected:
        cf.check_contents(cf.check_catalog(data, sig, now=NOW), item['paths'])
    assert rejected.value.code == item['error']


@pytest.mark.parametrize('name', ['example', 'new_version', 'other_publisher', 'empty'])
def test_the_pointer(name):
    item = vector(name)
    pointer = item['pointer']
    value = cf.pointer_value(item['torrent']['infohash'], item['expected']['seq'])
    assert value.hex() == pointer['value_hex'] and cf.stored_value(value).hex() == pointer['stored_hex']
    assert cf.read_pointer(value) == cf.Pointer(item['torrent']['infohash'], item['expected']['seq'])
    assert cf.read_pointer(cf.bdecode(value)) == cf.read_pointer(value)  # (as BEP 46 would have it: a dictionary)
    signed = cf.bep44_signed(value, pointer['bep44_seq'])
    assert signed.hex() == pointer['signed_hex']
    key = cf.catalog_key(K1 if item['expected']['publisher_key'] == KEYS['publisher_1']['nostr_public'] else K2)
    assert key.sign(signed).hex() == pointer['signature']  # (Ed25519: always the same signature)
    assert cf.ed25519_valid(key.public_key, bytes.fromhex(pointer['signature']), signed)


@pytest.mark.parametrize('item', VECTORS['invalid_pointers'], ids=lambda v: v['name'])
def test_invalid_pointers(item):
    with pytest.raises(Rejected) as rejected:
        cf.read_pointer(bytes.fromhex(item['value_hex']))
    assert rejected.value.code == item['error']


@pytest.mark.parametrize('name', ['example', 'new_version', 'other_publisher', 'empty'])
def test_the_notes(name):
    item = vector(name)
    note = cf.check_note(item['note']['event'], now=NOW)
    assert note_expected(note) == item['note']['expected']
    data, sig = files_of(item)
    catalog = cf.check_catalog(data, sig, now=NOW)
    made = cf.build_note(K1 if catalog.publisher_key == KEYS['publisher_1']['nostr_public'] else K2, catalog,
                         item['torrent']['infohash'], created_at=item['note']['event']['created_at'], aux=ZERO)
    assert made.event.to_dict() == item['note']['event']
    warned = ('content-warning', 'nsfw') in made.event.tags
    assert warned == (catalog.counts[1] > 0 and catalog.counts[0] == 0)


@pytest.mark.parametrize('item', VECTORS['invalid_notes'], ids=lambda v: v['name'])
def test_invalid_notes(item):
    with pytest.raises(Rejected) as rejected:
        cf.check_note(item['event'], now=NOW)
    assert rejected.value.code == item['error']


def test_what_reading_a_note_tolerates():
    event = vector('example')['note']['event']
    tags = [t for t in event['tags'] if t[0] != 't' or t[1] == cf.FORMAT] + [
        ['language', 'EN', '3'], ['language', 'de', 'many'], ['language', 'it'], ['language', 'es', '2'],
        ['language', 'es', '5'], ['t', 'Slice of Life'], ['t', '#Anime'], ['t', 'anime'], ['client', 'another app']]
    note = cf.check_note(nostr.sign(K1, kind=cf.KIND_NOTE, tags=tags, content=event['content'],
                                    created_at=event['created_at'], aux=ZERO), now=NOW)
    assert dict(note.languages) == {'en': 1, 'fr': 1, 'es': 2}  # (the first of each, valid ones only)
    assert note.languages[0] == ('es', 2)  # (the most first)
    assert note.tags == ('slice-of-life', 'anime')
    with pytest.raises(Rejected, match='blocked'):
        cf.check_note(event, now=NOW, blocked={event['pubkey']})


def test_a_note_lists_80_tags_and_40_languages_at_most():
    cards = [CardEntry(uuid=f'00000000-0000-4000-8000-{i:012x}', title=f'Card {i}', published_name='Marie',
                       published_at=1000 + i, rating='sfw', spec='chara_card_v2', sha256=f'{i:064x}', size=10,
                       extension='json', infohash=f'{i:040x}', tags=(f'tag{i}', 'common'),
                       language=f'{chr(97 + i // 26)}{chr(97 + i % 26)}') for i in range(100)]
    catalog = cf.build_catalog(K1, name='Marie', seq=5000, cards=cards)
    note = cf.build_note(K1, catalog, '0' * 40, created_at=5000)
    assert len(note.tags) == cf.MAX_NOTE_CARD_TAGS and note.tags[0] == 'common'  # (the most used first)
    assert len(note.languages) == cf.MAX_NOTE_LANGUAGES
    assert note.event.size() < cf.MAX_NOTE_BYTES and len(note.event.tags) <= cf.MAX_NOTE_TAGS


@pytest.mark.parametrize('item', VECTORS['links'], ids=lambda v: v['name'])
def test_links(item):
    link = cf.parse_link(item['link'])
    assert {'catalog_key': link.catalog_key, 'publisher_key': link.publisher_key, 'infohash': link.infohash,
            'name': link.name} == item['expected']
    assert cf.parse_link(link.text()) == link  # (written again, read the same)


def test_the_example_link():
    item = vector('example')
    link = cf.CatalogLink(item['expected']['catalog_key'], item['expected']['publisher_key'],
                          item['torrent']['infohash'], item['expected']['publisher_name'])
    assert link.text() == item['link']
    assert cf.parse_link(f'  {item["link"]}\n') == link


@pytest.mark.parametrize('item', VECTORS['invalid_links'], ids=lambda v: v['name'])
def test_invalid_links(item):
    with pytest.raises(Rejected) as rejected:
        cf.parse_link(item['link'])
    assert rejected.value.code == item['error']


# --- pictures ---------------------------------------------------------------------------------------

@pytest.mark.parametrize('name', sorted(PICTURES))
def test_valid_pictures(name):
    data = PICTURES[name]
    saved = cf.check_picture(data, hashlib.sha256(data).hexdigest())
    with Image.open(io.BytesIO(saved)) as image:
        assert image.format == 'WEBP' and max(image.size) <= cf.MAX_PICTURE_SIDE


@pytest.mark.parametrize('item', VECTORS['invalid_pictures'], ids=lambda v: v['name'])
def test_invalid_pictures(item):
    data = base64.b64decode(item['base64']) + bytes(item['zeros'])
    with pytest.raises(Rejected) as rejected:
        cf.check_picture(data, item['sha256'])
    assert rejected.value.code == item['error']


def picture(size, *, mode='RGB', exif: bytes | None = None, fmt='PNG', noise=False) -> bytes:
    image = Image.effect_noise(size, 80).convert(mode) if noise else Image.new(mode, size, 'teal')
    out = io.BytesIO()
    image.save(out, fmt, **({'exif': exif} if exif else {}))
    return out.getvalue()


def test_making_a_picture():
    big = cf.make_picture(picture((2000, 1000), noise=True))  # (noise compresses badly: it has to shrink)
    with Image.open(io.BytesIO(big)) as image:
        assert image.format == 'WEBP' and image.size[0] == image.size[1] <= cf.MAX_PICTURE_SIDE  # (square)
    assert len(big) <= cf.MAX_PICTURE_BYTES
    cf.check_picture(big, hashlib.sha256(big).hexdigest())
    small = cf.make_picture(picture((40, 30), mode='P'))
    with Image.open(io.BytesIO(small)) as image:
        assert image.size == (30, 30)  # (its middle square, never enlarged)
    out = io.BytesIO()
    tall = Image.new('RGB', (300, 900), 'red')
    tall.paste(Image.new('RGB', (300, 300), 'blue'), (0, 300))  # (its middle third)
    tall.save(out, 'PNG')
    with Image.open(io.BytesIO(cf.make_picture(out.getvalue()))) as image:
        assert image.size == (300, 300) and image.convert('RGB').getpixel((5, 5))[2] > 200  # (the middle: blue)
    with pytest.raises(ValueError, match='isn\'t a picture'):
        cf.make_picture(b'not a picture')


def test_checking_a_picture_drops_its_metadata():
    exif = Image.Exif()
    exif[0x010F] = 'A camera maker'  # (Make)
    data = picture((64, 64), fmt='WEBP', exif=exif.tobytes())
    with Image.open(io.BytesIO(data)) as image:
        assert image.info.get('exif')
    saved = cf.check_picture(data, hashlib.sha256(data).hexdigest())
    with Image.open(io.BytesIO(saved)) as image:
        assert not image.info.get('exif') and image.format == 'WEBP'


# --- limits and the rest ----------------------------------------------------------------------------

def card(i: int, **more) -> CardEntry:
    return CardEntry(**{'uuid': f'00000000-0000-4000-8000-{i:012x}', 'title': f'Card {i}', 'published_name': 'Marie',
                        'published_at': 1000, 'rating': 'sfw', 'spec': 'chara_card_v2', 'sha256': f'{i:064x}',
                        'size': 10, 'extension': 'json', 'infohash': f'{i:040x}', **more})


def test_500_cards_at_most():
    catalog = cf.build_catalog(K1, name='Marie', seq=2000, cards=[card(i) for i in range(cf.MAX_CARDS)])
    assert len(catalog.cards) == cf.MAX_CARDS
    with pytest.raises(Rejected, match='too_many_cards'):
        cf.build_catalog(K1, name='Marie', seq=2000, cards=[card(i) for i in range(cf.MAX_CARDS + 1)])


def test_catalog_json_of_8_mib_at_most():
    long = 'é' * (cf.MAX_DESCRIPTION_BYTES // 2)  # (32 KiB each: 300 of them, more than 8 MiB)
    with pytest.raises(Rejected, match='too_large'):
        cf.build_catalog(K1, name='Marie', seq=2000, cards=[card(i, description=long) for i in range(300)])
    with pytest.raises(Rejected, match='too_large'):
        cf.check_catalog(b'{}', b'x' * (cf.MAX_SIGNATURES_BYTES + 1))


@pytest.mark.parametrize('typed, tag', [
    ('Call_of_Duty!', 'call-of-duty'), ('call of duty', 'call-of-duty'), ('CallOfDuty', 'callofduty'),
    ('#Slice of Life', 'slice-of-life'), ("Director's Cut", 'directors-cut'), ('Director\u2019s Cut', 'directors-cut'),
    ('--Sci--Fi--', 'sci-fi'), ('Fallout 4', 'fallout-4'), ('1920s', '1920s'), ('r&d', 'r-d'),
    ('Cafe\u0301', 'café'), ('ゲーム', 'ゲーム'), ('हिंदी कहानी', 'हिंदी-कहानी'), ('Ünïcode', 'ünïcode'),
    ('#', ''), ('  ', ''), ('!?', '')])
def test_a_tag_written_one_way(typed, tag):
    assert cf.normalize_tag(typed) == tag
    assert cf.tag_key(typed) == tag.replace('-', '')


def test_tags_the_same_but_for_their_dashes_are_one():
    assert cf.tag_key('call-of-duty') == cf.tag_key('callofduty') == cf.tag_key('Call of Duty') == 'callofduty'
    assert cf.normalize_tags(['call-of-duty', 'Call Of Duty', 'callofduty', 'anime', 'x' * 33, '!!']) == \
        ('call-of-duty', 'anime')
    assert cf.normalize_tags(['AI Roleplay Card Catalog', 'airoleplaycardcatalog', 'ok']) == ('ok',)  # (the marker)


def test_what_building_tidies():
    entry = card(1, title='  Café\r\n', published_name=' Mariée ', description='One.\r\nTwo.\rThree.  ',
                 tags=('Slice of Life', '#Anime', 'anime', cf.FORMAT), language='fr-CA',
                 trackers=('ftp://nope', 'udp://a.example:80/announce', 'udp://a.example:80/announce'))
    built = cf.build_catalog(K1, name='  Marie\u0301 ', about=' About\r\n', seq=2000, cards=[entry]).cards[0]
    assert (built.title, built.published_name, built.description) == ('Café', 'Mariée', 'One.\nTwo.\nThree.')
    assert built.tags == ('slice-of-life', 'anime') and built.language == 'fr'
    assert built.trackers == ('udp://a.example:80/announce',)
    catalog = cf.build_catalog(K1, name='  Marie\u0301 ', about=' About\r\n', seq=2000, cards=[entry])
    assert catalog.publisher_name == 'Marié' and catalog.about == 'About'  # (NFC)
    with pytest.raises(Rejected, match='card:empty:title'):
        cf.build_catalog(K1, name='Marie', seq=2000, cards=[card(1, title='  ')])


def test_cards_are_written_the_newest_first():
    catalog = cf.build_catalog(K1, name='Marie', seq=5000, cards=[card(1, published_at=10), card(3, published_at=30),
                                                                    card(2, published_at=30)])
    assert [c.uuid[-1] for c in catalog.cards] == ['2', '3', '1']  # (then by UUID)


def test_counts_languages_and_tags():
    catalog = cf.build_catalog(K1, name='Marie', seq=5000, cards=[
        card(1, rating='nsfw', language='fr', tags=('b', 'a')), card(2, language='en', tags=('a',)),
        card(3, language='fr', tags=('c',)), card(4, picture='ab' * 32)])
    assert catalog.counts == (3, 1)
    assert catalog.languages() == [('fr', 2), ('en', 1)]
    assert catalog.tags() == [('a', 2), ('b', 1), ('c', 1)]
    assert catalog.pictures() == {'ab' * 32} and catalog.card(card(3).uuid).language == 'fr'
    with pytest.raises(ValueError, match='missing'):
        cf.catalog_files(catalog, {})


def test_seq_always_grows():
    assert cf.next_seq(now=1000) == 1000
    assert cf.next_seq(1000, now=1000) == 1001  # (twice in a second)
    assert cf.next_seq(5000, now=1000) == 5001  # (a clock put back)
    assert cf.next_seq(500, now=1000) == 1000


def test_blocked_and_held():
    data, sig = files_of(vector('example'))
    with pytest.raises(Rejected, match='blocked'):
        cf.check_catalog(data, sig, now=NOW, blocked={KEYS['publisher_1']['nostr_public']})
    newer, newer_sig = files_of(vector('new_version'))
    assert cf.check_catalog(newer, newer_sig, now=NOW, held_seq=vector('example')['expected']['seq'])


def test_bdecode():
    assert cf.bdecode(b'd1:ai-3e1:bl0:i0eee') == {b'a': -3, b'b': [b'', 0]}
    for bad in (b'i03e', b'i-0e', b'01:a', b'd1:bi1e1:ai2ee', b'l', b'5:abc', b'x', b'd1:ai1e1:ai1ee'):
        with pytest.raises(ValueError):
            cf.bdecode(bad)


# --- a private DHT ----------------------------------------------------------------------------------

def test_the_pointer_in_a_private_dht():
    """Three libtorrent sessions on this computer, knowing only each other: the publisher puts its pointer (signed
    by libtorrent with the derived key), the others read it, check it, and see its next version."""
    lt = pytest.importorskip('libtorrent', reason='libtorrent (sharing files) is installed for Python 3.13 and earlier')
    sessions = [lt.session({'listen_interfaces': '127.0.0.1:0', 'enable_dht': True, 'enable_lsd': False,
                            'enable_upnp': False, 'enable_natpmp': False, 'dht_bootstrap_nodes': '',
                            'alert_mask': lt.alert_category.dht | lt.alert_category.error,
                            'dht_restrict_routing_ips': False, 'dht_restrict_search_ips': False,
                            'dht_enforce_node_id': False, 'dht_prefer_verified_node_ids': False})
                for _ in range(3)]
    try:
        deadline = time.monotonic() + 20
        while not all(s.listen_port() for s in sessions) and time.monotonic() < deadline:
            time.sleep(0.05)
        ports = [s.listen_port() for s in sessions]
        for s in sessions:
            for port in ports:
                s.add_dht_node(('127.0.0.1', port))
        key = cf.catalog_key(K1)
        salt = cf.SALT.encode()

        def alert(s, kind, seconds=5.0):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                s.wait_for_alert(100)
                for a in s.pop_alerts():
                    if isinstance(a, kind):
                        return a
            return None

        def put_then_get(reader, value: bytes, seq: int):
            """Put (again, until the nodes have met), then get from another session: the newest it finds."""
            for _ in range(20):
                sessions[0].dht_put_mutable_item(key.libtorrent_secret(), key.public_key, value, salt)
                alert(sessions[0], lt.dht_put_alert)
                reader.dht_get_mutable_item(key.public_key, salt)
                got = alert(reader, lt.dht_mutable_item_alert)
                if got is not None and got.item and cf.read_pointer(got.item).seq == seq:
                    return got
                time.sleep(0.3)
            pytest.fail('the pointer never reached the other sessions')

        first = cf.pointer_value('11' * 20, 1000)
        got = put_then_get(sessions[1], first, 1000)
        assert cf.read_pointer(got.item) == cf.Pointer('11' * 20, 1000)
        assert bytes(got.salt) == salt
        # libtorrent signed it with the 64-byte key derived here: the public key derived here checks it
        assert cf.ed25519_valid(key.public_key, bytes(got.signature), cf.bep44_signed(first, got.seq))

        second = cf.pointer_value('22' * 20, 2000)
        got = put_then_get(sessions[2], second, 2000)
        assert cf.read_pointer(got.item) == cf.Pointer('22' * 20, 2000)
        assert cf.ed25519_valid(key.public_key, bytes(got.signature), cf.bep44_signed(second, got.seq))
    finally:
        for s in sessions:
            s.pause()
