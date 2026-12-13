"""Local models (local_models.py): llama.cpp and a model downloaded and checked, llama.cpp's server started when a
Local model connection is called, and stopped when idle; with a stand-in for GitHub and Hugging Face, and one for
llama.cpp (fake_llama_server.py)."""
import asyncio
import hashlib
import io
import json
import os
import platform
import re
import struct
import subprocess
import sys
import tarfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from rpapp import local_models
from rpapp.compaction import summarize
from rpapp.connections import GenerationParams, Message, ModelError, connection_store
from rpapp.local_models import (
    RUNTIME, Card, Catalog, DownloadError, LocalConnection, build_key, fetch, parse_cards, pick_card, platform_key,
    platform_name, unpack,
)
from rpapp.ui.app import build_root

TESTS = Path(__file__).parent
RELEASE = 'b9999'
FILES = {  # llama.cpp's release files, by platform: the pattern the catalog finds each with, and its name
    'linux-x64': (r'-bin-ubuntu-x64\.(tar\.gz|zip)$', f'llama-{RELEASE}-bin-ubuntu-x64.tar.gz'),
    'linux-x64-vulkan': (r'-bin-ubuntu-vulkan-x64\.(tar\.gz|zip)$', f'llama-{RELEASE}-bin-ubuntu-vulkan-x64.tar.gz'),
    'windows-x64': (r'-bin-win-cpu-x64\.zip$', f'llama-{RELEASE}-bin-win-cpu-x64.zip'),
    'windows-x64-vulkan': (r'-bin-win-vulkan-x64\.zip$', f'llama-{RELEASE}-bin-win-vulkan-x64.zip'),
    'macos-arm64': (r'-bin-macos-arm64\.(tar\.gz|zip)$', f'llama-{RELEASE}-bin-macos-arm64.tar.gz'),
    'macos-x64': (r'-bin-macos-x64\.(tar\.gz|zip)$', f'llama-{RELEASE}-bin-macos-x64.tar.gz'),
}
HERE = platform_key()
WINDOWS = sys.platform == 'win32'
ARCHIVE = FILES.get(HERE, FILES['linux-x64'])[1]  # this computer's (a .zip on Windows, else a .tar.gz)
VULKAN = build_key('vulkan', HERE if HERE in FILES else 'linux-x64')  # its build for graphics cards
VULKAN_ARCHIVE = FILES[VULKAN][1]
CARDS = 'Vulkan0=Intel(R) Graphics (RPL-P)=15926=14335;Vulkan1=NVIDIA GeForce RTX 3060=12288=11800'  # (FAKE_CARDS)
INSIDE = 'llama-server.exe' if WINDOWS else f'llama-{RELEASE}/build/bin/llama-server'  # the server, in it
REPO = 'lmstudio-community/Qwen3-4B-Instruct-2507-GGUF'
REVISION = 'f' * 40
GGUF = 'Qwen3-4B-Instruct-2507-Q4_K_M.gguf'


# --- the stand-ins --------------------------------------------------------------------------------------

class StandIn:
    """GitHub and Hugging Face, as far as the app and the pinning tool use them: files (with Range), and JSON."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.json: dict[str, object] = {}
        self.asked: list[tuple[str, str]] = []  # (path, Range)
        files, answers, asked = self.files, self.json, self.asked

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                asked.append((self.path, self.headers.get('Range', '')))
                if self.path in answers:
                    data, status, kind = json.dumps(answers[self.path]).encode(), 200, 'application/json'
                elif self.path.split('?')[0] in files:
                    data, status, kind = files[self.path.split('?')[0]], 200, 'application/octet-stream'
                    if (wanted := self.headers.get('Range', '')).startswith('bytes='):
                        start = int(wanted[6:].split('-')[0])
                        if start >= len(data):
                            self.send_response(416)
                            self.end_headers()
                            return
                        data, status = data[start:], 206
                else:
                    data, status, kind = b'not found', 404, 'text/plain'
                self.send_response(status)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def fake_server_program() -> bytes:
    """The stand-in for llama-server, as a program this computer runs: a script starting with #! (Linux, macOS);
    on Windows, an .exe: the launcher pip makes console scripts with, then a #! line, then the script, zipped (the
    launcher runs Python on itself; killing it stops Python too)."""
    script = (TESTS / 'fake_llama_server.py').read_bytes()
    if not WINDOWS:
        return f'#!{sys.executable}\n'.encode() + script
    try:
        from pip._vendor.distlib import scripts
    except ImportError:
        pytest.skip('pip isn\'t installed: its launcher makes the stand-in for llama-server.exe')
    bits = '64' if struct.calcsize('P') == 8 else '32'
    arm = '-arm' if platform.machine().lower() in ('arm64', 'aarch64') else ''
    launcher = (Path(scripts.__file__).parent / f't{bits}{arm}.exe').read_bytes()
    python = f'"{sys.executable}"' if ' ' in sys.executable else sys.executable
    zipped = io.BytesIO()
    with zipfile.ZipFile(zipped, 'w') as z:
        z.writestr('__main__.py', script)
    return launcher + f'#!{python}\n'.encode() + zipped.getvalue()


def tar_gz(members: dict[str, tuple[bytes, int]]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w:gz') as t:
        for name, (data, mode) in members.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), mode
            t.addfile(info, io.BytesIO(data))
    return out.getvalue()


def zipped(members: dict[str, tuple[bytes, int]]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as z:
        for name, (data, mode) in members.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = mode << 16
            z.writestr(info, data)
    return out.getvalue()


def archive_of(members: dict[str, tuple[bytes, int]]) -> bytes:
    """An archive as this computer's llama.cpp comes in: a .zip on Windows, else a .tar.gz."""
    return zipped(members) if ARCHIVE.endswith('.zip') else tar_gz(members)


def release_archive(server: bytes | None = None, *, vulkan: bool = False) -> bytes:
    """llama.cpp's release for this computer, as the stand-in's: the server program (deep inside, but on Windows),
    with a library (`vulkan`: its build for graphics cards, with Vulkan's library too)."""
    program = server if server is not None else fake_server_program()
    if WINDOWS:
        return archive_of({'llama-server.exe': (program, 0o755), 'ggml.dll': (b'MZ fake library', 0o644),
                           **({'ggml-vulkan.dll': (b'MZ fake Vulkan', 0o644)} if vulkan else {})})
    folder = f'llama-{RELEASE}/build/bin'
    return archive_of({f'{folder}/llama-server': (program, 0o755), f'{folder}/libggml.so': (b'\x7fELF fake', 0o644),
                       **({f'{folder}/libggml-vulkan.so': (b'\x7fELF fake Vulkan', 0o644)} if vulkan else {})})


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pinned_catalog(archive: bytes, model: bytes, vulkan: bytes | None = None) -> Catalog:
    """llama.cpp (this computer's builds: `archive`, and `vulkan` for graphics cards) and one model, pinned."""
    builds = {key: {'pattern': pattern, 'file': name, 'size': 1, 'sha256': '0' * 64}
              for key, (pattern, name) in FILES.items()}
    builds[HERE] = {'pattern': FILES.get(HERE, FILES['linux-x64'])[0], 'file': ARCHIVE, 'size': len(archive),
                    'sha256': sha(archive)}
    if vulkan is not None:
        builds[VULKAN] = {'pattern': FILES[VULKAN][0], 'file': VULKAN_ARCHIVE, 'size': len(vulkan),
                          'sha256': sha(vulkan)}
    return Catalog.model_validate({
        'llama_cpp': {'repo': 'ggml-org/llama.cpp', 'release': RELEASE, 'builds': builds},
        'models': [{'key': 'qwen3-4b-instruct-2507', 'name': 'Qwen3 4B Instruct 2507', 'about': 'Small.',
                    'license': 'Apache-2.0', 'repo': REPO, 'quantization': 'Q4_K_M', 'revision': REVISION,
                    'file': {'path': GGUF, 'size': len(model), 'sha256': sha(model)}, 'approx_mb': 2500,
                    'memory_gb': 4}]})


