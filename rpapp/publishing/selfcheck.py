"""`reality-later check-sharing`: whether card sharing works on this computer. The packaged programs' smoke
test runs it (packaging/smoke_test.py): their libraries must be there, and work, which importing them
doesn't prove (a library built without what it needs on this system fails only when used).

It does what publishing, following and adding a card do, between two copies of the sharing service on this
computer only: a card is published (its catalog made and signed, shared by BitTorrent, its note sent to a
relay); the other copy reads the note back from the relay, downloads the catalog by BitTorrent and checks it,
then downloads the card, checks it (its SHA-256, its torrent's infohash) and adds it. In a temporary folder,
with a relay of its own on 127.0.0.1 and BitTorrent on 127.0.0.1 only (no DHT, no trackers, no router):
nothing of yours is used or changed, and nothing leaves this computer.
"""
from __future__ import annotations

import asyncio
import json
import tempfile
import time
import uuid
from collections.abc import Callable
from pathlib import Path

Report = Callable[[bool, str], None]  # (whether it worked, what)
TIMEOUT = 60.0  # seconds, for the whole of it


def run(report: Report | None = None) -> bool:
    """The check, from the terminal: each step said as it's done. Whether it all worked."""
    report = report or _print
    try:
        return asyncio.run(asyncio.wait_for(check(report), TIMEOUT))
    except TimeoutError:
        report(False, f'it took more than {TIMEOUT:.0f} seconds')
        return False


async def check(report: Report) -> bool:
    from . import runtime_problem
    from .seeder import torrent_problem
    for problem, what in ((runtime_problem(), 'signing (coincurve) and relays (websockets)'),
                          (torrent_problem(), 'BitTorrent (libtorrent)')):
        report(not problem, f'its libraries load: {what}' + (f': {problem}' if problem else ''))
        if problem:
            return False

    from ..cards import card_data, card_png
    from ..characters import new_character
    from .sharing import PublicationDraft, Sharing

    with tempfile.TemporaryDirectory(prefix='reality-later-check-') as folder:
        async with _LocalRelay() as relay:
            publisher = Sharing(Path(folder) / 'publisher', default_relays=[relay.url], session=_session())
            downloader = None
            try:
                publisher.create_identity()
                publisher.session.start()
                character = new_character('Checking')
                character.scenario = f'A card made to check sharing, {time.time()}.'
                content = card_png(card_data(character), None, initials='CH')
                draft = PublicationDraft(publisher_name='Check', card_name='Checking sharing')
                published = await publisher.publish(draft, content, card_uuid=str(uuid.uuid4()), new_catalog=True)
                sent = await _note_sent(publisher)
                report(sent, 'a card is published: its catalog made and signed, its note sent to a relay')
                if not sent:
                    return False

                downloader = Sharing(Path(folder) / 'downloader', default_relays=[relay.url],
                                     session=_session(peer=publisher.session.port))
                downloader.find_timeout = downloader.stall_timeout = 20
                await downloader.refresh_notes()
                note = downloader.store.note(publisher.own_key())
                read = note is not None and note.seq == published.catalog.seq
                report(read, 'its note is read back from the relay, and its signature checked')
                if not read:
                    return False

                got = await downloader.get_catalog(publisher.own_key())
                await got.task
                listed = got.stage == 'ready' and downloader.store.card(publisher.own_key(), published.entry.uuid)
                report(bool(listed), 'its catalog is downloaded by BitTorrent, and checked' +
                       ('' if listed else f' ({got.error or got.note or got.stage})'))
                if not listed:
                    return False
                added: list[bytes] = []

                def importer(file_name: str, data: bytes, languages: tuple[str, ...],
                             replace: str = '') -> tuple[str, str, str]:
                    added.append(data)
                    return 'checking', 'added', ''
                downloader.importer = importer
                downloader.share_downloads = False
                fetch = downloader.download(publisher.own_key(), published.entry.uuid)
                await fetch.task
                done = fetch.stage == 'done' and added == [content]
                report(done, 'its card is downloaded by BitTorrent, checked and added' +
                       ('' if done else f' ({fetch.error or fetch.stage})'))
                return done
            finally:
                for sharing in (downloader, publisher):
                    if sharing is not None:
                        await sharing.close()


async def _note_sent(publisher, seconds: float = 20.0) -> bool:
    """Whether the publisher's note reached the relay (it's sent in the background)."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        note = publisher.store.note(publisher.own_key())
        if note is not None and any(d.state == 'accepted' for d in publisher.store.deliveries(note.event_id)):
            return True
        await asyncio.sleep(0.05)
    return False


def _session(*, peer: int | None = None):
    """BitTorrent on 127.0.0.1 only: no DHT, no local discovery, no router, no trackers; TCP (on one computer,
    uTP can wait for libtorrent's timeouts)."""
    from .seeder import TorrentSession
    s = TorrentSession(listen='127.0.0.1:0', dht=False, local_discovery=False, port_mapping=False, trackers=(),
                       peers=(('127.0.0.1', peer),) if peer else ())
    s.find_timeout = s.stall_timeout = 20
    s.settings.update(enable_outgoing_utp=False, enable_incoming_utp=False)
    return s


class _LocalRelay:
    """The least of a Nostr relay (NIP-01), on 127.0.0.1: keeps the events it's sent, gives back those asked for."""

    def __init__(self) -> None:
        self.events: dict[str, dict] = {}
        self.url = ''
        self._server = None

    async def __aenter__(self) -> _LocalRelay:
        from websockets.asyncio.server import serve
        self._server = await serve(self._serve, '127.0.0.1', 0)
        self.url = f'ws://127.0.0.1:{self._server.sockets[0].getsockname()[1]}'
        return self

    async def __aexit__(self, *_) -> None:
        self._server.close()
        await self._server.wait_closed()

    async def _serve(self, ws) -> None:
        async for text in ws:
            message = json.loads(text)
            if message[0] == 'EVENT':
                event = message[1]
                self.events[event['id']] = event
                await ws.send(json.dumps(['OK', event['id'], True, '']))
            elif message[0] == 'REQ':
                for event in self.events.values():
                    if any(_matches(event, f) for f in message[2:]):
                        await ws.send(json.dumps(['EVENT', message[1], event]))
                await ws.send(json.dumps(['EOSE', message[1]]))


def _matches(event: dict, flt: dict) -> bool:
    """NIP-01's filters: ids, authors, kinds and tags (#t...)."""
    for key, field in (('ids', 'id'), ('authors', 'pubkey'), ('kinds', 'kind')):
        if key in flt and event.get(field) not in flt[key]:
            return False
    return all(any(len(t) > 1 and t[0] == key[1] and t[1] in values for t in event.get('tags', []))
               for key, values in flt.items() if key.startswith('#') and len(key) == 2)


def _print(ok: bool, what: str) -> None:
    print(f'{"ok" if ok else "FAILED"}: {what}', flush=True)
