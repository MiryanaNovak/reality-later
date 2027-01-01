"""Publishers' catalogs, schema 1: docs/card-catalogs.md, which this follows step by step.

A publisher's catalog lists all their cards. It travels as a torrent (catalog.json, catalog.sig and a picture
per card), found through a signed pointer in BitTorrent's DHT (BEP 44, with BEP 46's link), and announced on Nostr by
one note per publisher. The card files themselves are shared as before (torrents.card_file()).

    catalog_key()          the publisher's catalog key (Ed25519), derived from their Nostr key
    build_catalog()        a new catalog, signed; check_catalog() one received
    catalog_files()        its files, and catalog_torrent() its torrent; check_torrent_files() a torrent's list
    check_contents()       a catalog against the files of its torrent (each picture it names is there)
    make_picture()         a card's picture for the catalog (square); check_picture() one received, saved again
    pointer_value()        the DHT pointer's value (as libtorrent puts it); read_pointer() one received
    build_note()           the publisher's Nostr note; check_note() one received
    CatalogLink            the catalog's link (a BEP 46 magnet link): text(), and parse_link()

What's built is checked like what's received: a catalog this app would refuse is never made (the error says
which rule it breaks, with the same codes). tests/card_catalogs.json has the cases.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import re
import time
import unicodedata
from collections import Counter
from collections.abc import Container, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import parse_qsl, quote

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from . import nostr, torrents
from .nostr import Event, Malformed

FORMAT = 'ai-roleplay-card-catalog'      # catalog.json's "format", and the Nostr note's t tag
SCHEMA = 1
KIND_NOTE = 32003                        # addressable (30000-39999): relays keep the newest per publisher
SALT = 'reality-later-catalog'           # the DHT pointer's salt, and the note's d tag
KEY_INFO = b'reality-later catalog key 1'    # HKDF's info, deriving the catalog key
LINK_TAG = b'reality-later catalog link 1'   # what the Nostr key signs, before the catalog key
TORRENT_NAME = 'catalog'
JSON_NAME, SIGNATURES_NAME, PICTURES = 'catalog.json', 'catalog.sig', 'pictures'
LANGUAGE_LABEL = 'ISO-639-1'

MAX_CARDS = 500
MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_SIGNATURES_BYTES = 1024
MAX_PICTURE_BYTES = 96 * 1024
MAX_PICTURE_SIDE = 512                   # pixels, on its longest side (publishers make it square)
MAX_CATALOG_BYTES = 64 * 1024 * 1024     # all its files
MAX_TITLE = 200                          # characters
MAX_NAME = 100
MAX_DESCRIPTION_BYTES = 32 * 1024
MAX_ABOUT_BYTES = 2 * 1024
MAX_CARD_TAGS = 20
MAX_CARD_TAG = 32
MAX_TRACKERS = 5
MAX_TRACKER_BYTES = 256
MAX_FILE_BYTES = 100 * 1024 * 1024       # a card file (as in docs/card-announcements.md)
MAX_NUMBER = 2 ** 53 - 1                 # whole numbers, as JSON readers everywhere read them exactly
MAX_NOTE_BYTES = 48 * 1024
MAX_NOTE_TAGS = 250
MAX_NOTE_CARD_TAGS = 80
MAX_NOTE_LANGUAGES = 40
FUTURE = 15 * 60                         # seconds ahead of our clock still accepted
MAX_POINTER_BYTES = 1000                 # BEP 44's limit on a value

RATINGS = ('sfw', 'nsfw')
EXTENSIONS = ('png', 'json', 'charx')
CARD_FIELDS = ('uuid', 'title', 'published_name', 'published_at', 'rating', 'spec', 'file', 'infohash')

_UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
_SPEC = re.compile(r'[a-z0-9_]{1,32}')
_HEX = re.compile(r'[0-9a-f]*')
_CONTROL = re.compile('[\x00-\x08\x0b\x0c\x0e-\x1f]')  # (tab, line feed and carriage return are fine)
_TRACKER = re.compile(r'(?:udp|http|https)://[^\s/?#]+[^\s]*')
_LANGUAGE = re.compile(r'[a-z]{2}')
_DECIMAL = re.compile(r'0|[1-9][0-9]{0,15}')
_PICTURE = re.compile(r'pictures/([0-9a-f]{64})\.webp')


class Rejected(ValueError):
    """Not a valid catalog (or note, link, picture...). `code` is the format's: 'bad_signature',
    'card:bad_uuid'... `detail` says more, for people (which card, what value)."""

    def __init__(self, code: str, detail: str = '') -> None:
        super().__init__(f'{code}: {detail}' if detail else code)
        self.code = code
        self.detail = detail


# --- keys -------------------------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class CatalogKey:
    """A publisher's catalog key (Ed25519): it signs their catalogs, and their DHT pointer. Derived from their
    Nostr key (catalog_key()): nothing more to keep, nor to back up. Its seed isn't shown in repr()."""
    seed: bytes = field(repr=False)
    public_key: bytes = b''

    @property
    def hex(self) -> str:
        return self.public_key.hex()

    def sign(self, data: bytes) -> bytes:
        return Ed25519PrivateKey.from_private_bytes(self.seed).sign(data)

    def libtorrent_secret(self) -> bytes:
        """The private key as libtorrent takes it (dht_put_mutable_item): 64 bytes, the SHA-512 of the seed, its
        first half clamped as Ed25519 does (RFC 8032, 5.1.5)."""
        expanded = bytearray(hashlib.sha512(self.seed).digest())
        expanded[0] &= 248
        expanded[31] &= 127
        expanded[31] |= 64
        return bytes(expanded)