def unpinned_catalog(pinned: Catalog, *, model: bool = False, llama: bool = False) -> Catalog:
    """As before tools/pin_local_models.py records it: the model's version, or llama.cpp's release."""
    copy = pinned.model_copy(deep=True)
    if model:
        copy.models[0].revision = ''
    if llama:
        copy.llama_cpp.release = ''
    return copy


@pytest.fixture
def stand_in():
    s = StandIn()
    yield s
    s.close()


@pytest.fixture
async def local(tmp_path, stand_in):
    """The app's local models, with llama.cpp and the model pinned, served by the stand-in."""
    archive, vulkan, model = release_archive(), release_archive(vulkan=True), os.urandom(300_000)
    stand_in.files[f'/ggml-org/llama.cpp/releases/download/{RELEASE}/{ARCHIVE}'] = archive
    stand_in.files[f'/ggml-org/llama.cpp/releases/download/{RELEASE}/{VULKAN_ARCHIVE}'] = vulkan
    stand_in.files[f'/{REPO}/resolve/{REVISION}/{GGUF}'] = model
    pinned = pinned_catalog(archive, model, vulkan)
    saved = RUNTIME.models_dir, RUNTIME.github, RUNTIME.sources, RUNTIME.catalog
    RUNTIME.setup(tmp_path / 'models')
    RUNTIME.github, RUNTIME.sources, RUNTIME.catalog = stand_in.url, {'huggingface': stand_in.url}, lambda: pinned
    yield SimpleNamespace(catalog=pinned, model=pinned.models[0], models=tmp_path / 'models', stand_in=stand_in,
                          gguf=tmp_path / 'models' / 'local' / 'qwen3-4b-instruct-2507' / GGUF)
    await RUNTIME.stop_all()
    RUNTIME.downloads.clear()
    RUNTIME.problems.clear()
    RUNTIME.cards.clear()
    RUNTIME.models_dir, RUNTIME.github, RUNTIME.sources, RUNTIME.catalog = saved


def records(path: Path, kind: str) -> list[dict]:
    file = Path(f'{path}.{kind}.jsonl')
    return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []


# --- this computer, the catalog -------------------------------------------------------------------------

def test_platforms_and_the_catalog():
    assert platform_key('linux', 'x86_64') == 'linux-x64'
    assert platform_key('win32', 'AMD64') == 'windows-x64'
    assert platform_key('darwin', 'arm64') == 'macos-arm64'
    assert platform_key('linux', 'aarch64') == 'linux-arm64'
    assert platform_name('macos-arm64') == 'macOS (arm64)'
    assert build_key('cpu', 'linux-x64') == 'linux-x64' and build_key('vulkan', 'windows-x64') == 'windows-x64-vulkan'
    assert platform_name('windows-x64-vulkan') == 'Windows (x64), for graphics cards (Vulkan)'

    shipped = local_models.catalog()
    assert set(shipped.llama_cpp.builds) == {'linux-x64', 'linux-x64-vulkan', 'windows-x64', 'windows-x64-vulkan',
                                             'macos-arm64', 'macos-x64'}  # (no Vulkan build for Macs)
    assert shipped.models and len({m.key for m in shipped.models}) == len(shipped.models)
    assert LocalConnection(name='Local').model == shipped.models[0].key  # (the first, for a new connection)
    known = {m['key']: m for m in pin_tool().MODELS}
    for model in shipped.models:  # each one the pinning tool knows: so that it can pin it again (--add)
        assert model.key in known and (model.repo, model.quantization) == (
            known[model.key]['repo'], known[model.key]['quantization']), model.key
        assert model.label == f'{model.name} · {model.quantization} · {model.megabytes / 1000:.1f} GB'


def test_every_file_is_pinned():
    """The app ships the exact versions and fingerprints of llama.cpp and the models (tools/pin_local_models.py
    records them): without them, nothing can be downloaded. An unpinned catalog mustn't slip in again."""
    import re
    shipped = local_models.catalog()
    llama = shipped.llama_cpp
    assert re.fullmatch(r'b\d+', llama.release), 'llama.cpp isn\'t pinned: run tools/pin_local_models.py'
    for key, build in llama.builds.items():
        assert llama.build(key) is not None and re.fullmatch(r'[0-9a-f]{64}', build.sha256), key
        assert llama.release in build.file and re.search(build.pattern, build.file), key
    for model in shipped.models:
        assert model.pinned and re.fullmatch(r'[0-9a-f]{40}', model.revision), \
            f'{model.key} isn\'t pinned: run tools/pin_local_models.py, and commit rpapp/local_models.json'
        assert re.fullmatch(r'[0-9a-f]{64}', model.file.sha256) and model.file.path.endswith('.gguf')
        assert model.quantization.lower() in model.file.path.lower()


# --- downloading ------------------------------------------------------------------------------------------

async def test_a_download_goes_on_where_it_stopped(tmp_path):
    data = os.urandom(200_000)
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        wanted = request.headers.get('Range', '')
        asked.append(wanted)
        if len(asked) == 1:
            return httpx.Response(200, content=data[:80_000])  # (cut off)
        start = int(wanted[6:-1])
        return httpx.Response(206, content=data[start:])

    seen = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        target = tmp_path / 'model.gguf'
        with pytest.raises(DownloadError, match='stopped at 0 of 0 MB. Try again: it goes on from there'):
            await fetch(client, 'https://x/model.gguf', target, len(data), sha(data))
        assert (tmp_path / 'model.gguf.partial').stat().st_size == 80_000 and not target.exists()
        await fetch(client, 'https://x/model.gguf', target, len(data), sha(data), seen.append)
    assert asked == ['', 'bytes=80000-'] and seen[0] == 80_000 and seen[-1] == len(data)
    assert target.read_bytes() == data and not (tmp_path / 'model.gguf.partial').exists()

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b'x' * 10)))\
            as client:
        with pytest.raises(DownloadError, match='isn\'t the expected file'):
            await fetch(client, 'https://x/other', tmp_path / 'other', 10, sha(b'y' * 10))
    assert not (tmp_path / 'other.partial').exists()  # (complete and wrong: gone)


