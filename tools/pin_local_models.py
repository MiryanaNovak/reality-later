"""Record the exact versions and files of the local models and of llama.cpp (rpapp/local_models.json).

    python tools/pin_local_models.py                  llama.cpp's latest release, every model's latest version
    python tools/pin_local_models.py --release b7123  that release of llama.cpp
    python tools/pin_local_models.py --install        and install them for the app, and try them: a summary
    python tools/pin_local_models.py --install --vulkan   tried on a graphics card (llama.cpp's Vulkan build;
                                                      --card "its name": that one, else the first)
    python tools/pin_local_models.py --builds         the builds of llama.cpp the file lists but hasn't recorded,
                                                      of its release (a platform added): the rest as it is

    python tools/pin_local_models.py --list           the models the app offers, and the others it could (MODELS)
    python tools/pin_local_models.py --add qwen3.5-4b-q8_0 qwen3-4b-instruct-2507-q6_k --install
                                                      those added to the app, pinned (llama.cpp and the other
                                                      models stay as they are), installed and tried
    python tools/pin_local_models.py --add all        every one of MODELS
    python tools/pin_local_models.py --remove qwen3.5-4b-q6_k   no longer offered

llama.cpp: it asks GitHub for its releases, takes the newest with a file for every platform in the catalog
(each found by its pattern: for the processor, and for graphics cards, "-vulkan"), downloads them, and records
their names, sizes and SHA-256. Those for this computer are unpacked and tried (they must start); the Vulkan
one says which graphics cards it finds.

The models: it asks Hugging Face for the latest version (commit) of each repository, finds the model's file
(.gguf, of its quantization: the file name ends with it, so Q6_K isn't Q6_K_L), and records its size and SHA-256
(as Hugging Face has them: the app checks the file it downloads against them).

With --install, the models pinned are installed for the app as it would (no second download), then llama.cpp's
server is started with each and asked for a summary, which is printed with how long loading it and writing the
summary took: to compare them.

Run it again to move to newer versions, and commit the file. The first model is the one a new Local model
connection starts with.

--api, --github, --endpoint: other servers with GitHub's and Hugging Face's layout (the tests' stand-ins).
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rpapp.local_models import (  # noqa: E402
    CATALOG, Catalog, LocalConnection, LocalModels, build_key, find_server, list_cards, platform_name, try_server,
    unpack, why_no_card,
)

# The models the app can offer, besides those it does: each quantization its own entry (and download). --add
# pins one and adds it to the app's (local_models.json); the first in the file stays the default.
MODELS: list[dict] = [
    {'key': 'qwen3-4b-instruct-2507', 'name': 'Qwen3 4B Instruct 2507',
     'about': 'Small and capable: good summaries, mature content included. About 40 seconds per summary on a '
              'modest laptop\'s processor.',
     'license': 'Apache-2.0', 'repo': 'lmstudio-community/Qwen3-4B-Instruct-2507-GGUF', 'quantization': 'Q4_K_M',
     'approx_mb': 2500, 'memory_gb': 4},
    {'key': 'qwen3-4b-instruct-2507-q6_k', 'name': 'Qwen3 4B Instruct 2507',
     'about': 'The same model, stored more precisely: fewer slips, such as a name cut short, for about a third '
              'more time per summary.',
     'license': 'Apache-2.0', 'repo': 'lmstudio-community/Qwen3-4B-Instruct-2507-GGUF', 'quantization': 'Q6_K',
     'approx_mb': 3310, 'memory_gb': 5},
    {'key': 'qwen3-4b-instruct-2507-q8_0', 'name': 'Qwen3 4B Instruct 2507',
     'about': 'The same model, stored almost exactly as it was made: the most faithful, and the slowest (about '
              'two thirds more time per summary than Q4_K_M).',
     'license': 'Apache-2.0', 'repo': 'lmstudio-community/Qwen3-4B-Instruct-2507-GGUF', 'quantization': 'Q8_0',
     'approx_mb': 4280, 'memory_gb': 6},
    {'key': 'qwen3.5-4b', 'name': 'Qwen3.5 4B',
     'about': 'The newer generation (2026), better at understanding at the same size. Thinking stays off unless '
              'you turn it on.',
     'license': 'Apache-2.0', 'repo': 'bartowski/Qwen_Qwen3.5-4B-GGUF', 'quantization': 'Q4_K_M',
     'approx_mb': 3010, 'memory_gb': 4},
    {'key': 'qwen3.5-4b-q6_k', 'name': 'Qwen3.5 4B',
     'about': 'Qwen\'s small 2026 model, stored precisely: faithful summaries that keep names right. The quicker '
              'of the two.',
     'license': 'Apache-2.0', 'repo': 'bartowski/Qwen_Qwen3.5-4B-GGUF', 'quantization': 'Q6_K',
     'approx_mb': 3810, 'memory_gb': 5},
    {'key': 'qwen3.5-4b-q8_0', 'name': 'Qwen3.5 4B',
     'about': 'The same model, stored almost exactly as it was made: the most faithful, and about a quarter '
              'slower.',
     'license': 'Apache-2.0', 'repo': 'bartowski/Qwen_Qwen3.5-4B-GGUF', 'quantization': 'Q8_0',
     'approx_mb': 4620, 'memory_gb': 6},
    # Google's Gemma 4 (2026): thinking off unless asked (its chat template's enable_thinking, false by default)
    {'key': 'gemma-4-e4b', 'name': 'Gemma 4 E4B',
     'about': 'Google\'s small 2026 model: it works like a 4B model, with a bigger file (8 billion parameters in '
              'all). Thinking stays off unless you turn it on.',
     'license': 'Apache-2.0', 'repo': 'lmstudio-community/gemma-4-E4B-it-GGUF', 'quantization': 'Q4_K_M',
     'approx_mb': 5340, 'memory_gb': 7},
    {'key': 'gemma-4-e4b-q6_k', 'name': 'Gemma 4 E4B',
     'about': 'The same model, stored more precisely: fewer slips, for a little more time per summary.',
     'license': 'Apache-2.0', 'repo': 'lmstudio-community/gemma-4-E4B-it-GGUF', 'quantization': 'Q6_K',
     'approx_mb': 6220, 'memory_gb': 8},
    {'key': 'gemma-4-e4b-q8_0', 'name': 'Gemma 4 E4B',
     'about': 'The same model, stored almost exactly as it was made: the most faithful, and the slowest of the '
              'three.',
     'license': 'Apache-2.0', 'repo': 'lmstudio-community/gemma-4-E4B-it-GGUF', 'quantization': 'Q8_0',
     'approx_mb': 8030, 'memory_gb': 10},
    {'key': 'gemma-4-12b', 'name': 'Gemma 4 12B',
     'about': 'Google\'s bigger 2026 model: more capable, and about three times the work of a 4B model, so best on '
              'a graphics card. Thinking stays off unless you turn it on.',
     'license': 'Apache-2.0', 'repo': 'lmstudio-community/gemma-4-12B-it-GGUF', 'quantization': 'Q4_K_M',
     'approx_mb': 7380, 'memory_gb': 9},
    {'key': 'gemma-4-12b-q6_k', 'name': 'Gemma 4 12B',
     'about': 'The same model, stored more precisely: fewer slips, for about a third more time per summary.',
     'license': 'Apache-2.0', 'repo': 'lmstudio-community/gemma-4-12B-it-GGUF', 'quantization': 'Q6_K',
     'approx_mb': 9790, 'memory_gb': 12},
    {'key': 'gemma-4-12b-q8_0', 'name': 'Gemma 4 12B',
     'about': 'The same model, stored almost exactly as it was made: the most faithful, and the slowest; a '
              'graphics card with 16 GB holds it whole.',
     'license': 'Apache-2.0', 'repo': 'lmstudio-community/gemma-4-12B-it-GGUF', 'quantization': 'Q8_0',
     'approx_mb': 12700, 'memory_gb': 15},
]

EXCHANGE = ['Mira: Is Brann still at the crossing? He promised to take us over before nightfall.',
            'Seraphina: *She shakes her head.* "He left at noon, for Eldmoor. We\'ll need the old bridge instead, '
            'and we must reach it before the guards change at dusk."']


async def fetch(http: httpx.AsyncClient, url: str, target: Path) -> tuple[int, str]:
    """Download to `target`: its size and SHA-256."""
    target.parent.mkdir(parents=True, exist_ok=True)
    digest, size = hashlib.sha256(), 0
    async with http.stream('GET', url) as answer:
        if answer.status_code != 200:
            raise SystemExit(f'{url}: the server answered {answer.status_code}')
        with open(target, 'wb') as out:
            async for chunk in answer.aiter_bytes(1 << 16):
                out.write(chunk)
                digest.update(chunk)
                size += len(chunk)
    return size, digest.hexdigest()


async def pin_llama(http: httpx.AsyncClient, llama: dict, api: str, github: str, release: str | None,
                    folder: Path, only: set[str] | None = None) -> dict:
    """llama.cpp's entry: the release, and each platform's file recorded (this computer's: unpacked and tried).
    `only`: those builds recorded, of `release`; the others kept as they are."""
    url = f'{api}/repos/{llama["repo"]}/releases/tags/{release}' if release else \
        f'{api}/repos/{llama["repo"]}/releases?per_page=20'
    answer = await http.get(url, headers={'Accept': 'application/vnd.github+json'})
    if answer.status_code != 200:
        raise SystemExit(f'{url}: the server answered {answer.status_code}')
    releases = [answer.json()] if release else answer.json()
    builds = {k: b for k, b in llama['builds'].items() if only is None or k in only}
    for found in releases:
        names = [a['name'] for a in found.get('assets') or []]
        chosen = {key: next((n for n in names if re.search(b['pattern'], n)), None) for key, b in builds.items()}
        if all(chosen.values()):
            break
        missing = ', '.join(platform_name(k) for k, n in chosen.items() if not n)
        print(f'  release {found.get("tag_name")}: no file for {missing}, skipped')
    else:
        raise SystemExit('No release of llama.cpp has a file for every platform: check the patterns in '
                         f'{CATALOG.name}')
    tag = found['tag_name']
    print(f'llama.cpp {tag}')
    pinned = {}
    for key, build in builds.items():
        name = chosen[key]
        size, sha256 = await fetch(http, f'{github}/{llama["repo"]}/releases/download/{tag}/{name}', folder / name)
        pinned[key] = {**build, 'file': name, 'size': size, 'sha256': sha256}
        print(f'    {platform_name(key)}: {name}, {size / 1e6:.1f} MB, {sha256}')
    mine = [k for k in (build_key('cpu'), build_key('vulkan')) if k in pinned]
    for key in mine:
        unpacked = folder / f'unpacked-{key}'
        unpack(folder / pinned[key]['file'], unpacked)
        server = find_server(unpacked)
        if server is None:
            raise SystemExit(f'{pinned[key]["file"]} has no llama-server in it')
        server.chmod(server.stat().st_mode | 0o100)
        version, options = try_server(server)
        print(f'    this computer\'s, {platform_name(key)}, runs: {version or "(no version said)"}; options: '
              f'{", ".join(options) or "none"}')
        if key.endswith('-vulkan'):
            cards = list_cards(server)
            print(f'        graphics cards found: {"; ".join(c.label for c in cards) or "none. " + why_no_card()}')
    if not mine and only is None:
        print(f'    (no file for this computer, {platform_name(build_key())}: none tried)')
    return {**llama, 'release': tag, 'builds': {k: pinned.get(k, b) for k, b in llama['builds'].items()}}


async def pin_model(http: httpx.AsyncClient, model: dict, endpoint: str) -> dict:
    """The model's entry, with its version and file recorded."""
    url = f'{endpoint}/api/models/{model["repo"]}/revision/main?blobs=true'
    answer = await http.get(url)
    if answer.status_code != 200 or not answer.json().get('sha'):
        raise SystemExit(f'{model["repo"]}: no version found at {endpoint} (answer {answer.status_code})')
    info = answer.json()
    files = [s for s in info.get('siblings') or [] if of_quantization(s['rfilename'], model['quantization'])]
    if len(files) != 1:
        raise SystemExit(f'{model["repo"]}: {len(files)} .gguf files of {model["quantization"]} '
                         f'({", ".join(s["rfilename"] for s in files) or "none"}): expected one')
    sibling = files[0]
    lfs = sibling.get('lfs') or {}
    size, sha256 = lfs.get('size') or sibling.get('size'), lfs.get('sha256')
    if not (size and sha256):
        raise SystemExit(f'{model["repo"]}: Hugging Face doesn\'t give the size and SHA-256 of '
                         f'{sibling["rfilename"]}')
    print(f'{model["name"]} ({model["repo"]}) version {info["sha"]}')
    print(f'    {sibling["rfilename"]}: {size / 1e6:.0f} MB, {sha256}')
    return {**model, 'revision': info['sha'], 'file': {'path': sibling['rfilename'], 'size': size, 'sha256': sha256}}


def of_quantization(path: str, quantization: str) -> bool:
    """Whether the file is the model's, of that quantization: its name ends with it ('…-Q6_K.gguf', not
    '…-Q6_K_L.gguf'), and it isn't a picture reader's (mmproj)."""
    name = path.rsplit('/', 1)[-1].lower()
    return 'mmproj' not in name and re.search(rf'(^|[-_.]){re.escape(quantization.lower())}\.gguf$', name) is not None


def listing(catalog: dict) -> str:
    """The models the app offers (pinned or not), then those of MODELS it doesn't."""
    offered = {m['key'] for m in catalog['models']}
    lines = ['Offered by the app (local_models.json; the first is the default):']
    for m in catalog['models']:
        pinned = f'pinned, {m["file"]["size"] / 1e9:.2f} GB' if m.get('revision') and (m.get('file') or {}).get(
            'sha256') else 'NOT pinned'
        lines.append(f'  {m["key"]:32} {m["name"]} · {m["quantization"]} ({pinned})')
    others = [m for m in MODELS if m['key'] not in offered]
    lines.append('Others it could offer (--add KEY, or --add all):' if others else 'Every model it could offer is.')
    lines += [f'  {m["key"]:32} {m["name"]} · {m["quantization"]} (about {m["approx_mb"] / 1000:.1f} GB)'
              for m in others]
    return '\n'.join(lines)


def added(catalog: dict, keys: list[str]) -> list[dict]:
    """The models of MODELS to add, as they'll be in the catalog (one there already: as it is, to pin again)."""
    known = {m['key']: m for m in MODELS}
    if keys == ['all']:
        keys = list(known)
    unknown = [k for k in keys if k not in known and not any(m['key'] == k for m in catalog['models'])]
    if unknown:
        raise SystemExit(f'Unknown: {", ".join(unknown)}. The models: {", ".join(known)}')
    present = {m['key']: m for m in catalog['models']}
    return [present.get(k) or dict(known[k]) for k in keys]


def write(catalog: dict, path: Path) -> None:
    """As the file is laid out: a line per file."""
    text = json.dumps(catalog, indent=2, ensure_ascii=False)
    entries = [*catalog['llama_cpp']['builds'].values(), *(m['file'] for m in catalog['models'])]
    for entry in entries:
        for depth in (6, 8):
            expanded = json.dumps(entry, indent=2, ensure_ascii=False).replace('\n', '\n' + ' ' * depth)
            text = text.replace(expanded, json.dumps(entry, ensure_ascii=False))
    path.write_text(text + '\n', encoding='utf-8')


async def try_model(runtime: LocalModels, model_key: str, runs_on: str = 'cpu', card_name: str = '') -> None:
    """Install it for the app, then load it and ask it for a summary: each timed. `runs_on` 'vulkan': on a graphics
    card (`card_name`'s, else the first)."""
    from rpapp.compaction import summarize
    pinned = runtime.catalog()
    model = pinned.model(model_key)
    assert model is not None
    if runtime.installed(model, runs_on):
        print(f'{model.label}: already installed, in {runtime.models_dir}')
    else:
        print(f'Installing {model.label} for the app, in {runtime.models_dir}…')
        await runtime.install(model, state=None, runs_on=runs_on)
    connection = LocalConnection(name='Pinning', model=model.key, runs_on=runs_on, card_name=card_name)
    try:
        if runs_on == 'vulkan':
            card = await runtime._card(connection)
            print(f'    on {card.label}')
        started = time.monotonic()
        await runtime._ensure(connection)
        loaded = time.monotonic() - started
        started = time.monotonic()
        text = await summarize(EXCHANGE, [], connection=connection, instructions='', char='Seraphina', user='Mira')
        print(f'    loaded in {loaded:.1f} s, a summary in {time.monotonic() - started:.1f} s: {text}')
    finally:
        await runtime.stop_all()


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--release', help='the release of llama.cpp to pin (default: the latest that fits)')
    parser.add_argument('--install', action='store_true', help='install them for the app as well, and try them')
    parser.add_argument('--list', action='store_true', help='the models offered, and the others there could be')
    parser.add_argument('--add', nargs='+', metavar='KEY', help='pin these models (or all) and offer them: '
                        'llama.cpp and the other models stay as they are')
    parser.add_argument('--remove', nargs='+', metavar='KEY', help='no longer offer these models')
    parser.add_argument('--builds', action='store_true', help='record the builds of llama.cpp listed but not '
                        'recorded yet, of the release recorded: nothing else changes')
    parser.add_argument('--vulkan', action='store_true', help='with --install: try them on a graphics card')
    parser.add_argument('--card', default='', help='with --vulkan: the graphics card\'s name (default: the first)')
    parser.add_argument('--api', default='https://api.github.com')
    parser.add_argument('--github', default='https://github.com')
    parser.add_argument('--endpoint', default='https://huggingface.co')
    parser.add_argument('--catalog', type=Path, default=CATALOG, help=argparse.SUPPRESS)
    parser.add_argument('--models-dir', type=Path, default=None, help=argparse.SUPPRESS)
    args = parser.parse_args()

    catalog = json.loads(args.catalog.read_text(encoding='utf-8'))
    if args.list:
        print(listing(catalog))
        return
    if args.remove:
        keys = set(args.remove)
        missing = keys - {m['key'] for m in catalog['models']}
        if missing:
            raise SystemExit(f'Not offered: {", ".join(sorted(missing))}')
        if len(keys) >= len(catalog['models']):
            raise SystemExit('The app must offer one model at least')
        catalog['models'] = [m for m in catalog['models'] if m['key'] not in keys]
        write(catalog, args.catalog)
        print(f'No longer offered: {", ".join(sorted(keys))}. Written: {args.catalog}')
        print('(Connections using one of them ask for another model; their downloaded files stay until deleted '
              'from the connection\'s page, or by hand.)')
        return
    if args.builds:
        llama = catalog['llama_cpp']
        missing = {k for k, b in llama['builds'].items() if not (b.get('file') and b.get('size') and b.get('sha256'))}
        if not llama.get('release'):
            raise SystemExit('No release recorded yet: run it without --builds')
        if not missing:
            print(f'Every build listed is recorded, for llama.cpp {llama["release"]}: nothing to do')
            return
        async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=300), follow_redirects=True) as http:
            with tempfile.TemporaryDirectory() as tmp:
                catalog['llama_cpp'] = await pin_llama(http, llama, args.api.rstrip('/'), args.github.rstrip('/'),
                                                       llama['release'], Path(tmp), only=missing)
        write(catalog, args.catalog)
        print(f'Written: {args.catalog}')
        return
    to_add = added(catalog, args.add) if args.add else []
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=300), follow_redirects=True) as http:
        if not to_add or not catalog['llama_cpp'].get('release') or args.release:
            with tempfile.TemporaryDirectory() as tmp:
                catalog['llama_cpp'] = await pin_llama(http, catalog['llama_cpp'], args.api.rstrip('/'),
                                                       args.github.rstrip('/'), args.release, Path(tmp))
        if to_add:
            pinned = {m['key']: await pin_model(http, m, args.endpoint.rstrip('/')) for m in to_add}
            kept = [pinned.pop(m['key'], m) for m in catalog['models']]  # (in their place, those there)
            catalog['models'] = kept + list(pinned.values())
            tried = [m['key'] for m in to_add]
        else:
            catalog['models'] = [await pin_model(http, m, args.endpoint.rstrip('/')) for m in catalog['models']]
            tried = [m['key'] for m in catalog['models']]
    write(catalog, args.catalog)
    print(f'Written: {args.catalog}')
    if args.install:
        from rpapp.paths import places
        runtime = LocalModels()
        runtime.setup(args.models_dir or places().models)
        runtime.github, runtime.sources = args.github, {'huggingface': args.endpoint}
        pinned = Catalog.model_validate(catalog)
        runtime.catalog = lambda: pinned
        import rpapp.local_models as local_models
        local_models.RUNTIME = runtime  # (the connection's)
        for key in tried:
            await try_model(runtime, key, 'vulkan' if args.vulkan else 'cpu', args.card)


if __name__ == '__main__':
    asyncio.run(main())
