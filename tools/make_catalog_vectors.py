"""Make the test vectors of publishers' catalogs: tests/card_catalogs.json (see docs/card-catalogs.md).

    python tools/make_catalog_vectors.py           write them
    python tools/make_catalog_vectors.py --check   say whether the file is what this makes (changes nothing)

Everything is made the same way every time: fixed keys (the public test keys of tests/card_announcements.json),
fixed dates, signatures without auxiliary randomness, pictures drawn by Pillow. Pillow's WebP encoder
(libwebp) may change from one version to the next: the pictures would then change, and all that depends on
them (their SHA-256, catalog.json, its signature, the torrent). That's why the pictures already in the
file are kept (--new-pictures makes them again).

Once the format is fixed, the vectors never change: this is for the time it's still a draft.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rpapp.publishing import catalog_format as cf
from rpapp.publishing import nostr, torrents

OUT = ROOT / 'tests' / 'card_catalogs.json'
ANNOUNCEMENTS = json.loads((ROOT / 'tests' / 'card_announcements.json').read_text(encoding='utf-8'))
ZERO = bytes(32)
NOW = 1780272000                 # 2026-06-01: when the vectors are checked
FIRST = 1767225600               # 2026-01-01: the example catalog
SECOND = 1779278400              # 2026-05-20: its new version
OTHER = 1775001600               # 2026-04-01: the other publisher's
K1 = bytes.fromhex(ANNOUNCEMENTS['keys']['publisher_1']['secret'])
K2 = bytes.fromhex(ANNOUNCEMENTS['keys']['publisher_2']['secret'])
P1, P2 = nostr.public_key(K1), nostr.public_key(K2)
C1, C2 = cf.catalog_key(K1), cf.catalog_key(K2)
TRACKER = 'udp://tracker.opentrackr.org:1337/announce'


# --- the pieces -------------------------------------------------------------------------------------

def card_files() -> dict[str, torrents.CardFile]:
    """The cards' files: the announcements' example (a PNG card), and two JSON cards."""
    def json_card(name: str, description: str) -> bytes:
        return json.dumps({'spec': 'chara_card_v2', 'spec_version': '2.0',
                           'data': {'name': name, 'description': description, 'first_mes': 'Hello.'}},
                          ensure_ascii=False, indent=2).encode('utf-8')
    return {'reika': torrents.card_file(base64.b64decode(ANNOUNCEMENTS['file']['base64'])),
            'hana': torrents.card_file(json_card('Hana', 'A florist in a port town.')),
            'mira': torrents.card_file(json_card('Mira', 'A cartographer who maps dreams.'))}


def make_pictures(kept: dict[str, str]) -> dict[str, bytes]:
    """'reika': from the example card's own picture (as the app does for a PNG card); 'mira': drawn."""
    if kept:
        return {name: base64.b64decode(data) for name, data in kept.items()}
    from PIL import Image, ImageDraw
    reika = cf.make_picture(base64.b64decode(ANNOUNCEMENTS['file']['base64']))
    image = Image.new('RGB', (96, 128), (40, 60, 110))
    draw = ImageDraw.Draw(image)
    for i in range(0, 128, 8):
        draw.rectangle((0, i, 95, i + 3), fill=(40 + i, 90, 160 - i // 2))
    draw.ellipse((28, 30, 68, 70), fill=(235, 210, 120))
    out = io.BytesIO()
    image.save(out, 'PNG')
    return {'reika': reika, 'mira': cf.make_picture(out.getvalue())}


def entry(file: torrents.CardFile, **fields) -> cf.CardEntry:
    return cf.CardEntry(sha256=file.sha256, size=file.size, extension=file.extension, infohash=file.infohash,
                        **fields)


def as_expected(c: cf.Catalog) -> dict:
    return {'publisher_key': c.publisher_key, 'publisher_name': c.publisher_name, 'about': c.about,
            'catalog_key': c.catalog_key, 'seq': c.seq, 'cards': [entry_expected(e) for e in c.cards]}


def entry_expected(e: cf.CardEntry) -> dict:
    return {'uuid': e.uuid, 'title': e.title, 'published_name': e.published_name, 'published_at': e.published_at,
            'rating': e.rating, 'spec': e.spec, 'sha256': e.sha256, 'size': e.size, 'extension': e.extension,
            'infohash': e.infohash, 'description': e.description, 'tags': list(e.tags), 'language': e.language,
            'trackers': list(e.trackers), 'picture': e.picture}


def note_expected(n: cf.CatalogNote) -> dict:
    return {'publisher_key': n.publisher_key, 'created_at': n.created_at, 'publisher_name': n.publisher_name,
            'about': n.about, 'catalog_key': n.catalog_key, 'infohash': n.infohash, 'seq': n.seq, 'sfw': n.sfw,
            'nsfw': n.nsfw, 'published': [n.published_sfw, n.published_nsfw],
            'languages': [list(x) for x in n.languages], 'tags': list(n.tags)}


def link_expected(link: cf.CatalogLink) -> dict:
    return {'catalog_key': link.catalog_key, 'publisher_key': link.publisher_key, 'infohash': link.infohash,
            'name': link.name}


def text(data: bytes) -> str:
    """A file's bytes, in the vectors: as text when it's UTF-8 (catalog.json, catalog.sig)."""
    return data.decode('utf-8')


def sign(data: bytes, *, secret: bytes = K1, key: cf.CatalogKey | None = None, link_by: bytes | None = None) -> str:
    """catalog.sig for these bytes: signed by `key` (the secret's catalog key), its link by `link_by`."""
    key = key or cf.catalog_key(secret)
    return text(cf.signatures_file(key.sign(data), cf.sign_link(link_by or secret, key.public_key, aux=ZERO)))


def dump(data) -> bytes:
    return json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


# --- the vectors ------------------------------------------------------------------------------------

def vectors(kept_pictures: dict[str, str]) -> dict:
    files = card_files()
    pictures = make_pictures(kept_pictures)
    sha = {name: hashlib.sha256(data).hexdigest() for name, data in pictures.items()}
    reika_description = ANNOUNCEMENTS['valid'][0]['event']['content']

    reika = entry(files['reika'], uuid='550e8400-e29b-41d4-a716-446655440000', title='Reika Shichijo',
                  published_name='Marie', published_at=FIRST, rating='sfw', spec='chara_card_v2',
                  description=reika_description, tags=('anime', 'university', 'roleplay'), language='en',
                  trackers=(TRACKER,), picture=sha['reika'])
    hana = entry(files['hana'], uuid='0b9e1c3a-6f2d-4e8b-9a71-2c5d8e4f6a10', title='Hana',
                 published_name='Marie', published_at=FIRST - 86400, rating='nsfw', spec='chara_card_v2',
                 description='Une fleuriste dans une ville portuaire.\n\nElle connaît le langage des fleurs.',
                 tags=('romance', 'slice-of-life'), language='fr')
    example = cf.build_catalog(K1, name='Marie', about='Cards I write, mostly slice of life.', seq=FIRST,
                               cards=[reika, hana], aux=ZERO)

    reika2 = entry(files['reika'], uuid=reika.uuid, title='Reika Shichijo', published_name='Marie L.',
                   published_at=SECOND, rating='sfw', spec='chara_card_v2',
                   description=reika_description + '\n\nNow with a rival.',
                   tags=('anime', 'university', 'roleplay', 'rivals'), language='en', trackers=(TRACKER,),
                   picture=sha['reika'])
    mira = entry(files['mira'], uuid='7c1f4b2e-9d3a-4c6e-8f50-1a2b3c4d5e6f', title='Mira', published_name='Marie L.',
                 published_at=SECOND - 3600, rating='sfw', spec='chara_card_v2',
                 description='A cartographer who maps dreams.', tags=('fantasy', 'anime'), picture=sha['mira'])
    new_version = cf.build_catalog(K1, name='Marie L.', about='Cards I write, mostly slice of life.', seq=SECOND,
                                   cards=[reika2, mira], aux=ZERO)

    other = cf.build_catalog(K2, name='Marie', seq=OTHER, aux=ZERO, cards=[
        entry(files['reika'], uuid=reika.uuid, title='Reika (alt)', published_name='Marie', published_at=OTHER,
              rating='nsfw', spec='chara_card_v2')])
    empty = cf.build_catalog(K2, name='Marie', seq=OTHER + 86400, aux=ZERO, cards=[])

    def valid_item(name: str, about: str, catalog: cf.Catalog, *, torrent: bool = True, note_at: int | None = None):
        item = {'name': name, 'about': about, 'catalog_json': text(catalog.json),
                'catalog_sig': text(catalog.signatures_file()),
                'check': {'catalog_key': catalog.catalog_key, 'publisher_key': catalog.publisher_key},
                'expected': as_expected(catalog)}
        if torrent:
            contents = cf.catalog_files(catalog, {sha[n]: pictures[n] for n in pictures})
            t = cf.catalog_torrent(contents)
            value = cf.pointer_value(t.infohash, catalog.seq)
            key = C1 if catalog.publisher_key == P1 else C2
            item['torrent'] = {
                'files': [[path, len(data)] for path, data in sorted(contents.items())],
                'info_hex': t.info.hex(), 'infohash': t.infohash, 'infohash_v2': t.infohash_v2,
                'piece_layers': {root.hex(): layer.hex() for root, layer in t.piece_layers.items()}}
            item['pointer'] = {'value_hex': value.hex(), 'stored_hex': cf.stored_value(value).hex(), 'bep44_seq': 1,
                               'signed_hex': cf.bep44_signed(value, 1).hex(),
                               'signature': key.sign(cf.bep44_signed(value, 1)).hex()}
            note = cf.build_note(K1 if catalog.publisher_key == P1 else K2, catalog, t.infohash,
                                 created_at=note_at or catalog.seq, aux=ZERO)
            item['note'] = {'event': note.event.to_dict(), 'expected': note_expected(note)}
            item['link'] = cf.CatalogLink(catalog.catalog_key, catalog.publisher_key, t.infohash,
                                          catalog.publisher_name).text()
        return item

    valid = [
        valid_item('example', 'The catalog in docs/card-catalogs.md: two cards, one SFW in English with a picture, '
                   'one NSFW in French without; its torrent, DHT pointer, Nostr note and link.', example),
        valid_item('new_version', 'Its next version: Reika updated (a new published name, description and tag), Hana '
                   'withdrawn (gone from the catalog), Mira added (no language). Newer than the example.',
                   new_version, note_at=SECOND + 86400),
        valid_item('other_publisher', 'Another publisher, the same UUID and file: another card. All its cards NSFW, '
                   'so its note has a content warning.', other),
        valid_item('empty', 'The other publisher withdrew everything: a catalog without cards is valid.', empty),
    ]

    # Hand-written: what build_catalog() wouldn't write, but readers accept
    tolerant = json.loads(example.json)
    tolerant['comment'] = 'unknown fields are ignored, at every level'
    tolerant['publisher']['website'] = 'https://example.invalid'
    card = tolerant['cards'][0]
    card.update(x_rating_reason='none', tags=['Slice of Life', '#Anime', 'anime', '', 'x' * 33, cf.FORMAT,
                                              'Call_of_Duty!', 'callofduty', "Director's Cut", '--Sci--Fi--',
                                              'Fallout 4', 'ゲーム', 'हिंदी कहानी', '!!!'],
                language='fr-CA', trackers=['ftp://nope', TRACKER, '  ' + TRACKER, 'udp://two.example:80/announce'])
    card['file']['mime'] = 'image/png'
    tolerant['cards'][1].update(language=None, picture=None, description='')
    data = dump(tolerant)
    valid.append({'name': 'tolerant', 'about': 'Unknown fields at every level; tags to normalize (spaces, #, '
                  'repeated, empty, too long, the marker, punctuation, apostrophes, the same but for its dashes, '
                  'other alphabets); a language with a region; trackers to filter; null '
                  'language and picture; an empty description.', 'catalog_json': text(data),
                  'catalog_sig': sign(data), 'check': {'catalog_key': C1.hex, 'publisher_key': P1},
                  'expected': as_expected(cf.check_catalog(data, sign(data).encode(), now=NOW))})
    ahead = json.loads(example.json)
    ahead['seq'] = NOW + cf.FUTURE
    data = dump(ahead)
    valid.append({'name': 'fifteen_minutes_ahead', 'about': 'seq 15 minutes after "now": still accepted.',
                  'catalog_json': text(data), 'catalog_sig': sign(data), 'check': {},
                  'expected': as_expected(cf.check_catalog(data, sign(data).encode(), now=NOW))})

    return {
        '_about': 'Test vectors for docs/card-catalogs.md (schema 1), made by tools/make_catalog_vectors.py. The two '
                  'Nostr keys are the public test keys of tests/card_announcements.json: never publish with them, '
                  'nor with their catalog keys. Signatures were made with zero auxiliary randomness, so they are '
                  'reproducible; real ones are random: check them, never compare them. "now" is the time to '
                  'check against.',
        'now': NOW,
        'keys': {name: {'nostr_secret': secret.hex(), 'nostr_public': nostr.public_key(secret),
                        'catalog_seed': key.seed.hex(), 'catalog_public': key.hex,
                        'libtorrent_secret': key.libtorrent_secret().hex(),
                        'link_message': cf.link_message(key.public_key).hex(),
                        'link_signature': cf.sign_link(secret, key.public_key, aux=ZERO).hex()}
                 for name, secret, key in (('publisher_1', K1, C1), ('publisher_2', K2, C2))},
        'card_files': {name: {'sha256': f.sha256, 'size': f.size, 'extension': f.extension, 'infohash': f.infohash}
                       for name, f in files.items()},
        'pictures': {name: base64.b64encode(data).decode('ascii') for name, data in pictures.items()},
        'valid': valid,
        'invalid': invalid(example, other),
        'invalid_notes': invalid_notes(json.loads(json.dumps(valid[0]['note']['event']))),
        'links': links(valid[0]['link']),
        'invalid_links': invalid_links(valid[0]['link']),
        'invalid_torrents': invalid_torrents(valid[0]['torrent']['files']),
        'missing_picture': {'about': 'The example, its torrent without Reika\'s picture: refused.',
                            'paths': [p for p, _ in valid[0]['torrent']['files'] if not p.startswith('pictures/')],
                            'error': 'missing_picture'},
        'invalid_pictures': invalid_pictures(pictures['reika']),
        'invalid_pointers': invalid_pointers(),
    }


def invalid(example: cf.Catalog, other: cf.Catalog) -> list[dict]:
    """Catalogs with one problem each, and the code they're refused with. All signed properly unless the
    problem is the signature: the check reaches their problem."""
    out: list[dict] = []

    def add(name: str, about: str, error: str, data: bytes, sig: str | None = None, check: dict | None = None):
        out.append({'name': name, 'about': about, 'catalog_json': data.decode('utf-8', 'surrogateescape')
                    if _utf8(data) else None, 'catalog_json_base64': None if _utf8(data)
                    else base64.b64encode(data).decode('ascii'),
                    'catalog_sig': sign(data) if sig is None else sig,
                    'check': {'catalog_key': C1.hex, 'publisher_key': P1, **(check or {})}, 'error': error})

    def changed(about_path: str, value, *, delete: bool = False) -> bytes:
        data = json.loads(example.json)
        node, parts = data, about_path.split('.')
        for part in parts[:-1]:
            node = node[int(part)] if isinstance(node, list) else node[part]
        last = int(parts[-1]) if isinstance(node, list) else parts[-1]
        if delete:
            del node[last]
        else:
            node[last] = value
        return dump(data)

    def case(name, about, error, path, value=None, *, delete=False, check=None):
        add(name, about, error, changed(path, value, delete=delete), check=check)

    good = example.json
    # catalog.sig
    add('sig_not_json', 'catalog.sig isn\'t JSON.', 'bad_signature_file', good, sig='not json')
    add('sig_without_link', 'catalog.sig has no "link".', 'bad_signature_file', good,
        sig=json.dumps({'catalog': example.signature.hex()}))
    add('sig_uppercase', 'catalog.sig\'s hex digits in uppercase.', 'bad_signature_file', good,
        sig=json.dumps({'catalog': example.signature.hex().upper(), 'link': example.link.hex()}))
    # catalog.json, as JSON
    add('not_utf8', 'catalog.json isn\'t UTF-8 (Latin-1).', 'malformed',
        good.replace(b'Reika Shichijo', 'Réika'.encode('latin-1')))
    add('byte_order_mark', 'catalog.json starts with a byte order mark.', 'malformed', b'\xef\xbb\xbf' + good)
    add('duplicate_key', '"seq" twice: readers would disagree on which counts.', 'malformed',
        good.replace(b'"seq":', b'"seq":1,"seq":', 1))
    add('nan', 'NaN isn\'t JSON (Python reads it by default).', 'malformed', good.replace(b'"schema":1', b'"schema":NaN'))
    add('lone_surrogate', 'A title with a lone surrogate (\\ud800).', 'malformed',
        good.replace(b'Reika Shichijo', b'Reika \\ud800'))
    add('not_an_object', 'A JSON array.', 'malformed', b'[' + good + b']')
    case('control_character', 'A title with a bell character (U+0007).', 'control_character', 'cards.0.title',
         'Reika\u0007')
    case('wrong_format', '"format" isn\'t the format\'s.', 'not_a_catalog', 'format', 'ai-roleplay-character-card')
    case('no_format', 'No "format".', 'not_a_catalog', 'format', delete=True)
    case('no_schema', 'No "schema".', 'missing_field:schema', 'schema', delete=True)
    case('schema_2', 'Schema 2: unknown to this version.', 'unsupported_schema', 'schema', 2)
    case('schema_string', 'Schema "1": a string, not a number.', 'unsupported_schema', 'schema', '1')
    # keys and signatures
    case('no_catalog_key', 'No "catalog_key".', 'missing_field:catalog_key', 'catalog_key', delete=True)
    case('catalog_key_uppercase', 'The catalog key in uppercase hex.', 'bad_catalog_key', 'catalog_key', C1.hex.upper())
    add('wrong_catalog_key', 'The other publisher\'s catalog, checked as the example\'s (its key asked for).',
        'wrong_catalog_key', other.json, sig=text(other.signatures_file()))
    add('bad_signature', 'A title changed after signing.', 'bad_signature',
        good.replace(b'Reika Shichijo', b'Reika Shichijo!'), sig=text(example.signatures_file()))
    add('signed_by_another_key', 'Signed by the other publisher\'s catalog key.', 'bad_signature', good,
        sig=sign(good, key=C2, link_by=K1))
    case('no_publisher', 'No "publisher".', 'missing_field:publisher', 'publisher', delete=True)
    case('publisher_not_an_object', '"publisher" is a string.', 'bad_publisher', 'publisher', 'Marie')
    case('no_publisher_key', 'No "publisher.key".', 'missing_field:publisher.key', 'publisher.key', delete=True)
    case('publisher_key_short', 'A publisher key of 63 hex digits.', 'bad_publisher_key', 'publisher.key', P1[:63])
    case('wrong_publisher', 'The example, checked against the other publisher\'s Nostr key.', 'wrong_publisher',
         'publisher.name', 'Marie', check={'publisher_key': P2})
    data = changed('publisher.key', P2)
    add('link_by_another', 'Claims the other publisher, who never signed this catalog key: their link signature '
        'is missing (here, the example\'s is given). Nobody can slip cards into someone else\'s catalog.',
        'bad_link', data, sig=sign(data), check={'publisher_key': P2})
    add('link_signed_by_the_wrong_key', 'The link signed by the other publisher\'s Nostr key.', 'bad_link', good,
        sig=sign(good, link_by=K2))
    # its version
    case('no_seq', 'No "seq".', 'missing_field:seq', 'seq', delete=True)
    case('seq_zero', 'seq 0.', 'bad_seq', 'seq', 0)
    case('seq_string', 'seq as a string.', 'bad_seq', 'seq', str(FIRST))
    case('seq_fraction', 'seq with a fraction.', 'bad_seq', 'seq', FIRST + 0.5)
    case('seq_boolean', 'seq true.', 'bad_seq', 'seq', True)
    case('seq_too_big', 'seq beyond 2^53 - 1.', 'bad_seq', 'seq', 2 ** 53)
    case('from_the_future', 'seq 15 minutes and 1 second after "now".', 'from_the_future', 'seq',
         NOW + cf.FUTURE + 1)
    add('same_seq_held', 'The version already held, again.', 'not_newer', good, check={'held_seq': FIRST})
    add('older_than_held', 'Older than the version held.', 'not_newer', good, check={'held_seq': SECOND})
    # the publisher
    case('no_publisher_name', 'No "publisher.name".', 'missing_field:publisher.name', 'publisher.name', delete=True)
    case('publisher_name_spaces', 'A name of spaces (an ideographic space among them).', 'empty:publisher.name',
         'publisher.name', ' \u3000 ')
    case('publisher_name_101', 'A name of 101 characters.', 'too_long:publisher.name', 'publisher.name', 'é' * 101)
    case('about_number', '"about" a number.', 'bad_about', 'publisher.about', 1)
    case('about_too_long', 'An about text of 2,050 bytes (1,025 two-byte characters): counted in bytes.',
         'too_long:about', 'publisher.about', 'é' * 1025)
    # the cards
    case('no_cards', 'No "cards".', 'missing_field:cards', 'cards', delete=True)
    case('cards_object', '"cards" an object.', 'bad_cards', 'cards', {})
    case('card_not_an_object', 'A card that is a string.', 'card:not_an_object', 'cards.1', 'Hana')
    for name in cf.CARD_FIELDS:
        case(f'card_no_{name}', f'A card without "{name}".', f'card:missing_field:{name}', f'cards.0.{name}',
             delete=True)
    case('card_uuid_uppercase', 'A UUID in uppercase.', 'card:bad_uuid', 'cards.0.uuid',
         '550E8400-E29B-41D4-A716-446655440000')
    case('card_uuid_braces', 'A UUID in braces.', 'card:bad_uuid', 'cards.0.uuid',
         '{550e8400-e29b-41d4-a716-446655440000}')
    case('card_title_spaces', 'A title of spaces.', 'card:empty:title', 'cards.0.title', '\u00a0 ')
    case('card_title_201', 'A title of 201 characters.', 'card:too_long:title', 'cards.0.title', 'R' * 201)
    case('card_published_name_empty', 'An empty published name.', 'card:empty:published_name',
         'cards.0.published_name', '')
    case('card_published_name_101', 'A published name of 101 characters.', 'card:too_long:published_name',
         'cards.0.published_name', 'M' * 101)
    case('card_published_after_seq', 'Published after the catalog was made.', 'card:bad_published_at',
         'cards.0.published_at', FIRST + 1)
    case('card_published_negative', 'Published at -1.', 'card:bad_published_at', 'cards.0.published_at', -1)
    case('card_rating_uppercase', 'Rating "NSFW".', 'card:bad_rating', 'cards.1.rating', 'NSFW')
    case('card_spec', 'spec "V2".', 'card:bad_spec', 'cards.0.spec', 'V2')
    case('card_file_no_extension', 'A file without its extension.', 'card:bad_file', 'cards.0.file.extension',
         delete=True)
    case('card_file_zip', 'A file of extension "zip".', 'card:bad_file', 'cards.0.file.extension', 'zip')
    case('card_file_empty', 'A file of 0 bytes.', 'card:bad_file', 'cards.0.file.size', 0)
    case('card_file_size_string', 'A file size as a string.', 'card:bad_file', 'cards.0.file.size', '1326')
    case('card_file_too_big', 'A file of 100 MiB and one byte.', 'card:file_too_big', 'cards.0.file.size',
         cf.MAX_FILE_BYTES + 1)
    case('card_infohash_39', 'An infohash of 39 hex digits.', 'card:bad_infohash', 'cards.0.infohash',
         example.cards[0].infohash[:39])
    case('card_description_null', 'A description null.', 'card:bad_description', 'cards.0.description', None)
    case('card_description_too_long', 'A description of 32 KiB and one byte.', 'card:too_long:description',
         'cards.0.description', 'é' * (cf.MAX_DESCRIPTION_BYTES // 2) + 'x')
    case('card_tags_number', 'A tag that is a number.', 'card:bad_tags', 'cards.0.tags', ['anime', 3])
    case('card_language_number', 'A language that is a number.', 'card:bad_language', 'cards.0.language', 1)
    case('card_trackers_string', 'Trackers as a string, not a list.', 'card:bad_trackers', 'cards.0.trackers',
         TRACKER)
    case('card_picture_uppercase', 'A picture\'s SHA-256 in uppercase.', 'card:bad_picture', 'cards.0.picture',
         example.cards[0].picture.upper())
    case('card_duplicate_uuid', 'Two cards with the same UUID.', 'card:duplicate_uuid', 'cards.1.uuid',
         example.cards[0].uuid)
    return out


def _utf8(data: bytes) -> bool:
    try:
        data.decode('utf-8')
        return True
    except UnicodeDecodeError:
        return False


def invalid_notes(event: dict) -> list[dict]:
    out: list[dict] = []

    def resigned(tags=None, *, kind=cf.KIND_NOTE, content=None, created_at=None, secret=K1) -> dict:
        e = nostr.sign(secret, kind=kind, tags=event['tags'] if tags is None else tags,
                       content=event['content'] if content is None else content,
                       created_at=event['created_at'] if created_at is None else created_at, aux=ZERO)
        return e.to_dict()

    def without(name: str, count: int = 1) -> list:
        tags, dropped = [], 0
        for t in event['tags']:
            if t[0] == name and dropped < count:
                dropped += 1
                continue
            tags.append(t)
        return tags

    def replaced(name: str, value: list) -> list:
        return [value if t[0] == name else t for t in event['tags']]

    def add(name, about, error, data):
        out.append({'name': name, 'about': about, 'event': data, 'error': error})

    add('malformed', 'created_at as a string.', 'malformed', {**event, 'created_at': str(event['created_at'])})
    add('too_many_tags', '251 tags.', 'too_large', resigned(event['tags'] + [['t', f'x{i}'] for i in range(
        cf.MAX_NOTE_TAGS + 1 - len(event['tags']))]))
    add('wrong_kind', 'Kind 30003 (a NIP-51 set).', 'wrong_kind', resigned(kind=30003))
    add('no_marker', 'No ["t", "ai-roleplay-card-catalog"].', 'not_a_catalog',
        resigned([t for t in event['tags'] if t != ['t', cf.FORMAT]]))
    add('no_schema', 'No schema tag.', 'missing_tag:schema', resigned(without('schema')))
    add('two_schemas', 'Two schema tags.', 'duplicate_tag:schema', resigned(event['tags'] + [['schema', '1']]))
    add('schema_2', 'Schema 2.', 'unsupported_schema', resigned(replaced('schema', ['schema', '2'])))
    add('control_character', 'A publisher name with a bell character.', 'control_character',
        resigned(replaced('publisher', ['publisher', 'Marie\u0007'])))
    add('id_mismatch', 'The content changed after signing.', 'id_mismatch', {**event, 'content': 'Changed.'})
    add('bad_signature', 'Signed by another key.', 'bad_signature',
        {**event, 'sig': resigned(secret=K2)['sig']})
    add('from_the_future', 'Dated 15 minutes and 1 second after "now".', 'from_the_future',
        resigned(created_at=NOW + cf.FUTURE + 1))
    add('no_d', 'No d tag.', 'missing_tag:d', resigned(without('d')))
    add('two_x', 'Two x tags.', 'duplicate_tag:x', resigned(event['tags'] + [['x', '0' * 40]]))
    add('no_cards', 'No cards tag.', 'missing_tag:cards', resigned(without('cards')))
    add('other_d', 'Another d tag: not this publisher\'s catalog note.', 'bad_d', resigned(replaced('d', ['d', 'x'])))
    add('publisher_empty', 'An empty publisher name.', 'empty:publisher', resigned(replaced('publisher', ['publisher', ' '])))
    add('publisher_101', 'A publisher name of 101 characters.', 'too_long:publisher',
        resigned(replaced('publisher', ['publisher', 'M' * 101])))
    catalog = next(t for t in event['tags'] if t[0] == 'catalog')
    add('catalog_key_short', 'A catalog key of 63 hex digits.', 'bad_catalog_key',
        resigned(replaced('catalog', ['catalog', catalog[1][:63], cf.SALT])))
    add('no_salt', 'The catalog tag without its salt.', 'bad_salt', resigned(replaced('catalog', ['catalog', catalog[1]])))
    add('other_salt', 'Another salt.', 'bad_salt', resigned(replaced('catalog', ['catalog', catalog[1], 'x'])))
    add('infohash_uppercase', 'The infohash in uppercase.', 'bad_infohash',
        resigned(replaced('x', ['x', next(t for t in event['tags'] if t[0] == 'x')[1].upper()])))
    add('seq_leading_zero', 'seq "01767225600".', 'bad_seq', resigned(replaced('seq', ['seq', '0' + str(FIRST)])))
    add('cards_one_count', 'The cards tag with one count.', 'bad_cards', resigned(replaced('cards', ['cards', '1'])))
    add('cards_501', '501 SFW cards.', 'bad_cards', resigned(replaced('cards', ['cards', '501', '0'])))
    add('about_too_long', 'An about text of 2,049 bytes.', 'too_long:about', resigned(content='x' * 2049))
    add('two_published', 'Two published tags.', 'duplicate_tag:published',
        resigned(event['tags'] + [['published', '0', '0']]))
    add('published_after_seq', 'A newest SFW card published after the catalog\'s seq.', 'bad_published',
        resigned(replaced('published', ['published', str(FIRST + 1), '0'])))
    add('published_one_date', 'The published tag with one date.', 'bad_published',
        resigned(replaced('published', ['published', str(FIRST)])))
    return out


def links(example: str) -> list[dict]:
    minimal = f'magnet:?xs=urn:btpk:{C1.hex}&s={cf.SALT.encode().hex()}'
    reordered = (f'magnet:?dn=Marie&x.pub={nostr.to_npub(P1)}&xt=urn:btih:{"ab" * 20}&s={cf.SALT.encode().hex()}'
                 f'&xs=urn:btpk:{C1.hex.upper()}&tr=udp%3A%2F%2Ftracker.example%3A80')
    return [{'name': name, 'about': about, 'link': link, 'expected': link_expected(cf.parse_link(link))}
            for name, about, link in (
                ('example', 'The example catalog\'s link, as the app copies it.', example),
                ('minimal', 'BEP 46\'s link alone: the catalog key and the salt.', minimal),
                ('reordered', 'Parameters in another order, the key in uppercase, an unknown parameter (tr).',
                 reordered))]


def invalid_links(example: str) -> list[dict]:
    salt = cf.SALT.encode().hex()
    return [{'name': name, 'about': about, 'link': link, 'error': error} for name, about, link, error in (
        ('web_address', 'A web address.', 'https://example.invalid/catalog', 'not_a_link'),
        ('torrent_magnet', 'A torrent\'s magnet link (xt only).', 'magnet:?xt=urn:btih:' + 'ab' * 20, 'not_a_link'),
        ('key_short', 'A catalog key of 63 hex digits.', f'magnet:?xs=urn:btpk:{C1.hex[:63]}&s={salt}',
         'bad_catalog_key'),
        ('no_salt', 'No salt.', f'magnet:?xs=urn:btpk:{C1.hex}', 'bad_salt'),
        ('other_salt', 'Another salt.', f'magnet:?xs=urn:btpk:{C1.hex}&s={b"other".hex()}', 'bad_salt'),
        ('infohash_short', 'An xt infohash of 39 hex digits.',
         f'magnet:?xs=urn:btpk:{C1.hex}&s={salt}&xt=urn:btih:{"a" * 39}', 'bad_infohash'),
        ('nsec', 'A secret key (nsec) for x.pub.',
         f'magnet:?xs=urn:btpk:{C1.hex}&s={salt}&x.pub={nostr.to_nsec(K1)}', 'bad_publisher_key'))]


def invalid_torrents(files: list) -> list[dict]:
    pictures = [f for f in files if f[0].startswith('pictures/')]
    others = [f for f in files if not f[0].startswith('pictures/')]
    out = [{'name': name, 'about': about, 'torrent_name': tname, 'files': fl, 'error': error}
           for name, about, tname, fl, error in (
               ('other_name', 'A torrent named "cards".', 'cards', files, 'bad_torrent_name'),
               ('extra_file', 'A file besides those of the format.', 'catalog', files + [['readme.txt', 10]],
                'unexpected_file'),
               ('picture_png', 'A picture in PNG.', 'catalog', others + [['pictures/' + 'a' * 64 + '.png', 10]],
                'unexpected_file'),
               ('picture_short_name', 'A picture not named by a SHA-256.', 'catalog',
                others + [['pictures/reika.webp', 10]], 'unexpected_file'),
               ('picture_in_a_folder', 'A picture one folder further.', 'catalog',
                others + [['pictures/x/' + 'a' * 64 + '.webp', 10]], 'unexpected_file'),
               ('no_catalog_json', 'Without catalog.json.', 'catalog',
                [f for f in files if f[0] != cf.JSON_NAME], 'missing_file:catalog.json'),
               ('no_catalog_sig', 'Without catalog.sig.', 'catalog',
                [f for f in files if f[0] != cf.SIGNATURES_NAME], 'missing_file:catalog.sig'),
               ('catalog_json_too_big', 'catalog.json of 8 MiB and one byte.', 'catalog',
                [[p, cf.MAX_JSON_BYTES + 1 if p == cf.JSON_NAME else s] for p, s in files], 'too_big:catalog.json'),
               ('catalog_sig_too_big', 'catalog.sig of 1,025 bytes.', 'catalog',
                [[p, 1025 if p == cf.SIGNATURES_NAME else s] for p, s in files], 'too_big:catalog.sig'),
               ('picture_too_big', 'A picture of 96 KiB and one byte.', 'catalog',
                others + [[pictures[0][0], cf.MAX_PICTURE_BYTES + 1]], 'too_big:picture'))]
    return out


def invalid_pictures(good: bytes) -> list[dict]:
    from PIL import Image
    def webp(size) -> bytes:
        out = io.BytesIO()
        Image.new('RGB', size, (200, 100, 50)).save(out, 'WEBP', quality=50)
        return out.getvalue()
    def png() -> bytes:
        out = io.BytesIO()
        Image.new('RGB', (8, 8), (200, 100, 50)).save(out, 'PNG')
        return out.getvalue()
    garbage = b'RIFF' + (100).to_bytes(4, 'little') + b'WEBP' + b'VP8 ' + bytes(range(92))
    big = b'RIFF' + (cf.MAX_PICTURE_BYTES).to_bytes(4, 'little') + b'WEBP'  # (then zeros, up to 96 KiB + 1)
    cases = [('png', 'A PNG named .webp.', png(), None, 'not_webp'),
             ('wide', 'A WebP of 513 × 10 pixels.', webp((513, 10)), None, 'picture_too_large'),
             ('mismatch', 'Not the picture its name says (another SHA-256).', good, '0' * 64, 'picture_mismatch'),
             ('garbage', 'A WebP header, then nothing that decodes.', garbage, None, 'bad_picture'),
             ('too_big', '96 KiB and one byte: a WebP header, then zeros ("zeros" of them).', big, None,
              'too_big:picture')]
    out = []
    for name, about, data, sha, error in cases:
        zeros = cf.MAX_PICTURE_BYTES + 1 - len(data) if name == 'too_big' else 0
        out.append({'name': name, 'about': about, 'base64': base64.b64encode(data).decode('ascii'), 'zeros': zeros,
                    'sha256': sha or hashlib.sha256(data + bytes(zeros)).hexdigest(), 'error': error})
    return out


def invalid_pointers() -> list[dict]:
    good = cf.pointer_value('ab' * 20, FIRST)
    cases = [('not_bencoded', 'Not bencoded.', b'{"ih": 1}'),
             ('ih_19', 'ih of 19 bytes.', torrents.bencode({'ih': bytes(19), 'seq': FIRST})),
             ('seq_0', 'seq 0.', torrents.bencode({'ih': bytes(20), 'seq': 0})),
             ('no_seq', 'No seq.', torrents.bencode({'ih': bytes(20)})),
             ('keys_unsorted', 'Its keys out of order: not bencoded as BitTorrent writes it.',
              b'd3:seqi1e2:ih20:' + bytes(20) + b'e'),
             ('trailing', 'Something after the value.', good + b'e')]
    return [{'name': name, 'about': about, 'value_hex': value.hex(), 'error': 'bad_pointer'}
            for name, about, value in cases]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--check', action='store_true', help='say whether the file is what this makes')
    parser.add_argument('--new-pictures', action='store_true', help='draw the pictures again')
    args = parser.parse_args()
    current = json.loads(OUT.read_text(encoding='utf-8')) if OUT.exists() else {}
    made = vectors({} if args.new_pictures else current.get('pictures', {}))
    text_out = json.dumps(made, ensure_ascii=False, indent=1) + '\n'
    if args.check:
        same = OUT.exists() and OUT.read_text(encoding='utf-8') == text_out
        print('The vectors are what this makes.' if same else 'The vectors differ from what this makes.')
        sys.exit(0 if same else 1)
    OUT.write_text(text_out, encoding='utf-8')
    print(f'Wrote {OUT.relative_to(ROOT)}: {len(made["valid"])} valid catalogs, {len(made["invalid"])} invalid; '
          f'{len(made["invalid_notes"])} invalid notes.')


if __name__ == '__main__':
    main()