def test_unpacking_keeps_inside_its_folder(tmp_path):
    bad_zip = tmp_path / 'bad.zip'
    with zipfile.ZipFile(bad_zip, 'w') as z:
        z.writestr('../escaped', 'x')
    with pytest.raises(DownloadError, match='would go outside its folder'):
        unpack(bad_zip, tmp_path / 'zip')
    bad_tar = tmp_path / 'bad.tar.gz'
    bad_tar.write_bytes(tar_gz({'../escaped': (b'x', 0o644)}))
    with pytest.raises(DownloadError, match='can\'t be unpacked'):
        unpack(bad_tar, tmp_path / 'tar')
    assert not (tmp_path / 'escaped').exists()

    good = tmp_path / 'good.zip'
    with zipfile.ZipFile(good, 'w') as z:
        info = zipfile.ZipInfo('bin/llama-server')
        info.external_attr = 0o755 << 16
        z.writestr(info, '#!/bin/sh\n')
    unpack(good, tmp_path / 'ok')
    assert os.access(tmp_path / 'ok' / 'bin' / 'llama-server', os.X_OK)  # (zip files keep their modes too)


async def test_a_release_in_a_zip(local):
    """As llama.cpp comes for Windows (and the stand-in, on Windows): unpacked, the server's mode kept."""
    if ARCHIVE.endswith('.zip'):
        pytest.skip('this computer\'s release is a zip already: the other tests use one')
    folder = f'llama-{RELEASE}'
    archive = zipped({f'{folder}/llama-server': (fake_server_program(), 0o755), f'{folder}/lib.so': (b'x', 0o644)})
    local.stand_in.files[f'/ggml-org/llama.cpp/releases/download/{RELEASE}/{ARCHIVE}'] = archive
    pinned = pinned_catalog(archive, local.stand_in.files[f'/{REPO}/resolve/{REVISION}/{GGUF}'])
    RUNTIME.catalog = lambda: pinned
    await RUNTIME.install(pinned.models[0])  # (named .tar.gz, but a zip: unpacked by what it is)
    program = local.models / 'llama.cpp' / f'{RELEASE}-{HERE}'
    assert json.loads((program / 'installed.json').read_text())['server'] == f'{folder}/llama-server'
    assert os.access(program / folder / 'llama-server', os.X_OK)
    reply = await LocalConnection(name='Local').generate([Message(role='user', content='Hi.')])
    assert reply.text == 'Hello from the local model.'


async def test_download_then_replies(local):
    model = local.model
    assert RUNTIME.state(model) == 'missing' and RUNTIME.to_download(model) == local.catalog.llama_cpp.build(
        platform_key()).size + model.file.size
    await RUNTIME.install(model)
    assert RUNTIME.state(model) == 'installed' and RUNTIME.to_download(model) == 0
    program = local.models / 'llama.cpp' / f'{RELEASE}-{platform_key()}'
    info = json.loads((program / 'installed.json').read_text())
    assert info['server'] == INSIDE and info['version'] == 'version: 9999 (fake)'
    assert info['options'] == ['--no-webui', '--alias', '--parallel']  # (it knows them: they're used)
    assert not (local.models / 'llama.cpp' / 'downloads' / ARCHIVE).exists()  # (unpacked: the archive is gone)

    connection = LocalConnection(name='Local')
    reply = await connection.generate([Message(role='user', content='Hi.')], GenerationParams(temperature=0.3))
    assert reply.text == 'Hello from the local model.' and reply.model == 'Qwen3 4B Instruct 2507'
    assert reply.usage.prompt_tokens == 120
    [start] = records(local.gguf, 'starts')
    args = start['args']
    assert args[args.index('-c') + 1] == '8192' and args[args.index('--host') + 1] == '127.0.0.1'
    assert args[args.index('--parallel') + 1] == '1' and '--no-webui' in args and '-t' not in args
    assert os.path.samefile(start['cwd'], (program / INSIDE).parent)  # (its libraries are beside it)
    [asked] = records(local.gguf, 'requests')
    assert 'model' not in asked['body'] and asked['body']['chat_template_kwargs'] == {'enable_thinking': False}
    assert asked['body']['temperature'] == 0.3

    # The same server for the next calls; started again with other settings, or when it stopped.
    summary = await summarize(['Mira: Where is Brann?'], [], connection=connection, instructions='', char='Seraphina',
                              user='Mira')
    assert summary.startswith('Mira asks for Brann') and len(records(local.gguf, 'starts')) == 1
    connection.context_window, connection.threads, connection.thinking = 4096, 2, True
    await connection.generate([Message(role='user', content='Hi.')])
    second = records(local.gguf, 'starts')[-1]['args']
    assert second[second.index('-c') + 1] == '4096' and second[second.index('-t') + 1] == '2'
    assert 'chat_template_kwargs' not in records(local.gguf, 'requests')[-1]['body']  # (thinking allowed)
    RUNTIME.running(model).process.kill()
    await asyncio.sleep(0.2)
    await connection.generate([Message(role='user', content='Hi.')])
    assert len(records(local.gguf, 'starts')) == 3
    assert [m.id for m in await connection.list_models()] == ['qwen3-4b-instruct-2507']


def test_a_prefill_and_thinking():
    """llama.cpp goes on with the last message (continue_final_message: "content" or "reasoning_content", as b12870
    takes it): a prefill, the start of the answer; for a model let think, the start of its thinking (no <think>: its
    chat template adds that). A reply extended goes on with the answer, thinking or not."""
    messages = [Message(role='system', content='Summarize.'), Message(role='user', content='Mira: Hi.'),
                Message(role='assistant', content='<think>\nWho: Mira.')]
    plain = LocalConnection(name='Local')._body(messages, None, continue_last='prefill')
    assert (plain['continue_final_message'], plain['add_generation_prompt']) == ('content', False)
    assert plain['messages'][-1] == {'role': 'assistant', 'content': '<think>\nWho: Mira.'}
    assert plain['chat_template_kwargs'] == {'enable_thinking': False}

    thinking = LocalConnection(name='Local', thinking=True)
    assert thinking.thinks_first() and not LocalConnection(name='Local').thinks_first()
    body = thinking._body(messages, None, continue_last='prefill')
    assert body['continue_final_message'] == 'reasoning_content' and body['add_generation_prompt'] is False
    assert body['messages'][-1] == {'role': 'assistant', 'content': '', 'reasoning_content': 'Who: Mira.'}
    assert body['messages'][:2] == plain['messages'][:2] and 'chat_template_kwargs' not in body

    extending = thinking._body([*messages[:2], Message(role='assistant', content='*She smiles')], None,
                               continue_last=True)
    assert extending['continue_final_message'] == 'content'
    assert extending['messages'][-1] == {'role': 'assistant', 'content': '*She smiles'}
    assert 'continue_final_message' not in thinking._body(messages[:2], None)


