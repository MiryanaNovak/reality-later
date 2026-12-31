"""Card sharing, without the network: a card file's torrent (docs/card-announcements.md, "The file and its
torrent", which docs/card-catalogs.md keeps), Nostr's basics, and the publisher's key."""
import base64
import json
import os
import stat
from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip('coincurve', reason='coincurve (sharing cards) is installed for Python 3.13 and earlier')

from rpapp import publishing  # noqa: E402
from rpapp.publishing import identity, nostr, torrents  # noqa: E402

VECTORS = json.loads((Path(__file__).parent / 'card_announcements.json').read_text(encoding='utf-8'))
FILE = base64.b64decode(VECTORS['file']['base64'])
KEY1 = bytes.fromhex(VECTORS['keys']['publisher_1']['secret'])
KEY2 = bytes.fromhex(VECTORS['keys']['publisher_2']['secret'])


def test_the_file_and_its_torrent():
    card = torrents.card_file(FILE)
    assert (card.sha256, card.size, card.extension, card.name) == \
        (VECTORS['file']['sha256'], VECTORS['file']['size'], 'png', VECTORS['file']['name'])
    assert card.info.hex() == VECTORS['torrent']['info_bencoded_hex']
    assert card.infohash == VECTORS['torrent']['infohash']
    assert card.metainfo() == b'd4:info' + card.info + b'e'
    assert torrents.magnet(card.infohash, card.name, ['udp://tracker.opentrackr.org:1337/announce']) == (
        f'magnet:?xt=urn:btih:{card.infohash}&dn={card.name}'
        '&tr=udp%3A%2F%2Ftracker.opentrackr.org%3A1337%2Fannounce')  # (as in the document)
    assert torrents.extension_of(b'PK\x03\x04...') == 'charx' and torrents.extension_of(b'{"spec": ""}') == 'json'
    big = torrents.card_file(os.urandom(3 * torrents.PIECE_LENGTH + 5))
    assert len(torrents.info_dictionary(b'x' * (3 * torrents.PIECE_LENGTH + 5), 'n')['pieces']) == 4 * 20
    assert len(big.infohash) == 40


def test_events_and_a_pubkey_off_the_curve():
    event = nostr.Event.from_dict(VECTORS['valid'][0]['event'])
    assert event.has_valid_id() and event.has_valid_signature()
    off = replace(event, pubkey='f' * 64)  # (not the x of any point: no key at all)
    off = replace(off, id=off.computed_id())
    assert not off.has_valid_signature()
    with pytest.raises(nostr.Malformed):
        nostr.Event.from_json('{not json')


# --- Nostr's keys -----------------------------------------------------------------------------------

def test_npub_and_nsec_as_nip19_writes_them():
    npub = 'npub10elfcs4fr0l0r8af98jlmgdh9c8tcxjvz9qkw038js35mp4dma8qzvjptg'
    nsec = 'nsec1vl029mgpspedva04g90vltkh6fvh240zqtv9k0t9af8935ke9laqsnlfe5'
    assert nostr.from_bech32(npub, 'npub').hex() == '7e7e9c42a91bfef19fa929e5fda1b72e0ebc1a4c1141673e2794234d86addf4e'
    assert nostr.from_bech32(nsec, 'nsec').hex() == '67dea2ed018072d675f5415ecfaed7d2597555e202d85b3d65ea4e58d2d92ffa'
    assert nostr.to_npub('7e7e9c42a91bfef19fa929e5fda1b72e0ebc1a4c1141673e2794234d86addf4e') == npub
    assert nostr.to_nsec(bytes.fromhex('67dea2ed018072d675f5415ecfaed7d2597555e202d85b3d65ea4e58d2d92ffa')) == nsec
    assert nostr.from_bech32(nsec.upper(), 'nsec') == nostr.from_bech32(nsec, 'nsec')  # (all capitals: fine)
    for bad, why in ((nsec[:-1] + ('q' if nsec[-1] != 'q' else 'p'), 'checksum'), (npub, 'not an nsec'),
                     (nsec[:10] + nsec[10:].upper(), 'mixed case'), ('nsec1b', 'not bech32')):
        with pytest.raises(ValueError, match=why):
            nostr.from_bech32(bad, 'nsec')


