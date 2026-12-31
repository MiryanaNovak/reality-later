"""Try Nostr relays for card sharing: what each one says about itself, whether it keeps catalog notes
(docs/card-catalogs.md: addressable events, kind 32003), how it answers, and what Reality Later reads there.

    python tools/try_relays.py                  the usual free public relays (CANDIDATES)
    python tools/try_relays.py wss://relay...   these
    python tools/try_relays.py --write ...      and publish test notes to each, then delete them

Read-only by default: it only asks. With --write, it also publishes a test note (kind 32003, addressable), with
a key made for the test and thrown away, tagged reality-later-relay-test (not a catalog note: Reality Later never
shows it), checks the relay kept it, publishes a newer one at the same address and checks the relay kept only
that one (as addressable events must be), deletes it (NIP-09), and checks the relay did. Then the same with a
note marked as all-NSFW catalogs' are (a NIP-36 content-warning), with another key: some relays filter adult
content, and refuse it, or drop it, or block the key. The test notes say they're tests, and nothing more;
they're public meanwhile, and relays that don't honor deletions keep them.

Needs Python 3.13 (coincurve) and the app's packages. The relays see your address, as with any client.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rpapp.publishing import catalog_format as cf  # noqa: E402
from rpapp.publishing import nostr  # noqa: E402
from rpapp.publishing.catalog_format import Rejected  # noqa: E402
from rpapp.publishing.relay import Relay, RelayError  # noqa: E402
from rpapp.publishing.store import normalize_relay_url  # noqa: E402

# Free general relays, from https://d-central.tech/nostr-relay-directory/ (July 2026)
CANDIDATES = [
    'wss://relay.damus.io',
    'wss://nos.lol',
    'wss://relay.primal.net',
    'wss://offchain.pub',
    'wss://relay.nostr.net',
    'wss://nostr.oxtr.dev',
    'wss://nostr-pub.wellorder.net',
    'wss://nostrue.com',
    'wss://nostr.mom',
]
TEST_TAG = 'reality-later-relay-test'
TIMEOUT = 15


async def info(url: str) -> dict | str:
    """NIP-11: what the relay says about itself (its http(s) address, asked for application/nostr+json)."""
    address = 'http' + url[2:]  # (ws → http, wss → https)
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True,
                                     headers={'User-Agent': 'Reality Later'}) as http:
            answer = await http.get(address, headers={'Accept': 'application/nostr+json'})
        data = answer.json()
        return data if isinstance(data, dict) else 'not a description'
    except (httpx.HTTPError, ValueError) as e:
        return f'none ({type(e).__name__})'


async def try_relay(url: str, *, write: bool) -> dict:
    report: dict = {'url': url, 'step': 'connecting'}
    report['info'] = await info(url)
    started = time.monotonic()
    try:
        async with Relay(url, timeout=TIMEOUT) as relay:
            report['connect'] = f'{time.monotonic() - started:.1f} s'
            report['step'] = 'asking for addressable events'
            started = time.monotonic()
            some = await relay.query([{'kinds': [cf.KIND_NOTE], 'limit': 100}], max_events=1000)
            report['addressable'] = len(some)
            report['answer'] = f'{time.monotonic() - started:.1f} s'
            report['step'] = 'asking for catalog notes'
            notes = await relay.query([cf.note_filter(limit=500)], max_events=1000)
            read = 0
            for data in notes:
                try:
                    cf.check_note(data)
                    read += 1
                except Rejected:
                    pass
            report['notes'] = f'{len(notes)}, {read} of them read by Reality Later'
            dates = sorted(e['created_at'] for e in some if type(e.get('created_at')) is int)
            if dates:
                report['newest'], report['oldest'] = _date(dates[-1]), _date(dates[0])
            if write:
                report.update(await write_test(relay, report))
                report.update({f'nsfw_{k}': v for k, v in (await write_test(relay, report, nsfw=True)).items()})
            report['notices'] = relay.notices[:3]
    except RelayError as e:
        report['error'] = f'{e} (while {report["step"]})'
    return report


async def write_test(relay: Relay, report: dict, *, nsfw: bool = False) -> dict:
    """Publish a test note with a key made for it, check it's kept, replace it with a newer one at the same address
    (kind, key, d tag), check only that one is kept, delete it, check it's gone. `nsfw`: marked as an all-NSFW
    catalog's note is (a NIP-36 content-warning: docs/card-catalogs.md)."""
    secret = nostr.new_secret()
    now = int(time.time())
    tags = [['d', TEST_TAG], ['t', TEST_TAG], ['alt', 'A relay test, deleted right after']]
    if nsfw:
        tags.append(['content-warning', 'nsfw'])

    def note(at: int, text: str) -> nostr.Event:
        return nostr.sign(secret, kind=cf.KIND_NOTE, created_at=at, tags=tags,
                          content=f'A test of this relay by Reality Later (card sharing), {text}: deleted right after.')
    first, second = note(now, 'first'), note(now + 1, 'second')
    out: dict = {}
    report['step'] = 'publishing the NSFW-marked test note' if nsfw else 'publishing the test note'
    accepted, said = await relay.publish(first)
    out['write'] = 'accepted' if accepted else f'refused ({said or "no reason given"})'
    if not accepted:
        return out
    await asyncio.sleep(1)
    report['step'] = 'looking for the test note'
    out['kept'] = 'yes' if await relay.query([{'ids': [first.id]}]) else 'no (not found right after)'
    report['step'] = 'replacing the test note'
    accepted, said = await relay.publish(second)
    if accepted:
        await asyncio.sleep(1)
        there = {e.get('id') for e in await relay.query([{'kinds': [cf.KIND_NOTE], 'authors': [first.pubkey]}])}
        out['replaced'] = 'yes: only the newer one kept' if there == {second.id} else \
            f'no: {len(there)} kept ({"both" if there == {first.id, second.id} else "not the newer one"})'
    else:
        out['replaced'] = f'the newer one refused ({said or "no reason given"})'
    address = f'{cf.KIND_NOTE}:{first.pubkey}:{TEST_TAG}'
    deletion = nostr.sign(secret, kind=5, created_at=now + 2, content='Relay test over.',
                          tags=[['e', first.id], ['e', second.id], ['a', address], ['k', str(cf.KIND_NOTE)]])
    report['step'] = 'deleting the test notes'
    accepted, said = await relay.publish(deletion)
    if not accepted:
        out['deletion'] = f'refused ({said or "no reason given"})'
        return out
    await asyncio.sleep(2)
    out['deletion'] = 'honored: deleted' if not await relay.query([{'ids': [first.id, second.id]}]) \
        else 'kept the deletion, but not deleted (yet)'
    return out