# --- on a graphics card --------------------------------------------------------------------------------

def test_the_cards_llama_cpp_finds():
    """As llama.cpp's Vulkan build lists them (b12870, here with a software driver; and with none), and the one a
    connection names: by its name, the number changing; the same number first, of two alike; none named, the
    first."""
    listed = parse_cards('Available devices:\n  Vulkan0: llvmpipe (LLVM 20.1.2, 256 bits) (8023 MiB, 7662 MiB free)\n'
                         '  Vulkan1: NVIDIA GeForce RTX 3060 (12288 MiB, 11800 MiB free)\n')
    assert listed == [Card('Vulkan0', 'llvmpipe (LLVM 20.1.2, 256 bits)', 8023, 7662),
                      Card('Vulkan1', 'NVIDIA GeForce RTX 3060', 12288, 11800)]
    assert listed[1].label == 'NVIDIA GeForce RTX 3060 · 12 GB of memory'
    assert listed[0].label == 'llvmpipe (LLVM 20.1.2, 256 bits) · 7.8 GB of memory'
    assert Card('Vulkan0', 'Small', 512, 500).label == 'Small · 512 MB of memory'
    assert parse_cards('Available devices:\n  (none)\n') == []

    nvidia = Card('Vulkan2', 'NVIDIA GeForce RTX 3060', 12288, 11800)
    intel = Card('Vulkan0', 'Intel(R) Graphics', 15926, 14335)
    twin = Card('Vulkan1', 'NVIDIA GeForce RTX 3060', 12288, 12000)
    assert pick_card([intel, nvidia], 'Vulkan1', 'NVIDIA GeForce RTX 3060') is nvidia  # (its number changed)
    assert pick_card([intel, twin, nvidia], 'Vulkan2', 'NVIDIA GeForce RTX 3060') is nvidia  # (two alike: its own)
    assert pick_card([intel], 'Vulkan1', 'NVIDIA GeForce RTX 3060') is None  # (gone)
    assert pick_card([intel, nvidia], 'Vulkan2') is nvidia and pick_card([intel, nvidia]) is intel
    assert pick_card([]) is None


@pytest.mark.skipif(not sys.platform.startswith('linux'), reason='Linux\'s devices (/dev/dri)')
def test_why_no_card(tmp_path, monkeypatch):
    """No card found: why, as far as the app can tell, from what its own process can reach. Its devices hidden (a
    systemd service's PrivateDevices=yes, a Flatpak without --device=dri), kept out (a service's DevicePolicy=), not
    allowed (its user not in the device's group; or added to it after the app started); else, the driver."""
    import errno
    why = local_models.why_no_card
    root = tmp_path / 'root'
    (root / 'dev').mkdir(parents=True)
    assert why(root, {}).startswith('The app sees no graphics card on this computer (no /dev/dri)')
    service = {'INVOCATION_ID': '1f2e'}
    said = why(root, service)
    assert 'system service that hides the computer\'s devices' in said and 'set PrivateDevices=no' in said
    assert 'DevicePolicy=closed and DeviceAllow=char-drm rw)' in said and 'nvidia' not in said
    (root / 'proc/driver/nvidia').mkdir(parents=True)
    (root / 'proc/driver/nvidia/version').write_text('NVRM version: 575')
    assert 'DeviceAllow=char-drm rw and DeviceAllow=char-nvidia-frontend rw' in why(root, service)
    (root / '.flatpak-info').write_text('[Application]')
    assert why(root, {'FLATPAK_ID': 'io.example.App'}) == (
        'This Flatpak can\'t reach the graphics card: install its latest version (it asks for it), or allow it: '
        'flatpak override --user --device=dri io.example.App.')

    (root / 'dev/dri').mkdir()
    node = root / 'dev/dri/renderD128'
    node.write_bytes(b'')
    assert why(root, {}) == ('The app can reach the graphics card, but llama.cpp finds none it can use. Is the '
                             'card\'s Vulkan driver installed (on Linux, Mesa\'s mesa-vulkan-drivers, or NVIDIA\'s own)?')

    def refused(code):
        def opener(path):
            raise OSError(code, os.strerror(code), str(path))
        return opener

    monkeypatch.setattr(local_models, '_try_device', refused(errno.EPERM))  # (a device policy)
    assert why(root, service).startswith(f'The app runs as a system service that isn\'t allowed to use the graphics '
                                         f'card ({node}): in its unit, add DevicePolicy=closed and DeviceAllow=char-drm')
    assert 'something keeps it out' in why(root, {})

    import grp
    import pwd
    monkeypatch.setattr(local_models, '_try_device', refused(errno.EACCES))  # (its permissions)
    gid = node.stat().st_gid
    group, user = grp.getgrgid(gid).gr_name, pwd.getpwuid(os.getuid()).pw_name
    monkeypatch.setattr(os, 'getgrouplist', lambda name, base: [])
    assert why(root, {}) == (f'The app\'s user ({user}) isn\'t allowed to use the graphics card ({node}): add it to '
                             f'the "{group}" group (sudo usermod -aG {group} {user}), then restart the app.')
    monkeypatch.setattr(os, 'getgrouplist', lambda name, base: [gid])  # (in it: since the app started)
    monkeypatch.setattr(os, 'getgroups', lambda: [])
    assert why(root, {}) == (f'The app\'s user ({user}) is in the "{group}" group that may use the graphics card, '
                             'but the app started before it joined: restart the app.')
    monkeypatch.setattr(local_models, '_try_device', refused(errno.ENODEV))
    assert why(root, {}) == f'The app can\'t open the graphics card ({node}: {os.strerror(errno.ENODEV)}).'


