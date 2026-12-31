"""Sharing character cards without a central server: each publisher's catalog of their cards, shared by
BitTorrent and kept current through a signed pointer in its DHT, announced on Nostr by one note per publisher;
the card files by BitTorrent. The format is docs/card-catalogs.md; this package follows it.

Its modules:

    nostr.py          Nostr's basics: events, their id and signature, keys written as npub/nsec
    torrents.py       torrents made the same way every time: a card file's (v1), a catalog's (hybrid v1 and v2)
    catalog_format.py the format: the catalog key, building and checking catalogs, their notes, pointers, links
                      and pictures
    identity.py       the publisher's key, in a file of its own
    store.py          what this computer knows (SQLite): publishers' notes, the catalogs it holds and their cards,
                      who it follows, what it downloaded, its relays, who it blocked
    relay.py          talking to one Nostr relay: asking for events, sending ours
    seeder.py         BitTorrent (libtorrent): sharing catalogs and card files, downloading them (checked), and
                      the DHT's signed items
    sharing.py        all of it for the app: notes from the relays, following, getting catalogs and keeping them
                      current, sharing them in turn, downloading cards, publishing this computer's catalog
    moving.py         once, from the per-card announcements of earlier versions (docs/card-announcements.md)
    selfcheck.py      `check-sharing`: all of it, between two copies of the service on this computer

It needs coincurve (secp256k1's signatures): packages exist for Python 3.13 and earlier. Without it, the
app works as before, and runtime_problem() says why sharing can't. Getting catalogs, publishing and downloading
need libtorrent too (seeder.torrent_problem()); listing publishers from their notes doesn't.
"""
from __future__ import annotations

import sys


def runtime_problem() -> str:
    """Why cards can't be shared on this computer ('' if they can): a missing library."""
    try:
        import coincurve  # noqa: F401
    except Exception as e:  # (ImportError, or a library that fails to load)
        return missing_library(e)
    return ''


def missing_library(e: Exception) -> str:
    """A library that didn't load, said in the middle of a sentence: on Python 3.14 and later, there are none of
    them for it yet (see pyproject.toml); otherwise it's missing, or broken (a packaged program without it)."""
    if sys.version_info >= (3, 14):
        return f'it needs Python 3.13 or earlier, for now: a library it needs isn\'t made for this one yet ({e})'
    return f'a library it needs is missing ({e})'


def sentence(text: str) -> str:
    """'a library it needs is missing (...)' → 'A library it needs is missing (...).'"""
    return text[:1].upper() + text[1:].rstrip('.') + '.' if text else ''