def catalog_key(nostr_secret: bytes) -> CatalogKey:
    """The catalog key of this Nostr key: its seed is HKDF-SHA256 (RFC 5869) of the Nostr secret, with no salt
    (32 zero bytes) and KEY_INFO. The same Nostr key always gives the same catalog key."""
    seed = hkdf_sha256(nostr_secret, KEY_INFO, 32)
    public = Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return CatalogKey(seed=seed, public_key=public)


def hkdf_sha256(key: bytes, info: bytes, length: int, salt: bytes = b'') -> bytes:
    prk = hmac.digest(salt or bytes(32), key, 'sha256')
    out, block = b'', b''
    for counter in range(1, -(-length // 32) + 1):
        block = hmac.digest(prk, block + info + bytes([counter]), 'sha256')
        out += block
    return out[:length]


def link_message(catalog_public: bytes) -> bytes:
    """What the publisher's Nostr key signs to say a catalog key is theirs: SHA-256(LINK_TAG + the key)."""
    return hashlib.sha256(LINK_TAG + catalog_public).digest()


def sign_link(nostr_secret: bytes, catalog_public: bytes, *, aux: bytes | None = None) -> bytes:
    return nostr.schnorr_sign(nostr_secret, link_message(catalog_public), aux=aux)


def ed25519_valid(public: bytes, signature: bytes, data: bytes) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(signature, data)
        return True
    except (InvalidSignature, ValueError):
        return False


# --- the catalog ------------------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class CardEntry:
    """One card in a catalog: its latest version. Its identity is its publisher's key and its uuid."""
    uuid: str
    title: str
    published_name: str             # the publisher's name when this version was published
    published_at: int               # when this version was published (Unix seconds)
    rating: Literal['sfw', 'nsfw']
    spec: str                       # its format: 'chara_card_v2'...
    sha256: str                     # its file's
    size: int
    extension: str                  # 'png', 'json' or 'charx'
    infohash: str                   # its file's torrent (torrents.card_file())
    description: str = ''
    tags: tuple[str, ...] = ()
    language: str | None = None     # two letters (ISO 639-1)
    trackers: tuple[str, ...] = ()
    picture: str | None = None      # its picture's SHA-256: pictures/<sha256>.webp in the catalog

    @property
    def file_name(self) -> str:
        return f'{self.sha256}.{self.extension}'


@dataclass(frozen=True, slots=True)
class Catalog:
    """A catalog, checked: what its catalog.json says, its bytes as signed, and its signatures."""
    publisher_key: str              # the publisher's Nostr public key, 64 hex digits: who they are
    publisher_name: str
    about: str
    catalog_key: str                # 64 hex digits
    seq: int                        # its version: when it was made (Unix seconds), always more than the last's
    cards: tuple[CardEntry, ...]
    json: bytes = field(repr=False)
    signature: bytes = field(repr=False)   # Ed25519, of `json` by the catalog key
    link: bytes = field(repr=False)        # BIP-340, of link_message(catalog key) by the Nostr key

    def signatures_file(self) -> bytes:
        """catalog.sig's contents."""
        return signatures_file(self.signature, self.link)

    def pictures(self) -> frozenset[str]:
        """The SHA-256 of the pictures its cards name."""
        return frozenset(c.picture for c in self.cards if c.picture)

    def card(self, uuid: str) -> CardEntry | None:
        return next((c for c in self.cards if c.uuid == uuid), None)

    @property
    def counts(self) -> tuple[int, int]:
        """(SFW cards, NSFW cards)."""
        nsfw = sum(c.rating == 'nsfw' for c in self.cards)
        return len(self.cards) - nsfw, nsfw

    @property
    def published(self) -> tuple[int, int]:
        """When its newest SFW card and its newest NSFW card were published (0: none)."""
        return (max((c.published_at for c in self.cards if c.rating == 'sfw'), default=0),
                max((c.published_at for c in self.cards if c.rating == 'nsfw'), default=0))

    def languages(self) -> list[tuple[str, int]]:
        """Its cards' languages, with how many cards each: the most first (then by code)."""
        counted = Counter(c.language for c in self.cards if c.language)
        return sorted(counted.items(), key=lambda item: (-item[1], item[0]))

    def tags(self) -> list[tuple[str, int]]:
        """Its cards' tags, with how many cards each: the most used first (then alphabetically)."""
        counted = Counter(t for c in self.cards for t in c.tags)
        return sorted(counted.items(), key=lambda item: (-item[1], item[0]))


def next_seq(previous: int | None = None, *, now: int | None = None) -> int:
    """A new catalog's seq: now, or one more than the last's if that's later (two within a second, a clock
    put back)."""
    now = int(time.time()) if now is None else now
    return max(now, (previous or 0) + 1)


def build_catalog(nostr_secret: bytes, *, name: str, cards: Iterable[CardEntry], seq: int, about: str = '',
                  now: int | None = None, aux: bytes | None = None) -> Catalog:
    """A new catalog of these cards, signed. Text is tidied (Unicode NFC, \\n for line breaks, spaces at the
    ends removed), tags normalized, languages reduced to their two letters; the cards are written the newest
    first. Rejected if what's left breaks a rule (a title too long, too many cards, catalog.json too big...)."""
    key = catalog_key(nostr_secret)
    publisher_key = nostr.public_key(nostr_secret)
    entries = sorted((tidy_entry(c) for c in cards), key=lambda c: (-c.published_at, c.uuid))
    publisher: dict[str, Any] = {'key': publisher_key, 'name': tidy(name).strip()}
    if about := tidy(about).strip():
        publisher['about'] = about
    data = {'format': FORMAT, 'schema': SCHEMA, 'catalog_key': key.hex, 'publisher': publisher, 'seq': seq,
            'cards': [_entry_json(c) for c in entries]}
    text = json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    signatures = signatures_file(key.sign(text), sign_link(nostr_secret, key.public_key, aux=aux))
    return check_catalog(text, signatures, catalog_key=key.hex, publisher_key=publisher_key,
                         now=seq if now is None else now)


def tidy_entry(card: CardEntry) -> CardEntry:
    """A card as build_catalog() writes it: its text tidied, its tags normalized, its language two letters."""
    return CardEntry(
        uuid=card.uuid, title=tidy(card.title).strip(), published_name=tidy(card.published_name).strip(),
        published_at=card.published_at, rating=card.rating, spec=card.spec, sha256=card.sha256, size=card.size,
        extension=card.extension, infohash=card.infohash, description=tidy(card.description).strip(),
        tags=normalize_tags(card.tags), language=language_code(card.language),
        trackers=valid_trackers(card.trackers), picture=card.picture)


def _entry_json(card: CardEntry) -> dict:
    """A card as catalog.json writes it: its fields in this order, the optional ones only if they're set."""
    out: dict[str, Any] = {'uuid': card.uuid, 'title': card.title, 'published_name': card.published_name,
                           'published_at': card.published_at, 'rating': card.rating, 'spec': card.spec,
                           'file': {'sha256': card.sha256, 'size': card.size, 'extension': card.extension},
                           'infohash': card.infohash}
    if card.description:
        out['description'] = card.description
    if card.tags:
        out['tags'] = list(card.tags)
    if card.language:
        out['language'] = card.language
    if card.trackers:
        out['trackers'] = list(card.trackers)
    if card.picture:
        out['picture'] = card.picture
    return out


def signatures_file(signature: bytes, link: bytes) -> bytes:
    return json.dumps({'catalog': signature.hex(), 'link': link.hex()}, separators=(',', ':')).encode('ascii')


# --- checking a catalog (docs/card-catalogs.md, "Checking a catalog") ------------------------------

def check_catalog(catalog_json: bytes, catalog_sig: bytes, *, catalog_key: str | None = None,
                  publisher_key: str | None = None, held_seq: int | None = None, now: int | None = None,
                  blocked: Container[str] = ()) -> Catalog:
    """A catalog received (its two files' bytes), checked in the format's order. `catalog_key`: the key it was
    asked for (the DHT pointer's, the link's); `publisher_key`: the publisher expected (the note's, the
    link's); `held_seq`: the version already held, which it must be newer than. Rejected with the first
    problem found."""
    if len(catalog_json) > MAX_JSON_BYTES or len(catalog_sig) > MAX_SIGNATURES_BYTES:
        raise Rejected('too_large', f'{len(catalog_json)} and {len(catalog_sig)} bytes')
    signature, link = _signatures(catalog_sig)
    data = parse_json(catalog_json)
    if not isinstance(data, dict):
        raise Rejected('malformed', 'not a JSON object')
    if _has_control_character(data):
        raise Rejected('control_character')
    if data.get('format') != FORMAT:
        raise Rejected('not_a_catalog')
    if 'schema' not in data:
        raise Rejected('missing_field:schema')
    if not (_is_int(data['schema']) and data['schema'] == SCHEMA):
        raise Rejected('unsupported_schema', repr(data['schema']))

    key = _field(data, 'catalog_key')
    if not _is_hex(key, 64):
        raise Rejected('bad_catalog_key')
    if catalog_key is not None and key != catalog_key:
        raise Rejected('wrong_catalog_key', key)
    if not ed25519_valid(bytes.fromhex(key), signature, catalog_json):
        raise Rejected('bad_signature')

    publisher = _field(data, 'publisher')
    if not isinstance(publisher, dict):
        raise Rejected('bad_publisher')
    pubkey = _field(publisher, 'key', 'publisher.key')
    if not _is_hex(pubkey, 64):
        raise Rejected('bad_publisher_key')
    if publisher_key is not None and pubkey != publisher_key:
        raise Rejected('wrong_publisher', pubkey)
    if not nostr.schnorr_verify(pubkey, link, link_message(bytes.fromhex(key))):
        raise Rejected('bad_link')
    if pubkey in blocked:
        raise Rejected('blocked')

    seq = _field(data, 'seq')
    if not (_is_int(seq) and 1 <= seq <= MAX_NUMBER):
        raise Rejected('bad_seq', repr(seq))
    now = int(time.time()) if now is None else now
    if seq > now + FUTURE:
        raise Rejected('from_the_future', f'{seq - now} seconds ahead')
    if held_seq is not None and seq <= held_seq:
        raise Rejected('not_newer', f'{seq}, {held_seq} held')

    name = _field(publisher, 'name', 'publisher.name')
    if not isinstance(name, str) or not name.strip():
        raise Rejected('empty:publisher.name')
    if len(name) > MAX_NAME:
        raise Rejected('too_long:publisher.name', f'{len(name)} characters')
    about = publisher.get('about', '')
    if not isinstance(about, str):
        raise Rejected('bad_about')
    if len(about.encode('utf-8')) > MAX_ABOUT_BYTES:
        raise Rejected('too_long:about')

    cards = _field(data, 'cards')
    if not isinstance(cards, list):
        raise Rejected('bad_cards')
    if len(cards) > MAX_CARDS:
        raise Rejected('too_many_cards', str(len(cards)))
    entries: list[CardEntry] = []
    seen: set[str] = set()
    for i, card in enumerate(cards):
        try:
            entry = _read_entry(card, seq)
        except Rejected as e:
            raise Rejected(f'card:{e.code}', f'card {i + 1}' + (f': {e.detail}' if e.detail else '')) from None
        if entry.uuid in seen:
            raise Rejected('card:duplicate_uuid', f'card {i + 1}: {entry.uuid}')
        seen.add(entry.uuid)
        entries.append(entry)
    return Catalog(publisher_key=pubkey, publisher_name=name, about=about, catalog_key=key, seq=seq,
                   cards=tuple(entries), json=catalog_json, signature=signature, link=link)


def _signatures(catalog_sig: bytes) -> tuple[bytes, bytes]:
    """Step 2: catalog.sig, a JSON object with "catalog" and "link", 128 lowercase hex digits each."""
    try:
        data = parse_json(catalog_sig)
    except Rejected:
        data = None
    if not (isinstance(data, dict) and _is_hex(data.get('catalog'), 128) and _is_hex(data.get('link'), 128)):
        raise Rejected('bad_signature_file')
    return bytes.fromhex(data['catalog']), bytes.fromhex(data['link'])


def _read_entry(card: Any, seq: int) -> CardEntry:
    if not isinstance(card, dict):
        raise Rejected('not_an_object')
    for name in CARD_FIELDS:
        if name not in card:
            raise Rejected(f'missing_field:{name}')
    uuid, title, published_name = card['uuid'], card['title'], card['published_name']
    if not (isinstance(uuid, str) and _UUID.fullmatch(uuid)):
        raise Rejected('bad_uuid', repr(uuid))
    if not isinstance(title, str) or not title.strip():
        raise Rejected('empty:title')
    if len(title) > MAX_TITLE:
        raise Rejected('too_long:title', f'{len(title)} characters')
    if not isinstance(published_name, str) or not published_name.strip():
        raise Rejected('empty:published_name')
    if len(published_name) > MAX_NAME:
        raise Rejected('too_long:published_name', f'{len(published_name)} characters')
    published_at = card['published_at']
    if not (_is_int(published_at) and 0 <= published_at <= seq):
        raise Rejected('bad_published_at', repr(published_at))
    if card['rating'] not in RATINGS:
        raise Rejected('bad_rating', repr(card['rating']))
    if not (isinstance(card['spec'], str) and _SPEC.fullmatch(card['spec'])):
        raise Rejected('bad_spec', repr(card['spec']))
    file = card['file']
    if not (isinstance(file, dict) and _is_hex(file.get('sha256'), 64) and _is_int(file.get('size'))
            and file['size'] >= 1 and file.get('extension') in EXTENSIONS):
        raise Rejected('bad_file')
    if file['size'] > MAX_FILE_BYTES:
        raise Rejected('file_too_big', f'{file["size"]} bytes')
    if not _is_hex(card['infohash'], 40):
        raise Rejected('bad_infohash')
    description = card.get('description', '')
    if not isinstance(description, str):
        raise Rejected('bad_description')
    if len(description.encode('utf-8')) > MAX_DESCRIPTION_BYTES:
        raise Rejected('too_long:description')
    tags = card.get('tags', [])
    if not (isinstance(tags, list) and all(isinstance(t, str) for t in tags)):
        raise Rejected('bad_tags')
    language = card.get('language')
    if language is not None and not isinstance(language, str):
        raise Rejected('bad_language')
    trackers = card.get('trackers', [])
    if not (isinstance(trackers, list) and all(isinstance(t, str) for t in trackers)):
        raise Rejected('bad_trackers')
    picture = card.get('picture')
    if picture is not None and not _is_hex(picture, 64):
        raise Rejected('bad_picture')
    return CardEntry(uuid=uuid, title=title, published_name=published_name, published_at=published_at,
                     rating=card['rating'], spec=card['spec'], sha256=file['sha256'], size=file['size'],
                     extension=file['extension'], infohash=card['infohash'], description=description,
                     tags=normalize_tags(tags), language=language_code(language), trackers=valid_trackers(trackers),
                     picture=picture)


def _field(data: dict, name: str, label: str | None = None) -> Any:
    if name not in data:
        raise Rejected(f'missing_field:{label or name}')
    return data[name]


def parse_json(data: bytes) -> Any:
    """JSON, strictly: UTF-8 (without a byte order mark), no key twice in an object, no NaN or Infinity, no
    lone surrogate (written \\ud800). Readers that differ on these could read the same signed bytes
    differently. Rejected 'malformed' otherwise."""
    try:
        value = json.loads(data.decode('utf-8'), object_pairs_hook=_no_duplicates, parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        raise Rejected('malformed', str(e)) from None
    for text in _strings(value):
        try:
            text.encode('utf-8')
        except UnicodeEncodeError:
            raise Rejected('malformed', 'text that isn\'t valid Unicode') from None
    return value


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError('a key appears twice in an object')
    return out


def _no_constant(name: str) -> Any:
    raise ValueError(f'{name} isn\'t JSON')


def _strings(value: Any) -> Iterable[str]:
    """Every string in a parsed JSON value, keys included (without recursion: it can be deep)."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            yield item
        elif isinstance(item, dict):
            yield from item.keys()
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)


def _has_control_character(value: Any) -> bool:
    return any(_CONTROL.search(s) for s in _strings(value))


def _is_int(value: Any) -> bool:
    return type(value) is int


def _is_hex(value: Any, length: int) -> bool:
    return isinstance(value, str) and len(value) == length and _HEX.fullmatch(value) is not None


# --- its files and its torrent ----------------------------------------------------------------------

def catalog_files(catalog: Catalog, pictures: Mapping[str, bytes]) -> dict[str, bytes]:
    """The catalog's files, by their path in its torrent: catalog.json, catalog.sig, and each picture its cards
    name (`pictures`: their contents by SHA-256; ValueError if one is missing or isn't what its name says)."""
    files = {JSON_NAME: catalog.json, SIGNATURES_NAME: catalog.signatures_file()}
    for sha256 in sorted(catalog.pictures()):
        content = pictures.get(sha256)
        if content is None or hashlib.sha256(content).hexdigest() != sha256:
            raise ValueError(f'the picture {sha256} is missing')
        files[f'{PICTURES}/{sha256}.webp'] = content
    check_torrent_files(TORRENT_NAME, ((path, len(content)) for path, content in files.items()))
    return files


def catalog_torrent(files: Mapping[str, bytes]) -> torrents.HybridTorrent:
    """The catalog's torrent (hybrid: BitTorrent v1 and v2), named 'catalog': catalog_files()'s."""
    return torrents.hybrid_torrent(TORRENT_NAME, files)


def check_torrent_files(name: str, files: Iterable[tuple[str, int]]) -> None:
    """A catalog's torrent, from its description alone (before downloading any of it): its name, and its files
    (their paths in it, with '/', and sizes; padding files left out). Rejected unless it's 'catalog', with
    catalog.json and catalog.sig, pictures/<sha256>.webp files, and nothing else, all within the limits."""
    if name != TORRENT_NAME:
        raise Rejected('bad_torrent_name', name)
    sizes: dict[str, int] = {}
    pictures = total = 0
    for path, size in files:
        if path in sizes:
            raise Rejected('unexpected_file', f'{path}, twice')
        sizes[path] = size
        total += size
        if path in (JSON_NAME, SIGNATURES_NAME):
            continue
        if not _PICTURE.fullmatch(path):
            raise Rejected('unexpected_file', path)
        if size > MAX_PICTURE_BYTES:
            raise Rejected('too_big:picture', f'{path}: {size} bytes')
        pictures += 1
    for required in (JSON_NAME, SIGNATURES_NAME):
        if required not in sizes:
            raise Rejected(f'missing_file:{required}')
    if sizes[JSON_NAME] > MAX_JSON_BYTES:
        raise Rejected(f'too_big:{JSON_NAME}', f'{sizes[JSON_NAME]} bytes')
    if sizes[SIGNATURES_NAME] > MAX_SIGNATURES_BYTES:
        raise Rejected(f'too_big:{SIGNATURES_NAME}', f'{sizes[SIGNATURES_NAME]} bytes')
    if pictures > MAX_CARDS:
        raise Rejected('too_many_pictures', str(pictures))
    if total > MAX_CATALOG_BYTES:
        raise Rejected('too_big:catalog', f'{total} bytes')


def check_contents(catalog: Catalog, paths: Iterable[str]) -> None:
    """A catalog against its torrent's files: each picture its cards name must be there (Rejected
    'missing_picture'). Those it doesn't name aren't downloaded."""
    present = {m.group(1) for p in paths if (m := _PICTURE.fullmatch(p))}
    if missing := sorted(catalog.pictures() - present):
        raise Rejected('missing_picture', missing[0])


# --- pictures ---------------------------------------------------------------------------------------

def make_picture(data: bytes) -> bytes:
    """A card's picture for its catalog, from any picture (a PNG card's own, an upload): turned as its camera
    took it, its middle square (apps show cards' pictures square: the rest wouldn't be seen), shrunk to 512
    pixels a side, as WebP of 96 KiB at most (a lower quality, then a smaller size, until it fits). ValueError
    if it isn't a picture Pillow reads."""
    from PIL import Image, ImageOps, UnidentifiedImageError
    try:
        with Image.open(io.BytesIO(data)) as opened:
            image = square(ImageOps.exif_transpose(opened))
            image.thumbnail((MAX_PICTURE_SIDE, MAX_PICTURE_SIDE))
            image = _rgb(image)
            side = MAX_PICTURE_SIDE
            while True:
                for quality in (85, 70, 55, 40):
                    out = io.BytesIO()
                    image.save(out, 'WEBP', quality=quality, method=6)
                    if out.tell() <= MAX_PICTURE_BYTES:
                        return out.getvalue()
                side = side * 3 // 4
                image.thumbnail((side, side))
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError) as e:
        raise ValueError('That file isn\'t a picture this app can read (try PNG, JPEG or WebP).') from e


def square(image: Any) -> Any:
    """A picture's middle square (Pillow's Image): the picture itself if it's one."""
    width, height = image.size
    side = min(width, height)
    if width == height:
        return image
    left, top = (width - side) // 2, (height - side) // 2
    return image.crop((left, top, left + side, top + side))


def check_picture(data: bytes, sha256: str) -> bytes:
    """A picture received in a catalog, checked, then decoded and saved again (as WebP, its first frame,
    without its metadata): what the app shows. Rejected: 'too_big:picture', 'picture_mismatch' (its SHA-256),
    'not_webp', 'picture_too_large' (more than 512 pixels on a side, as its header says, before decoding),
    'bad_picture' (it doesn't decode)."""
    from PIL import Image, UnidentifiedImageError
    if len(data) > MAX_PICTURE_BYTES:
        raise Rejected('too_big:picture', f'{len(data)} bytes')
    if hashlib.sha256(data).hexdigest() != sha256:
        raise Rejected('picture_mismatch')
    if not (data[:4] == b'RIFF' and data[8:12] == b'WEBP'):
        raise Rejected('not_webp')
    try:
        with Image.open(io.BytesIO(data), formats=['WEBP']) as image:
            if max(image.size) > MAX_PICTURE_SIDE:
                raise Rejected('picture_too_large', f'{image.size[0]}×{image.size[1]}')
            image.seek(0)
            image.load()
            out = io.BytesIO()
            _rgb(image).save(out, 'WEBP', quality=90, method=4)
            return out.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError, ValueError) as e:
        if isinstance(e, Rejected):
            raise
        raise Rejected('bad_picture', str(e)) from None


def _rgb(image):
    if image.mode in ('RGB', 'RGBA'):
        return image
    return image.convert('RGBA' if 'A' in image.getbands() or 'transparency' in image.info else 'RGB')


# --- the DHT pointer (BEP 44) ------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class Pointer:
    infohash: str      # the catalog torrent's v1 infohash, 40 hex digits
    seq: int           # the catalog's seq


def pointer_value(infohash: str, seq: int) -> bytes:
    """The pointer's value: the dictionary {"ih": <20 bytes>, "seq": <the catalog's seq>}, bencoded. What's
    given to libtorrent (dht_put_mutable_item), whose Python bindings put it in the DHT as a byte string: the
    item's v is that string (see stored_value()), not the dictionary itself as BEP 46 has it."""
    return torrents.bencode({'ih': bytes.fromhex(infohash), 'seq': seq})


def stored_value(pointer: bytes) -> bytes:
    """The item's v, bencoded, as libtorrent puts it: the pointer's value as a byte string."""
    return b'%d:%s' % (len(pointer), pointer)


def read_pointer(value: Any) -> Pointer:
    """A pointer's value, as received: libtorrent's alert gives the string's bytes (the bencoded dictionary);
    an item put as BEP 46 has it would give the dictionary itself, its keys as bytes: both are read.
    Rejected 'bad_pointer' unless it has "ih" (20 bytes) and "seq" (a whole number from 1); other keys are
    ignored."""
    if isinstance(value, (bytes, bytearray)):
        if len(value) > MAX_POINTER_BYTES:
            raise Rejected('bad_pointer', 'too long')
        try:
            value = bdecode(bytes(value))
        except ValueError as e:
            raise Rejected('bad_pointer', str(e)) from None
    if not isinstance(value, dict):
        raise Rejected('bad_pointer', 'not a dictionary')
    value = {k.decode('utf-8', 'replace') if isinstance(k, bytes) else k: v for k, v in value.items()}
    ih, seq = value.get('ih'), value.get('seq')
    if not (isinstance(ih, (bytes, bytearray)) and len(ih) == 20 and _is_int(seq) and 1 <= seq <= MAX_NUMBER):
        raise Rejected('bad_pointer')
    return Pointer(infohash=bytes(ih).hex(), seq=seq)


def bep44_signed(pointer: bytes, seq: int, salt: str = SALT) -> bytes:
    """What BEP 44 signs for the item holding this pointer's value at BEP 44's `seq` (libtorrent chooses it,
    and signs): for the test vectors, and checking what libtorrent makes."""
    salted = salt.encode('utf-8')
    return b'4:salt%d:%s3:seqi%de1:v%s' % (len(salted), salted, seq, stored_value(pointer))


def bdecode(data: bytes) -> Any:
    """BitTorrent's encoding, read strictly (ValueError otherwise): what bencode() writes."""
    value, end = _bdecode(data, 0, 0)
    if end != len(data):
        raise ValueError('data after the value')
    return value


def _bdecode(data: bytes, i: int, depth: int) -> tuple[Any, int]:
    if depth > 32 or i >= len(data):
        raise ValueError('not bencoded')
    c = data[i:i + 1]
    if c == b'i':
        end = data.index(b'e', i)
        text = data[i + 1:end]
        if not re.fullmatch(rb'0|-?[1-9][0-9]*', text):
            raise ValueError('not a bencoded number')
        return int(text), end + 1
    if c.isdigit():
        colon = data.index(b':', i)
        if not re.fullmatch(rb'0|[1-9][0-9]*', data[i:colon]):
            raise ValueError('not a bencoded length')
        end = colon + 1 + int(data[i:colon])
        if end > len(data):
            raise ValueError('a string past the end')
        return data[colon + 1:end], end
    if c in (b'l', b'd'):
        items, i = [], i + 1
        while data[i:i + 1] != b'e':
            item, i = _bdecode(data, i, depth + 1)
            items.append(item)
        if c == b'l':
            return items, i + 1
        if len(items) % 2 or not all(isinstance(k, bytes) for k in items[::2]):
            raise ValueError('not a bencoded dictionary')
        keys = items[::2]
        if keys != sorted(keys) or len(set(keys)) != len(keys):
            raise ValueError('a dictionary\'s keys out of order')
        return dict(zip(keys, items[1::2])), i + 1
    raise ValueError('not bencoded')


# --- the Nostr note ---------------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class CatalogNote:
    """A publisher's Nostr note, checked: where their catalog is, and what's in it (hints only, until the
    catalog itself is downloaded and checked)."""
    event_id: str
    publisher_key: str
    created_at: int
    publisher_name: str
    about: str
    catalog_key: str
    infohash: str
    seq: int
    sfw: int
    nsfw: int
    languages: tuple[tuple[str, int], ...]   # (code, cards), the most first
    tags: tuple[str, ...]                    # its cards' tags, the most used first
    event: Event
    published_sfw: int = 0                   # when its newest SFW card was published (0: none, or not said)
    published_nsfw: int = 0                  # ... its newest NSFW card


def build_note(nostr_secret: bytes, catalog: Catalog, infohash: str, *, created_at: int | None = None,
               aux: bytes | None = None) -> CatalogNote:
    """The publisher's note for this catalog (whose torrent has this v1 infohash), signed. Sent when the
    catalog changes, and every day while the app runs (each time a new event: a new created_at)."""
    created_at = int(time.time()) if created_at is None else created_at
    sfw, nsfw = catalog.counts
    languages = catalog.languages()[:MAX_NOTE_LANGUAGES]
    tags: list[list[str]] = [
        ['d', SALT], ['t', FORMAT], ['schema', str(SCHEMA)],
        ['alt', f'Character card catalog: {catalog.publisher_name}'], ['publisher', catalog.publisher_name],
        ['catalog', catalog.catalog_key, SALT], ['x', infohash], ['seq', str(catalog.seq)],
        ['cards', str(sfw), str(nsfw)], ['published', *(str(t) for t in catalog.published)],
    ]
    if nsfw and not sfw:
        tags.append(['content-warning', 'nsfw'])
    tags += [['language', code, str(count)] for code, count in languages]
    if languages:
        tags += [['L', LANGUAGE_LABEL]] + [['l', code, LANGUAGE_LABEL] for code, _ in languages]
    tags += [['t', tag] for tag, _ in catalog.tags()[:MAX_NOTE_CARD_TAGS]]
    event = nostr.sign(nostr_secret, kind=KIND_NOTE, tags=tags, content=catalog.about, created_at=created_at,
                       aux=aux)
    return check_note(event, now=created_at)


def check_note(data: Any, *, now: int | None = None, blocked: Container[str] = ()) -> CatalogNote:
    """A note received (an Event, or its parsed JSON), checked in the format's order. Rejected with the first
    problem found."""
    if isinstance(data, Event):
        event = data
    else:
        try:
            event = Event.from_dict(data)
        except Malformed as e:
            raise Rejected('malformed', str(e)) from None
    if event.size() > MAX_NOTE_BYTES or len(event.tags) > MAX_NOTE_TAGS:
        raise Rejected('too_large', f'{event.size()} bytes, {len(event.tags)} tags')
    if event.kind != KIND_NOTE:
        raise Rejected('wrong_kind', str(event.kind))
    if ('t', FORMAT) not in (t[:2] for t in event.tags):
        raise Rejected('not_a_catalog')
    schema = event.tag_values('schema')
    if not schema:
        raise Rejected('missing_tag:schema')
    if len(schema) > 1:
        raise Rejected('duplicate_tag:schema')
    if schema[0][:1] != (str(SCHEMA),):
        raise Rejected('unsupported_schema', ' '.join(schema[0]))
    if any(_CONTROL.search(s) for s in (event.content, *(s for t in event.tags for s in t))):
        raise Rejected('control_character')
    if not event.has_valid_id():
        raise Rejected('id_mismatch')
    if not event.has_valid_signature():
        raise Rejected('bad_signature')
    now = int(time.time()) if now is None else now
    if event.created_at > now + FUTURE:
        raise Rejected('from_the_future', f'{event.created_at - now} seconds ahead')
    if event.pubkey in blocked:
        raise Rejected('blocked')

    one: dict[str, tuple[str, ...]] = {}
    for name in ('d', 'publisher', 'catalog', 'x', 'seq', 'cards'):
        values = event.tag_values(name)
        if not values:
            raise Rejected(f'missing_tag:{name}')
        if len(values) > 1:
            raise Rejected(f'duplicate_tag:{name}')
        one[name] = values[0] + ('', '')   # (missing values read as empty: then refused below)
    if one['d'][0] != SALT:
        raise Rejected('bad_d', one['d'][0])
    name = one['publisher'][0]
    if not name.strip():
        raise Rejected('empty:publisher')
    if len(name) > MAX_NAME:
        raise Rejected('too_long:publisher', f'{len(name)} characters')
    if not _is_hex(one['catalog'][0], 64):
        raise Rejected('bad_catalog_key')
    if one['catalog'][1] != SALT:
        raise Rejected('bad_salt', one['catalog'][1])
    if not _is_hex(one['x'][0], 40):
        raise Rejected('bad_infohash')
    if not (_DECIMAL.fullmatch(one['seq'][0]) and 1 <= int(one['seq'][0]) <= MAX_NUMBER):
        raise Rejected('bad_seq', one['seq'][0])
    if not all(_DECIMAL.fullmatch(v) and int(v) <= MAX_CARDS for v in one['cards'][:2]):
        raise Rejected('bad_cards', ' '.join(one['cards'][:2]))
    if len(event.content.encode('utf-8')) > MAX_ABOUT_BYTES:
        raise Rejected('too_long:about')
    published = event.tag_values('published')  # (optional: a note without it says nothing of when)
    if len(published) > 1:
        raise Rejected('duplicate_tag:published')
    dates = (published[0] + ('', ''))[:2] if published else ('0', '0')
    if not all(_DECIMAL.fullmatch(v) and int(v) <= int(one['seq'][0]) for v in dates):
        raise Rejected('bad_published', ' '.join(dates))

    languages: dict[str, int] = {}
    for value in event.tag_values('language'):
        if len(value) >= 2 and _LANGUAGE.fullmatch(value[0]) and _DECIMAL.fullmatch(value[1]) \
                and value[0] not in languages and len(languages) < MAX_NOTE_LANGUAGES:
            languages[value[0]] = int(value[1])
    tags = normalize_tags((v[0] for v in event.tag_values('t') if v), limit=MAX_NOTE_CARD_TAGS)
    return CatalogNote(
        event_id=event.id, publisher_key=event.pubkey, created_at=event.created_at, publisher_name=name,
        about=event.content, catalog_key=one['catalog'][0], infohash=one['x'][0], seq=int(one['seq'][0]),
        sfw=int(one['cards'][0]), nsfw=int(one['cards'][1]),
        languages=tuple(sorted(languages.items(), key=lambda item: (-item[1], item[0]))), tags=tags, event=event,
        published_sfw=int(dates[0]), published_nsfw=int(dates[1]))


def note_filter(**more: Any) -> dict:
    """The relays' filter for notes: {"kinds": [32003], "#t": ["ai-roleplay-card-catalog"]}, and more (authors...)."""
    return {'kinds': [KIND_NOTE], '#t': [FORMAT], **more}


# --- the catalog's link -----------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class CatalogLink:
    """A publisher's catalog link: BEP 46's magnet link (the catalog key and the salt), with the publisher's
    Nostr key (x.pub, as an npub), the latest catalog's infohash (xt) and their name (dn)."""
    catalog_key: str
    publisher_key: str | None = None
    infohash: str | None = None
    name: str = ''
    salt: str = SALT

    def text(self) -> str:
        out = f'magnet:?xs=urn:btpk:{self.catalog_key}&s={self.salt.encode("utf-8").hex()}'
        if self.infohash:
            out += f'&xt=urn:btih:{self.infohash}'
        if self.publisher_key:
            out += f'&x.pub={nostr.to_npub(self.publisher_key)}'
        if self.name:
            out += f'&dn={quote(self.name, safe="")}'
        return out


def parse_link(text: str) -> CatalogLink:
    """A catalog link, as people paste it (spaces at the ends ignored). Rejected: 'not_a_link' (not a magnet
    link with a catalog key), 'bad_catalog_key', 'bad_salt' (not this format's), 'bad_infohash',
    'bad_publisher_key'. Unknown parameters are ignored."""
    text = text.strip()
    if not text.lower().startswith('magnet:?'):
        raise Rejected('not_a_link')
    params: dict[str, str] = {}
    for name, value in parse_qsl(text[len('magnet:?'):], keep_blank_values=True):
        params.setdefault(name.lower(), value)   # (the first of each)
    xs = params.get('xs', '')
    if not xs.lower().startswith('urn:btpk:'):
        raise Rejected('not_a_link')
    key = xs[len('urn:btpk:'):].lower()
    if not _is_hex(key, 64):
        raise Rejected('bad_catalog_key')
    try:
        salt = bytes.fromhex(params.get('s', '')).decode('utf-8')
    except ValueError:
        salt = None
    if salt != SALT:
        raise Rejected('bad_salt', params.get('s', ''))
    infohash = None
    if 'xt' in params:
        xt = params['xt'].lower()
        infohash = xt[len('urn:btih:'):] if xt.startswith('urn:btih:') else ''
        if not _is_hex(infohash, 40):
            raise Rejected('bad_infohash')
    publisher = None
    if 'x.pub' in params:
        try:
            publisher = nostr.from_bech32(params['x.pub'], 'npub').hex()
        except ValueError:
            raise Rejected('bad_publisher_key') from None
    name = tidy(params.get('dn', '')).strip()[:MAX_NAME]
    if _CONTROL.search(name):
        name = ''
    return CatalogLink(catalog_key=key, publisher_key=publisher, infohash=infohash, name=name)


# --- tidying ----------------------------------------------------------------------------------------

def tidy(text: str) -> str:
    """Unicode NFC, \\n for line breaks."""
    return unicodedata.normalize('NFC', text).replace('\r\n', '\n').replace('\r', '\n')


_APOSTROPHES = frozenset("'\u2019\u02bc`\u00b4")  # (removed: "director's" → "directors")


def normalize_tag(tag: str) -> str:
    """A tag as it's written: letters (of any alphabet, with their accents and marks), digits and single dashes
    between them. Unicode NFC, lowercase, apostrophes removed, each run of other characters (spaces, _, #,
    punctuation...) one `-`, none at the ends: 'Call_of_Duty!' → 'call-of-duty', '#Slice of Life' →
    'slice-of-life'. '' when nothing's left."""
    out: list[str] = []
    gap = False
    for c in unicodedata.normalize('NFC', tag).lower():
        if c in _APOSTROPHES:
            continue
        if unicodedata.category(c)[0] in 'LMN':
            if gap and out:
                out.append('-')
            out.append(c)
            gap = False
        else:
            gap = True
    return ''.join(out)


def tag_key(tag: str) -> str:
    """What tags are matched by (searched, filtered, hidden): the tag normalized, without its dashes, so that
    'call-of-duty' and 'callofduty' are one tag."""
    return normalize_tag(tag).replace('-', '')


def normalize_tags(tags: Iterable[str], *, limit: int = MAX_CARD_TAGS) -> tuple[str, ...]:
    """Card tags, normalized (normalize_tag()); those left empty or too long, the same as one before (by
    tag_key(): 'callofduty' after 'call-of-duty'), the format's marker, and those past the limit, dropped."""
    out: list[str] = []
    keys = {tag_key(FORMAT)}
    for tag in tags:
        tag = normalize_tag(tag)
        key = tag.replace('-', '')
        if 1 <= len(tag) <= MAX_CARD_TAG and key not in keys:
            out.append(tag)
            keys.add(key)
            if len(out) == limit:
                break
    return tuple(out)


def language_code(tag: str | None) -> str | None:
    """A BCP-47 language tag's language, if it's a two-letter one: 'fr-CA' → 'fr'. None otherwise."""
    code = (tag or '').strip().lower().replace('_', '-').split('-')[0]
    return code if _LANGUAGE.fullmatch(code) else None


def valid_trackers(trackers: Iterable[str]) -> tuple[str, ...]:
    """The trackers that are announce URLs (udp, http, https) of 256 bytes at most: the first 5."""
    out: list[str] = []
    for tracker in trackers:
        tracker = tracker.strip()
        if _TRACKER.fullmatch(tracker) and len(tracker.encode('utf-8')) <= MAX_TRACKER_BYTES and tracker not in out:
            out.append(tracker)
            if len(out) == MAX_TRACKERS:
                break
    return tuple(out)