async def test_on_a_graphics_card(local, monkeypatch):
    """runs_on 'vulkan': llama.cpp's build for graphics cards downloaded (its own, beside the processor's), the cards
    it finds, the server started on the connection's (--device; as much of the model on it as fits: llama.cpp's
    choice), found again by its name; gone, or none: said."""
    monkeypatch.setenv('FAKE_CARDS', CARDS)
    model, vulkan = local.model, local.catalog.llama_cpp.build(VULKAN)
    assert RUNTIME.offers('vulkan') and RUNTIME.state(model, 'vulkan') == 'missing'
    assert RUNTIME.to_download(model, 'vulkan') == vulkan.size + model.file.size
    await RUNTIME.install(model, runs_on='vulkan')
    assert RUNTIME.state(model, 'vulkan') == 'installed'
    assert RUNTIME.state(model) == 'missing' and RUNTIME.to_download(model) == local.catalog.llama_cpp.build(
        HERE).size  # (the processor's llama.cpp: not downloaded; the model: there)
    folder = local.models / 'llama.cpp' / f'{RELEASE}-{VULKAN}'
    assert json.loads((folder / 'installed.json').read_text())['sha256'] == vulkan.sha256
    assert [c.label for c in await RUNTIME.find_cards()] == [
        'Intel(R) Graphics (RPL-P) · 15.6 GB of memory', 'NVIDIA GeForce RTX 3060 · 12 GB of memory']

    connection = LocalConnection(name='Local', runs_on='vulkan', card='Vulkan1', card_name='NVIDIA GeForce RTX 3060')
    assert connection.model_name == 'Qwen3 4B Instruct 2507 · on a graphics card'
    reply = await connection.generate([Message(role='user', content='Hi.')])
    assert reply.text == 'Hello from the local model.'
    [start] = records(local.gguf, 'starts')
    args = start['args']
    assert args[args.index('--device') + 1] == 'Vulkan1' and '-ngl' not in args
    assert os.path.samefile(start['cwd'], (folder / INSIDE).parent)  # (the Vulkan build's server)

    # A card added before it: its number changes, it's found by its name (and the server started again on it)
    monkeypatch.setenv('FAKE_CARDS', 'Vulkan0=AMD Radeon RX 7600=8176=8000;' + CARDS.replace('Vulkan1', 'Vulkan2')
                       .replace('Vulkan0=Intel', 'Vulkan1=Intel'))
    await RUNTIME.find_cards(again=True)
    await connection.generate([Message(role='user', content='Hi.')])
    args = records(local.gguf, 'starts')[-1]['args']
    assert args[args.index('--device') + 1] == 'Vulkan2' and len(records(local.gguf, 'starts')) == 2

    monkeypatch.setenv('FAKE_CARDS', 'Vulkan0=Intel(R) Graphics (RPL-P)=15926=14335')  # (taken out)
    await RUNTIME.find_cards(again=True)
    with pytest.raises(ModelError, match=r'The graphics card "NVIDIA GeForce RTX 3060" isn.t found: choose one of '
                                         r'those there are \(Intel\(R\) Graphics \(RPL-P\)\) on the page of the '
                                         r'connection "Local"'):
        await connection.generate([Message(role='user', content='Hi.')])
    monkeypatch.setenv('FAKE_CARDS', '')  # (no driver)
    monkeypatch.setattr(local_models, 'why_no_card', lambda: 'Its service hides it.')
    with pytest.raises(ModelError, match=r'llama.cpp finds no graphics card it can use \(Vulkan\). Its service hides '
                                         r'it. Or choose the processor on the page'):  # (asked again: none)
        await connection.generate([Message(role='user', content='Hi.')])

    connection.runs_on = 'cpu'  # (back on the processor: its own llama.cpp)
    with pytest.raises(ModelError, match=r'^llama.cpp isn.t downloaded yet: download it on the page'):
        await connection.generate([Message(role='user', content='Hi.')])
    await RUNTIME.install(model)
    await connection.generate([Message(role='user', content='Hi.')])
    start = records(local.gguf, 'starts')[-1]
    assert '--device' not in start['args'] and os.path.samefile(
        start['cwd'], (local.models / 'llama.cpp' / f'{RELEASE}-{HERE}' / INSIDE).parent)

    await RUNTIME.uninstall(model)  # (no model left: both llama.cpp builds go)
    assert not (local.models / 'llama.cpp').exists()


async def test_unloaded_when_idle(local, monkeypatch):
    monkeypatch.setattr(local_models, 'IDLE_CHECK', 0.05)
    monkeypatch.setattr(local_models, 'MIN_IDLE', 0.2)
    await RUNTIME.install(local.model)
    connection = LocalConnection(name='Local', idle_minutes=1)
    await connection.generate([Message(role='user', content='Hi.')])
    server = RUNTIME.running(local.model)
    assert server is not None and server.idle_seconds == 60
    server.idle_seconds = 0.2
    for _ in range(200):  # (unloaded at once; the program takes a moment to end: longer on Windows)
        await asyncio.sleep(0.05)
        if RUNTIME.running(local.model) is None and server.process.poll() is not None:
            break
    assert RUNTIME.running(local.model) is None and server.process.poll() is not None  # (stopped: memory freed)


async def test_when_it_cant_load_or_crashes(local, monkeypatch):
    await RUNTIME.install(local.model)
    connection = LocalConnection(name='Local')
    monkeypatch.setenv('FAKE_LLAMA', 'crash-start')
    with pytest.raises(ModelError, match='llama.cpp stopped while loading Qwen3 4B Instruct 2507: llama_model_load: '
                                         'error loading model'):
        await connection.generate([Message(role='user', content='Hi.')])
    assert RUNTIME.problems[local.model.key].startswith('llama.cpp stopped while loading')

    monkeypatch.setenv('FAKE_LLAMA', 'crash-answer')
    with pytest.raises(ModelError, match='llama.cpp stopped while answering'):
        await connection.generate([Message(role='user', content='Hi.')])
    monkeypatch.delenv('FAKE_LLAMA')
    assert (await connection.generate([Message(role='user', content='Hi.')])).text  # (started again)
    assert RUNTIME.problems.get(local.model.key) is None


async def test_what_cant_be_used_is_refused(local, monkeypatch):
    connection = LocalConnection(name='Local')
    with pytest.raises(ModelError, match='isn\'t downloaded yet: download it on the page of the connection "Local"'):
        await connection.generate([Message(role='user', content='Hi.')])
    with pytest.raises(ModelError, match='"other" isn\'t a model this version of the app knows'):
        await LocalConnection(name='L', model='other').generate([Message(role='user', content='Hi.')])

    # llama.cpp that can't run on this computer: said, and nothing more is downloaded.
    monkeypatch.setenv('FAKE_LLAMA', 'no-run')
    with pytest.raises(DownloadError, match='llama.cpp can\'t run on this computer: error while loading shared '
                                            'libraries: libgomp.so.1'):
        await RUNTIME.install(local.model)
    assert not (local.models / 'llama.cpp' / f'{RELEASE}-{platform_key()}').exists() and not local.gguf.exists()
    assert not any(p.startswith(f'/{REPO}') for p, _ in local.stand_in.asked)

    # An archive without the server, or not the one pinned: refused.
    monkeypatch.delenv('FAKE_LLAMA')
    other = release_archive(server=b'')
    path = f'/ggml-org/llama.cpp/releases/download/{RELEASE}/{ARCHIVE}'
    local.stand_in.files[path] = archive_of({'readme.txt': (b'hi', 0o644)})
    pinned = pinned_catalog(local.stand_in.files[path], b'')
    pinned.models = local.catalog.models
    RUNTIME.catalog = lambda: pinned
    (local.models / 'llama.cpp' / 'downloads' / f'{ARCHIVE}.partial').unlink(missing_ok=True)
    with pytest.raises(DownloadError, match=re.escape(f'{ARCHIVE} has no {local_models.SERVER} in it')):
        await RUNTIME.install(local.model)
    local.stand_in.files[path] = other
    with pytest.raises(DownloadError, match='isn\'t the expected file'):
        await RUNTIME.install(local.model)

    # Not pinned yet (until tools/pin_local_models.py is run: the model, or llama.cpp), or no build for this computer.
    for unpinned in (unpinned_catalog(local.catalog, model=True), unpinned_catalog(local.catalog, llama=True)):
        RUNTIME.catalog = lambda: unpinned
        assert RUNTIME.state(unpinned.models[0]) == 'unpinned'
        with pytest.raises(DownloadError, match='can\'t be downloaded yet'):
            await RUNTIME.install(unpinned.models[0])
    unsupported = local.catalog.model_copy(deep=True)
    del unsupported.llama_cpp.builds[platform_key()]
    RUNTIME.catalog = lambda: unsupported
    assert RUNTIME.state(unsupported.models[0]) == 'unsupported'
    with pytest.raises(DownloadError, match='There\'s no ready-made llama.cpp for this computer'):
        await RUNTIME.install(unsupported.models[0])