def test_new_keys():
    secret = nostr.new_secret()
    assert len(secret) == 32 and nostr.is_valid_secret(secret) and len(nostr.public_key(secret)) == 64
    assert not nostr.is_valid_secret(bytes(32)) and not nostr.is_valid_secret(b'\xff' * 32)


# --- the publisher's key, in its file ---------------------------------------------------------------

def test_the_key_file(tmp_path):
    path = identity.key_path(tmp_path)
    assert path == tmp_path / 'certificates' / 'nostr-key.txt' and identity.load_identity(path) is None
    me = identity.create_identity(path)
    assert path.read_text(encoding='utf-8') == me.nsec() + '\n' and me.nsec().startswith('nsec1')
    if os.name != 'nt':  # (Windows: the folder's permissions, your account's)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert identity.load_identity(path) == me and me.npub.startswith('npub1')
    assert me.nsec() not in repr(me) and me.secret.hex() not in repr(me)  # (never printed by accident)
    with pytest.raises(identity.IdentityError, match='already'):
        identity.create_identity(path)
    assert list(path.parent.iterdir()) == [path]  # (no temporary file left)


def test_importing_a_key(tmp_path):
    path = tmp_path / 'nostr-key.txt'
    nsec = 'nsec1vl029mgpspedva04g90vltkh6fvh240zqtv9k0t9af8935ke9laqsnlfe5'
    me = identity.import_identity(path, f'  {nsec}\n')
    assert me.secret.hex() == '67dea2ed018072d675f5415ecfaed7d2597555e202d85b3d65ea4e58d2d92ffa'
    assert identity.import_identity(path, me.secret.hex()) == me  # (the same one again: nothing changes)
    other = KEY2.hex()
    with pytest.raises(identity.IdentityError, match='already have'):
        identity.import_identity(path, other)
    assert identity.import_identity(path, other, replace=True).secret == KEY2
    kept = [p for p in tmp_path.iterdir() if p.name.startswith('nostr-key.replaced-')]
    assert len(kept) == 1 and identity.load_identity(kept[0]) == me  # (the old one, beside it)
    for bad, why in (('npub10elfcs4fr0l0r8af98jlmgdh9c8tcxjvz9qkw038js35mp4dma8qzvjptg', 'public key'),
                     ('hello', 'nsec1'), ('0' * 64, 'valid'), ('z' * 64, 'valid'), (nsec[:-1] + 'q', 'valid')):
        with pytest.raises(identity.IdentityError, match=why):
            identity.import_identity(tmp_path / 'other.txt', bad)


def test_a_damaged_key_file(tmp_path):
    path = tmp_path / 'nostr-key.txt'
    path.write_text('nsec1 lost half of it\n', encoding='utf-8')
    with pytest.raises(identity.IdentityError, match='backup'):
        identity.load_identity(path)
    with pytest.raises(identity.IdentityError, match='already have'):  # (not over it, unless asked)
        identity.import_identity(path, KEY2.hex())
    assert identity.import_identity(path, KEY2.hex(), replace=True).secret == KEY2  # (its backup, restored)
    [kept] = [p for p in tmp_path.iterdir() if p.name.startswith('nostr-key.replaced-')]
    assert kept.read_text(encoding='utf-8') == 'nsec1 lost half of it\n'  # (set aside, not lost)


def test_a_new_key_instead(tmp_path):
    path = tmp_path / 'nostr-key.txt'
    first = identity.create_identity(path)
    second = identity.create_identity(path, replace=True)
    third = identity.create_identity(path, replace=True)  # (within the same second: two kept)
    assert identity.load_identity(path) == third and len({first, second, third}) == 3
    kept = sorted(p for p in tmp_path.iterdir() if p.name.startswith('nostr-key.replaced-'))
    assert {identity.load_identity(p) for p in kept} == {first, second}


def test_runtime_problem():
    assert publishing.runtime_problem() == ''
