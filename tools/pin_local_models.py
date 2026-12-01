"""Record the exact versions and files of the local models and of llama.cpp (rpapp/local_models.json).

    python tools/pin_local_models.py                  llama.cpp's latest release, every model's latest version
    python tools/pin_local_models.py --release b7123  that release of llama.cpp
    python tools/pin_local_models.py --install        and install them for the app, and try them: a summary

llama.cpp: it asks GitHub for its releases, takes the newest with a file for every platform in the catalog
(each found by its pattern), downloads them, and records their names, sizes and SHA-256. The one for this
computer is unpacked and tried (it must start).

The models: it asks Hugging Face for the latest version (commit) of each repository, finds the model's file
(.gguf, of its quantization), and records its size and SHA-256 (as Hugging Face has them: the app checks the
file it downloads against them).

With --install, the model and llama.cpp are installed for the app as it would (no second download), then
llama.cpp's server is started with the model and asked for a summary, which is printed with how long it took.

Run it again to move to newer versions, and commit the file.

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
    CATALOG, Catalog, LocalConnection, LocalModels, find_server, platform_key, platform_name, try_server, unpack,
)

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
                    folder: Path) -> dict:
    """llama.cpp's entry: the release, and each platform's file recorded (this computer's: unpacked and tried)."""
    url = f'{api}/repos/{llama["repo"]}/releases/tags/{release}' if release else \
        f'{api}/repos/{llama["repo"]}/releases?per_page=20'
    answer = await http.get(url, headers={'Accept': 'application/vnd.github+json'})
    if answer.status_code != 200:
        raise SystemExit(f'{url}: the server answered {answer.status_code}')
    releases = [answer.json()] if release else answer.json()
    builds = llama['builds']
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
    mine = platform_key()
    if mine in pinned:
        unpacked = folder / 'unpacked'
        unpack(folder / pinned[mine]['file'], unpacked)
        server = find_server(unpacked)
        if server is None:
            raise SystemExit(f'{pinned[mine]["file"]} has no llama-server in it')
        server.chmod(server.stat().st_mode | 0o100)
        version, options = try_server(server)
        print(f'    this computer\'s runs: {version or "(no version said)"}; options: {", ".join(options) or "none"}')
    else:
        print(f'    (no file for this computer, {platform_name(mine)}: none tried)')
    return {**llama, 'release': tag, 'builds': pinned}


async def pin_model(http: httpx.AsyncClient, model: dict, endpoint: str) -> dict:
    """The model's entry, with its version and file recorded."""
    url = f'{endpoint}/api/models/{model["repo"]}/revision/main?blobs=true'
    answer = await http.get(url)
    if answer.status_code != 200 or not answer.json().get('sha'):
        raise SystemExit(f'{model["repo"]}: no version found at {endpoint} (answer {answer.status_code})')
    info = answer.json()
    quantization = model['quantization'].lower()
    files = [s for s in info.get('siblings') or [] if s['rfilename'].lower().endswith('.gguf')
             and quantization in s['rfilename'].lower() and 'mmproj' not in s['rfilename'].lower()]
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


def write(catalog: dict, path: Path) -> None:
    """As the file is laid out: a line per file."""
    text = json.dumps(catalog, indent=2, ensure_ascii=False)
    entries = [*catalog['llama_cpp']['builds'].values(), *(m['file'] for m in catalog['models'])]
    for entry in entries:
        for depth in (6, 8):
            expanded = json.dumps(entry, indent=2, ensure_ascii=False).replace('\n', '\n' + ' ' * depth)
            text = text.replace(expanded, json.dumps(entry, ensure_ascii=False))
    path.write_text(text + '\n', encoding='utf-8')


async def try_model(runtime: LocalModels, model_key: str) -> None:
    """Install it for the app, then a summary from it, timed."""
    from rpapp.compaction import summarize
    pinned = runtime.catalog()
    model = pinned.model(model_key)
    assert model is not None
    print(f'Installing {model.name} for the app, in {runtime.models_dir}…')
    await runtime.install(model, state=None)
    connection = LocalConnection(name='Pinning', model=model.key)
    try:
        started = time.monotonic()
        text = await summarize(EXCHANGE, [], connection=connection, instructions='', char='Seraphina', user='Mira')
        print(f'    a summary in {time.monotonic() - started:.1f} s (the model loaded first): {text}')
    finally:
        await runtime.stop_all()


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--release', help='the release of llama.cpp to pin (default: the latest that fits)')
    parser.add_argument('--install', action='store_true', help='install them for the app as well, and try them')
    parser.add_argument('--api', default='https://api.github.com')
    parser.add_argument('--github', default='https://github.com')
    parser.add_argument('--endpoint', default='https://huggingface.co')
    parser.add_argument('--catalog', type=Path, default=CATALOG, help=argparse.SUPPRESS)
    parser.add_argument('--models-dir', type=Path, default=None, help=argparse.SUPPRESS)
    args = parser.parse_args()

    catalog = json.loads(args.catalog.read_text(encoding='utf-8'))
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=300), follow_redirects=True) as http:
        with tempfile.TemporaryDirectory() as tmp:
            catalog['llama_cpp'] = await pin_llama(http, catalog['llama_cpp'], args.api.rstrip('/'),
                                                   args.github.rstrip('/'), args.release, Path(tmp))
        catalog['models'] = [await pin_model(http, m, args.endpoint.rstrip('/')) for m in catalog['models']]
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
        for model in catalog['models']:
            await try_model(runtime, model['key'])


if __name__ == '__main__':
    asyncio.run(main())