# --- the connection's page -------------------------------------------------------------------------------

def the(user, marker):
    [element] = [e for e in user.client.layout.descendants() if marker in e._markers]
    return element


async def test_the_connection_page(local, tmp_path):
    store = connection_store(tmp_path)
    connection = LocalConnection(name='My laptop')
    store.save(connection)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open('/connections')
        await user.should_see('My laptop')
        await user.should_see('Qwen3 4B Instruct 2507')  # (its model's name)
        await user.open(f'/connections/{connection.id}')
        await user.should_see('Local model (on this computer) connection')
        await user.should_see(marker='local-missing')
        size = (len(local.stand_in.files[f'/{REPO}/resolve/{REVISION}/{GGUF}'])
                + local.catalog.llama_cpp.build(platform_key()).size) / 1e6
        await user.should_see(f'Download ({size:.0f} MB)')
        user.find(marker='local-download').click()
        for _ in range(200):
            await asyncio.sleep(0.05)
            if any('local-installed' in e._markers for e in user.client.layout.descendants()):
                break
        await user.should_see(marker='local-installed')
        await user.should_see('loads at the first call')

        user.find('Send test message').click()
        await user.should_see('Hello from the local model.', retries=100)  # (llama.cpp loads the model first)
        await user.should_see('loaded, ready', retries=40)  # (the state is looked at every 2 s)
        user.find(marker='local-unload').click()
        await user.should_see('loads at the first call')
        assert RUNTIME.running(local.model) is None

        the(user, 'local-context').set_value(4096)
        assert store.load(connection.id).context_window == 4096  # (saved: used from the next call)

        user.find(marker='local-delete').click()
        await user.should_see(marker='confirm-dialog')
        with user.scope(marker='confirm-dialog'):
            user.find(kind=ui.button, content='Delete').click()
        await user.should_see(marker='local-missing')  # (to download again)
        assert not local.gguf.exists() and not (local.models / 'llama.cpp').exists()  # (no model left: llama.cpp too)


async def test_the_connection_page_on_a_graphics_card(local, tmp_path, monkeypatch):
    """Runs on: the processor, or a graphics card: its llama.cpp downloaded with the model; then the cards llama.cpp
    finds, to choose from (kept with its name); none: said, and looked for again."""
    monkeypatch.setenv('FAKE_CARDS', CARDS)
    store = connection_store(tmp_path)
    connection = LocalConnection(name='My laptop')
    store.save(connection)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/connections/{connection.id}')
        await user.should_see(marker='local-missing')
        runs_on = the(user, 'local-runs-on')
        assert runs_on.options == {'cpu': 'Processor (CPU)', 'vulkan': 'Graphics card (Vulkan)'}
        runs_on.set_value('vulkan')
        assert store.load(connection.id).runs_on == 'vulkan'
        size = (len(local.stand_in.files[f'/{REPO}/resolve/{REVISION}/{GGUF}'])
                + local.catalog.llama_cpp.build(VULKAN).size) / 1e6
        await user.should_see(f'Download ({size:.0f} MB)')
        await user.should_see('With llama.cpp for graphics cards, the program that runs it')
        user.find(marker='local-download').click()
        for _ in range(200):
            await asyncio.sleep(0.05)
            if any('local-installed' in e._markers for e in user.client.layout.descendants()):
                break
        await user.should_see(marker='local-card', retries=40)  # (the cards: asked of llama.cpp, in the background)
        card = the(user, 'local-card')
        assert card.options == {'Vulkan0': 'Intel(R) Graphics (RPL-P) · 15.6 GB of memory',
                                'Vulkan1': 'NVIDIA GeForce RTX 3060 · 12 GB of memory'}
        assert card.value == 'Vulkan0'  # (none chosen yet: the first)
        card.set_value('Vulkan1')
        saved = store.load(connection.id)
        assert (saved.card, saved.card_name) == ('Vulkan1', 'NVIDIA GeForce RTX 3060')

        user.find('Send test message').click()
        await user.should_see('Hello from the local model.', retries=100)
        args = records(local.gguf, 'starts')[-1]['args']
        assert args[args.index('--device') + 1] == 'Vulkan1'

        monkeypatch.setenv('FAKE_CARDS', '')
        from rpapp.ui import connection_editors
        monkeypatch.setattr(connection_editors, 'why_no_card', lambda: 'Its service hides it.')
        user.find(marker='local-cards-again').click()
        await user.should_see(marker='local-no-card', retries=40)
        await user.should_see('llama.cpp finds no graphics card it can use. Its service hides it. Until then, choose '
                              'the processor.')

        await user.open('/connections')
        await user.should_see('Qwen3 4B Instruct 2507 · on a graphics card')


async def test_no_graphics_cards_build_here(local, tmp_path):
    """Where llama.cpp has no build for graphics cards (Macs): no choice; a connection that says so anyway (made
    elsewhere) is told, and can choose the processor."""
    without = local.catalog.model_copy(deep=True)
    del without.llama_cpp.builds[VULKAN]
    RUNTIME.catalog = lambda: without
    store = connection_store(tmp_path)
    plain, moved = LocalConnection(name='Plain'), LocalConnection(name='Moved', runs_on='vulkan')
    store.save(plain)
    store.save(moved)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/connections/{plain.id}')
        await user.should_see(marker='local-missing')
        assert not any('local-runs-on' in e._markers for e in user.client.layout.descendants())
        await user.open(f'/connections/{moved.id}')
        await user.should_see(marker='local-unsupported')
        await user.should_see(f'There\'s no ready-made llama.cpp for this computer ({platform_name(VULKAN)}). '
                              'Choose the processor.')
        the(user, 'local-runs-on').set_value('cpu')
        await user.should_see(marker='local-missing')


async def test_not_pinned_yet(local, tmp_path):
    store = connection_store(tmp_path)
    connection = LocalConnection(name='Local')
    store.save(connection)
    unpinned = unpinned_catalog(local.catalog, model=True)
    RUNTIME.catalog = lambda: unpinned
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/connections/{connection.id}')
        await user.should_see('It can\'t be downloaded yet')
        await user.should_see(marker='local-unpinned')


# --- pinning ------------------------------------------------------------------------------------------------