def _date(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime('%Y-%m-%d')


def show(report: dict) -> None:
    print(f'\n== {report["url"]}')
    about = report['info']
    if isinstance(about, dict):
        limits = about.get('limitation') or {}
        software = f'{about.get("software") or "?"} {about.get("version") or ""}'.strip()
        print(f'  says it is:   {about.get("name") or "?"} ({software})')
        nips = about.get('supported_nips') or []
        print(f'  supports:     NIP-09 (deletions) {"yes" if 9 in nips else "not said"}, '
              f'NIP-33/01 (addressable events) {"yes" if 33 in nips or 1 in nips else "not said"}')
        rules = [f'{k}={limits[k]}' for k in ('auth_required', 'payment_required', 'restricted_writes', 'max_limit',
                                               'max_message_length', 'max_content_length', 'created_at_lower_limit',
                                               'created_at_upper_limit') if k in limits]
        print(f'  its limits:   {", ".join(rules) or "not said"}')
        if about.get('description'):
            print(f'  describes it: {" ".join(str(about["description"]).split())[:300]}')
        for key, label in (('tags', 'tags'), ('relay_countries', 'countries'), ('language_tags', 'languages')):
            if isinstance(about.get(key), list) and about[key]:  # (NIP-11's: tags such as "sfw-only"...)
                print(f'  {label + ":":13} {", ".join(map(str, about[key]))}')
        if 'sfw-only' in (about.get('tags') or []):
            print('  NOTE:         it says it\'s SFW only: adult cards don\'t belong there')
        for key in ('posting_policy', 'terms_of_service'):
            if about.get(key):
                print(f'  {key.replace("_", " ")}: {about[key]}')
    else:
        print(f'  says it is:   {about}')
    if 'error' in report:
        print(f'  CAN\'T USE:    {report["error"]}')
        return
    print(f'  connects in:  {report["connect"]}; answers in {report["answer"]}')
    print(f'  kind {cf.KIND_NOTE}:   {report["addressable"]} (of the 100 newest asked)'
          + (f', from {report["oldest"]} to {report["newest"]}' if 'newest' in report else ''))
    print(f'  notes:        {report["notes"]}')
    for key, label in (('write', 'publishing'), ('kept', 'kept it'), ('replaced', 'replaced'),
                       ('deletion', 'deletion'), ('nsfw_write', 'NSFW-marked'), ('nsfw_kept', 'kept it'),
                       ('nsfw_replaced', 'replaced'), ('nsfw_deletion', 'deletion')):
        if key in report:
            print(f'  {label + ":":13} {report[key]}')
    for notice in report['notices']:
        print(f'  it said:      {notice}')


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('relays', nargs='*', help='relays to try (default: the usual free public ones)')
    parser.add_argument('--write', action='store_true',
                        help='also publish test notes (one of them marked NSFW), then delete them')
    args = parser.parse_args()
    urls = []
    for url in args.relays or CANDIDATES:
        try:
            urls.append(normalize_relay_url(url))
        except ValueError as e:
            print(e)
    print(f'Trying {len(urls)} relays{" (with test notes, one marked NSFW)" if args.write else ""}...')
    reports = await asyncio.gather(*(try_relay(u, write=args.write) for u in urls))
    for report in reports:
        show(report)

    print('\n== In short')
    for r in reports:
        if 'error' in r:
            verdict = f'can\'t use: {r["error"]}'
        else:
            verdict = f'{r["notes"]} notes' + (f', write {r["write"]}' if 'write' in r else '') + \
                (f', replaced: {r["replaced"]}' if 'replaced' in r else '') + \
                (f'; NSFW-marked: {r["nsfw_write"]}' if 'nsfw_write' in r else '') + \
                (f', kept: {r["nsfw_kept"]}' if 'nsfw_kept' in r else '')
        print(f'  {r["url"]:40} {verdict}')


if __name__ == '__main__':
    asyncio.run(main())
