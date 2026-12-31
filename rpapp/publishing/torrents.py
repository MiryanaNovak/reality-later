"""Torrents made the same way every time, so that the same files always have the same infohash:

- a card file's (docs/card-announcements.md, "The file and its torrent"): BitTorrent v1, one file named
  <sha256>.<extension>, 64 KiB pieces, and nothing else in its info dictionary;
- a publisher's catalog (docs/card-catalogs.md, "The catalog torrent"): hybrid, BitTorrent v1 and v2
  (BEP 52) in one, its files sorted, 16 KiB pieces (hybrid_torrent()).

Pure Python: libtorrent (which seeds and downloads) is given the result, and makes exactly the same (the
test vectors were checked with it, and the tests check it again when it's installed).
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import quote

PIECE_LENGTH = 65536
BLOCK = 16384           # BitTorrent v2's blocks, which its hashes are made of: a catalog's pieces too
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
ZIP_SIGNATURE = b'PK\x03\x04'


@dataclass(frozen=True, slots=True)
class CardFile:
    """A card file, and its torrent."""
    sha256: str
    size: int
    extension: str      # 'png', 'json' or 'charx'
    info: bytes         # the torrent's info dictionary, bencoded
    infohash: str       # its SHA-1: the v1 infohash, 40 lowercase hex digits

    @property
    def name(self) -> str:
        """Its name in the torrent and in the announcement: <sha256>.<extension>."""
        return f'{self.sha256}.{self.extension}'

    def metainfo(self) -> bytes:
        """The .torrent file's contents: just the info dictionary (trackers are in the announcement)."""
        return b'd4:info' + self.info + b'e'


def card_file(content: bytes) -> CardFile:
    sha256 = hashlib.sha256(content).hexdigest()
    extension = extension_of(content)
    info = bencode(info_dictionary(content, f'{sha256}.{extension}'))
    return CardFile(sha256=sha256, size=len(content), extension=extension, info=info,
                    infohash=hashlib.sha1(info).hexdigest())


def extension_of(content: bytes) -> str:
    """What kind of card file it is, from its first bytes (as rpapp/cards.py reads them)."""
    if content.startswith(PNG_SIGNATURE):
        return 'png'
    if content.startswith(ZIP_SIGNATURE):
        return 'charx'
    return 'json'


def info_dictionary(content: bytes, name: str) -> dict:
    pieces = b''.join(hashlib.sha1(content[i:i + PIECE_LENGTH]).digest()
                      for i in range(0, len(content), PIECE_LENGTH))
    return {'length': len(content), 'name': name, 'piece length': PIECE_LENGTH, 'pieces': pieces}


@dataclass(frozen=True, slots=True)
class HybridTorrent:
    """A torrent for BitTorrent v1 and v2 at once (BEP 52's hybrid): a catalog's."""
    info: bytes                       # its info dictionary, bencoded
    piece_layers: dict[bytes, bytes]  # v2's piece layers: each file's hashes of its pieces, by its pieces root
    infohash: str                     # v1: the SHA-1 of `info`, 40 hex digits (what BEP 46 puts in the DHT)
    infohash_v2: str                  # v2: its SHA-256, 64 hex digits

    def metainfo(self) -> bytes:
        """The .torrent file's contents: the info dictionary, and v2's piece layers (nothing else: no
        creation date, no trackers)."""
        return b'd4:info' + self.info + b'12:piece layers' + bencode(self.piece_layers) + b'e'


def hybrid_torrent(name: str, files: Mapping[str, bytes]) -> HybridTorrent:
    """A hybrid torrent of these files (their paths in the torrent, with '/', to their contents), in a folder
    named `name`, as libtorrent makes it (create_torrent, 16 KiB pieces, no flags):

    - the files in order of their paths, compared folder by folder, byte by byte in UTF-8 (the order of v2's
      file tree), each followed by a padding file up to the next piece (BEP 47), the last one too;
    - v2: each file's pieces root, the root of a binary Merkle tree of the SHA-256 of its 16 KiB blocks,
      completed with zeros (32 bytes) up to a power of two; its piece layer, its blocks' hashes, if it has
      more than one block (the pieces are the blocks);
    - v1: the SHA-1 of each 16 KiB piece of the files end to end, padding included (zeros).

    No empty file (ValueError): none is needed, and their rules differ."""
    tree: dict = {}
    listed: list[dict] = []
    layers: dict[bytes, bytes] = {}
    pieces = bytearray()
    for path in sorted(files, key=lambda p: [c.encode('utf-8') for c in p.split('/')]):
        content = files[path]
        if not content:
            raise ValueError(f'{path}: an empty file')
        parts = path.split('/')
        if any(not c or c in ('.', '..') for c in parts):
            raise ValueError(f'{path}: not a path in a torrent')
        blocks = [hashlib.sha256(content[i:i + BLOCK]).digest() for i in range(0, len(content), BLOCK)]
        root = merkle_root(blocks)
        folder = tree
        for part in parts[:-1]:
            folder = folder.setdefault(part, {})
        folder[parts[-1]] = {'': {'length': len(content), 'pieces root': root}}
        if len(blocks) > 1:
            layers[root] = b''.join(blocks)
        padding = -len(content) % BLOCK
        listed.append({'length': len(content), 'path': parts})
        if padding:
            listed.append({'attr': 'p', 'length': padding, 'path': ['.pad', str(padding)]})
        for i in range(0, len(content), BLOCK):
            piece = content[i:i + BLOCK]
            pieces += hashlib.sha1(piece + bytes(BLOCK - len(piece))).digest()
    info = bencode({'file tree': tree, 'files': listed, 'meta version': 2, 'name': name, 'piece length': BLOCK,
                    'pieces': bytes(pieces)})
    return HybridTorrent(info=info, piece_layers=layers, infohash=hashlib.sha1(info).hexdigest(),
                         infohash_v2=hashlib.sha256(info).hexdigest())


def merkle_root(leaves: list[bytes]) -> bytes:
    """The root of a binary Merkle tree of SHA-256 hashes, its leaves completed with zeros up to a power of
    two (BEP 52)."""
    count = 1
    while count < len(leaves):
        count *= 2
    layer = list(leaves) + [bytes(32)] * (count - len(leaves))
    while len(layer) > 1:
        layer = [hashlib.sha256(layer[i] + layer[i + 1]).digest() for i in range(0, len(layer), 2)]
    return layer[0]


def magnet(infohash: str, name: str, trackers=()) -> str:
    """A magnet link, for any BitTorrent program."""
    return f'magnet:?xt=urn:btih:{infohash}&dn={quote(name, safe="")}' + \
        ''.join(f'&tr={quote(t, safe="")}' for t in trackers)


def bencode(value) -> bytes:
    """BitTorrent's encoding: whole numbers, strings (UTF-8) and bytes, lists, and dictionaries (their keys
    sorted, as bytes)."""
    if isinstance(value, bool):
        raise TypeError('bencode: no booleans')
    if isinstance(value, int):
        return b'i%de' % value
    if isinstance(value, str):
        value = value.encode('utf-8')
    if isinstance(value, bytes):
        return b'%d:%s' % (len(value), value)
    if isinstance(value, (list, tuple)):
        return b'l' + b''.join(bencode(v) for v in value) + b'e'
    if isinstance(value, dict):
        items = sorted((k.encode('utf-8') if isinstance(k, str) else k, v) for k, v in value.items())
        return b'd' + b''.join(bencode(k) + bencode(v) for k, v in items) + b'e'
    raise TypeError(f'bencode: can\'t encode {type(value).__name__}')