async def test_pinning_tool(local, tmp_path):
    """tools/pin_local_models.py: the newest release with a file for every platform, the model's file of its
    quantization; with --install, installed for the app and tried (a summary)."""
    s = local.stand_in
    archive = s.files[f'/ggml-org/llama.cpp/releases/download/{RELEASE}/{ARCHIVE}']
    vulkan = s.files[f'/ggml-org/llama.cpp/releases/download/{RELEASE}/{VULKAN_ARCHIVE}']
    others = {name: f'for {key}'.encode() for key, (_, name) in FILES.items()
              if name not in (ARCHIVE, VULKAN_ARCHIVE)}  # (only hashed)
    for name, data in others.items():
        s.files[f'/ggml-org/llama.cpp/releases/download/{RELEASE}/{name}'] = data
    s.json['/repos/ggml-org/llama.cpp/releases?per_page=20'] = [
        {'tag_name': 'b10000', 'assets': [{'name': 'llama-b10000-bin-ubuntu-x64.tar.gz'}]},  # (not all there yet)
        {'tag_name': RELEASE, 'assets': [{'name': n} for n in [ARCHIVE, VULKAN_ARCHIVE, *others,
                                                                'cudart-llama-bin-win.zip']]},
    ]
    model = s.files[f'/{REPO}/resolve/{REVISION}/{GGUF}']
    s.json[f'/api/models/{REPO}/revision/main?blobs=true'] = {'sha': REVISION, 'siblings': [
        {'rfilename': 'README.md', 'size': 10},
        {'rfilename': GGUF, 'size': len(model), 'lfs': {'sha256': sha(model), 'size': len(model)}},
        {'rfilename': 'Qwen3-4B-Instruct-2507-Q8_0.gguf', 'size': 9, 'lfs': {'sha256': '1' * 64, 'size': 9}}]}
    catalog = tmp_path / 'local_models.json'
    catalog.write_text(json.dumps(unpinned_catalog(local.catalog, model=True, llama=True).model_dump(mode='json')))
    await RUNTIME.stop_all()
    done = await asyncio.to_thread(subprocess.run, [
        sys.executable, str(TESTS.parent / 'tools' / 'pin_local_models.py'), '--api', s.url, '--github', s.url,
        '--endpoint', s.url, '--catalog', str(catalog), '--install', '--models-dir', str(tmp_path / 'pinned')],
        capture_output=True, text=True, timeout=120, env={**os.environ, 'FAKE_CARDS': CARDS})
    assert done.returncode == 0, done.stderr + done.stdout
    out = done.stdout
    missing = ', '.join(platform_name(k) for k in FILES if k != 'linux-x64')
    assert f'release b10000: no file for {missing}, skipped' in out
    assert f'this computer\'s, {platform_name(HERE)}, runs: version: 9999 (fake); options: --no-webui, --alias, ' \
           '--parallel' in out
    assert f'this computer\'s, {platform_name(VULKAN)}, runs: version: 9999 (fake)' in out
    assert 'graphics cards found: Intel(R) Graphics (RPL-P) · 15.6 GB of memory; NVIDIA GeForce RTX 3060 · 12 GB ' \
           'of memory' in out
    assert 'a summary in' in out and 'Mira asks for Brann' in out
    written = json.loads(catalog.read_text())
    llama = written['llama_cpp']
    assert llama['release'] == RELEASE
    assert llama['builds'][HERE] == {'pattern': FILES[HERE][0], 'file': ARCHIVE, 'size': len(archive),
                                     'sha256': sha(archive)}  # (this computer's: unpacked, and tried)
    assert llama['builds'][VULKAN]['sha256'] == sha(vulkan)
    for key, (_, name) in FILES.items():
        if name not in (ARCHIVE, VULKAN_ARCHIVE):
            assert llama['builds'][key]['sha256'] == sha(f'for {key}'.encode())
    assert written['models'][0]['revision'] == REVISION
    assert written['models'][0]['file'] == {'path': GGUF, 'size': len(model), 'sha256': sha(model)}
    assert f'"file": {{"path": "{GGUF}"' in catalog.read_text()  # (a line per file)
    assert (tmp_path / 'pinned' / 'local' / 'qwen3-4b-instruct-2507' / GGUF).read_bytes() == model


async def test_pinning_the_builds_added(local, tmp_path):
    """--builds: the builds of llama.cpp the file lists but hasn't recorded (here, for graphics cards), of its
    release: the rest as it is; this computer's tried, with the cards it finds. --install --vulkan --card: the models
    tried on that card."""
    s = local.stand_in
    vulkan = s.files[f'/ggml-org/llama.cpp/releases/download/{RELEASE}/{VULKAN_ARCHIVE}']
    other = next(k for k in FILES if k.endswith('-vulkan') and k != VULKAN)
    s.files[f'/ggml-org/llama.cpp/releases/download/{RELEASE}/{FILES[other][1]}'] = b'for the other'
    s.json[f'/repos/ggml-org/llama.cpp/releases/tags/{RELEASE}'] = {'tag_name': RELEASE, 'assets': [
        {'name': name} for _, name in FILES.values()]}
    model = s.files[f'/{REPO}/resolve/{REVISION}/{GGUF}']
    s.json[f'/api/models/{REPO}/revision/main?blobs=true'] = {'sha': REVISION, 'siblings': [
        {'rfilename': GGUF, 'size': len(model), 'lfs': {'sha256': sha(model), 'size': len(model)}}]}
    before = local.catalog.model_dump(mode='json')
    for key in (VULKAN, other):  # (listed: not recorded)
        before['llama_cpp']['builds'][key] = {'pattern': FILES[key][0], 'file': '', 'size': 0, 'sha256': ''}
    catalog = tmp_path / 'local_models.json'
    catalog.write_text(json.dumps(before))
    tool = [sys.executable, str(TESTS.parent / 'tools' / 'pin_local_models.py'), '--api', s.url, '--github', s.url,
            '--endpoint', s.url, '--catalog', str(catalog), '--models-dir', str(tmp_path / 'pinned')]

    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([*tool, *args], capture_output=True, text=True, timeout=120,
                              env={**os.environ, 'FAKE_CARDS': CARDS})

    await RUNTIME.stop_all()
    done = await asyncio.to_thread(run, '--builds')
    assert done.returncode == 0, done.stderr + done.stdout
    assert f'this computer\'s, {platform_name(VULKAN)}, runs: version: 9999 (fake)' in done.stdout
    assert 'graphics cards found: Intel(R) Graphics (RPL-P) · 15.6 GB of memory; NVIDIA GeForce RTX 3060' in done.stdout
    written = json.loads(catalog.read_text())
    builds = written['llama_cpp']['builds']
    assert builds[VULKAN] == {'pattern': FILES[VULKAN][0], 'file': VULKAN_ARCHIVE, 'size': len(vulkan),
                              'sha256': sha(vulkan)}
    assert builds[other]['sha256'] == sha(b'for the other')
    assert {k: b for k, b in builds.items() if k not in (VULKAN, other)} == {
        k: b for k, b in before['llama_cpp']['builds'].items() if k not in (VULKAN, other)}  # (as they were)
    assert written['llama_cpp']['release'] == RELEASE and written['models'] == before['models']
    assert list(builds) == list(before['llama_cpp']['builds'])  # (in their order)

    again = await asyncio.to_thread(run, '--builds')
    assert again.returncode == 0 and 'Every build listed is recorded' in again.stdout

    tried = await asyncio.to_thread(run, '--add', 'qwen3-4b-instruct-2507', '--install', '--vulkan', '--card',
                                    'NVIDIA GeForce RTX 3060')
    assert tried.returncode == 0, tried.stderr + tried.stdout
    assert 'on NVIDIA GeForce RTX 3060 · 12 GB of memory' in tried.stdout and 'a summary in' in tried.stdout
    gguf = tmp_path / 'pinned' / 'local' / 'qwen3-4b-instruct-2507' / GGUF
    args = records(gguf, 'starts')[-1]['args']
    assert args[args.index('--device') + 1] == 'Vulkan1'


def pin_tool():
    """tools/pin_local_models.py, as a module (its functions)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location('pin_local_models', TESTS.parent / 'tools' / 'pin_local_models.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_files_of_a_quantization():
    tool = pin_tool()
    assert tool.of_quantization('Qwen_Qwen3.5-4B-Q6_K.gguf', 'Q6_K')
    assert not tool.of_quantization('Qwen_Qwen3.5-4B-Q6_K_L.gguf', 'Q6_K')  # (another one: Q8_0 inside)
    assert tool.of_quantization('Qwen3-4B-Instruct-2507-Q4_K_M.gguf', 'Q4_K_M')
    assert tool.of_quantization('sub/qwen3-4b-instruct-2507-q4_k_m.gguf', 'Q4_K_M')  # (in a folder, any case)
    assert not tool.of_quantization('mmproj-Qwen3.5-4B-Q8_0.gguf', 'Q8_0')  # (reads pictures)
    assert not tool.of_quantization('Qwen3.5-4B-IQ4_XS.gguf', 'Q4_K_M')
    assert not tool.of_quantization('Qwen3.5-4B-Q8_0.gguf.part1of2', 'Q8_0')
    keys = [m['key'] for m in tool.MODELS]
    assert len(set(keys)) == len(keys)
    for model in tool.MODELS:  # (each a catalog entry, once pinned)
        local_models.LocalModel.model_validate(model)


async def test_adding_models(local, tmp_path):
    """--add: those models pinned and offered after the others, llama.cpp and the others as they are (GitHub isn't
    asked); --install tries only them. --list says which are offered; --remove takes one away."""
    s = local.stand_in
    repo, revision = 'bartowski/Qwen_Qwen3.5-4B-GGUF', 'c' * 40
    q6, q6_l = os.urandom(200_000), os.urandom(1000)
    s.files[f'/{repo}/resolve/{revision}/Qwen_Qwen3.5-4B-Q6_K.gguf'] = q6
    s.json[f'/api/models/{repo}/revision/main?blobs=true'] = {'sha': revision, 'siblings': [
        {'rfilename': 'Qwen_Qwen3.5-4B-Q6_K_L.gguf', 'size': len(q6_l), 'lfs': {'sha256': sha(q6_l), 'size': 1000}},
        {'rfilename': 'Qwen_Qwen3.5-4B-Q6_K.gguf', 'size': len(q6), 'lfs': {'sha256': sha(q6), 'size': len(q6)}},
        {'rfilename': 'mmproj-Qwen_Qwen3.5-4B-f16.gguf', 'size': 5, 'lfs': {'sha256': '2' * 64, 'size': 5}}]}
    catalog = tmp_path / 'local_models.json'
    catalog.write_text(json.dumps(local.catalog.model_dump(mode='json')))  # (llama.cpp and Qwen3 4B, pinned)
    before = json.loads(catalog.read_text())
    tool = [sys.executable, str(TESTS.parent / 'tools' / 'pin_local_models.py'), '--api', s.url, '--github', s.url,
            '--endpoint', s.url, '--catalog', str(catalog), '--models-dir', str(tmp_path / 'pinned')]

    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([*tool, *args], capture_output=True, text=True, timeout=120)

    listed = await asyncio.to_thread(run, '--list')
    assert listed.returncode == 0, listed.stderr
    assert 'qwen3-4b-instruct-2507           Qwen3 4B Instruct 2507 · Q4_K_M (pinned' in listed.stdout
    assert 'qwen3.5-4b-q6_k                  Qwen3.5 4B · Q6_K (about 3.8 GB)' in listed.stdout

    await RUNTIME.stop_all()
    s.asked.clear()
    done = await asyncio.to_thread(run, '--add', 'qwen3.5-4b-q6_k', '--install')
    assert done.returncode == 0, done.stderr + done.stdout
    assert not any(path.startswith('/repos/') for path, _ in s.asked)  # (llama.cpp: as it was)
    written = json.loads(catalog.read_text())
    assert written['llama_cpp'] == before['llama_cpp'] and written['models'][0] == before['models'][0]
    added = written['models'][1]
    assert (added['key'], added['repo'], added['quantization'], added['revision']) == (
        'qwen3.5-4b-q6_k', repo, 'Q6_K', revision)
    assert added['file'] == {'path': 'Qwen_Qwen3.5-4B-Q6_K.gguf', 'size': len(q6), 'sha256': sha(q6)}  # (not _L)
    assert local_models.load_catalog(catalog).model('qwen3.5-4b-q6_k').pinned
    assert done.stdout.count('Installing ') == 1 and 'Installing Qwen3.5 4B · Q6_K · ' in done.stdout
    assert 'loaded in' in done.stdout and 'a summary in' in done.stdout
    assert (tmp_path / 'pinned' / 'local' / 'qwen3.5-4b-q6_k' / 'Qwen_Qwen3.5-4B-Q6_K.gguf').read_bytes() == q6

    await RUNTIME.stop_all()
    again = await asyncio.to_thread(run, '--add', 'qwen3.5-4b-q6_k', '--install')  # (tried again: not downloaded)
    assert again.returncode == 0, again.stderr + again.stdout
    assert 'Installing ' not in again.stdout and 'Qwen3.5 4B · Q6_K · 0 MB: already installed' in again.stdout
    assert 'a summary in' in again.stdout

    unknown = await asyncio.to_thread(run, '--add', 'qwen9-huge')
    assert unknown.returncode != 0 and 'Unknown: qwen9-huge' in unknown.stderr

    removed = await asyncio.to_thread(run, '--remove', 'qwen3.5-4b-q6_k')
    assert removed.returncode == 0, removed.stderr
    assert [m['key'] for m in json.loads(catalog.read_text())['models']] == ['qwen3-4b-instruct-2507']
    last = await asyncio.to_thread(run, '--remove', 'qwen3-4b-instruct-2507')
    assert last.returncode != 0 and 'one model at least' in last.stderr
