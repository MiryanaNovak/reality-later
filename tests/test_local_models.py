"""Local models (local_models.py): llama.cpp and a model downloaded and checked, llama.cpp's server started when a
Local model connection is called, and stopped when idle; with a stand-in for GitHub and Hugging Face, and one for
llama.cpp (fake_llama_server.py)."""
import asyncio
import hashlib
import io
import json
import os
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
    RUNTIME, Catalog, DownloadError, LocalConnection, fetch, platform_key, platform_name, unpack,
)
from rpapp.ui.app import build_root

TESTS = Path(__file__).parent
RELEASE = 'b9999'
ARCHIVE = f'llama-{RELEASE}-bin-ubuntu-x64.tar.gz'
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
    """The stand-in for llama-server, as an executable script."""
    return f'#!{sys.executable}\n'.encode() + (TESTS / 'fake_llama_server.py').read_bytes()


def tar_gz(members: dict[str, tuple[bytes, int]]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w:gz') as t:
        for name, (data, mode) in members.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), mode
            t.addfile(info, io.BytesIO(data))
    return out.getvalue()


def release_archive(server: bytes | None = None) -> bytes:
    """llama.cpp's release for Linux, as the stand-in's: the server program deep inside, with a library."""
    folder = f'llama-{RELEASE}/build/bin'
    return tar_gz({f'{folder}/llama-server': (server if server is not None else fake_server_program(), 0o755),
                   f'{folder}/libggml.so': (b'\x7fELF fake library', 0o644)})


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pinned_catalog(archive: bytes, model: bytes) -> Catalog:
    builds = {key: {'pattern': p, 'file': f, 'size': 1, 'sha256': '0' * 64} for key, p, f in (
        ('windows-x64', r'-bin-win-cpu-x64\.zip$', f'llama-{RELEASE}-bin-win-cpu-x64.zip'),
        ('macos-arm64', r'-bin-macos-arm64\.(tar\.gz|zip)$', f'llama-{RELEASE}-bin-macos-arm64.tar.gz'))}
    builds[platform_key()] = {'pattern': r'-bin-ubuntu-x64\.(tar\.gz|zip)$', 'file': ARCHIVE, 'size': len(archive),
                              'sha256': sha(archive)}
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
    archive, model = release_archive(), os.urandom(300_000)
    stand_in.files[f'/ggml-org/llama.cpp/releases/download/{RELEASE}/{ARCHIVE}'] = archive
    stand_in.files[f'/{REPO}/resolve/{REVISION}/{GGUF}'] = model
    pinned = pinned_catalog(archive, model)
    saved = RUNTIME.models_dir, RUNTIME.github, RUNTIME.sources, RUNTIME.catalog
    RUNTIME.setup(tmp_path / 'models')
    RUNTIME.github, RUNTIME.sources, RUNTIME.catalog = stand_in.url, {'huggingface': stand_in.url}, lambda: pinned
    yield SimpleNamespace(catalog=pinned, model=pinned.models[0], models=tmp_path / 'models', stand_in=stand_in,
                          gguf=tmp_path / 'models' / 'local' / 'qwen3-4b-instruct-2507' / GGUF)
    await RUNTIME.stop_all()
    RUNTIME.downloads.clear()
    RUNTIME.problems.clear()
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

    shipped = local_models.catalog()
    assert set(shipped.llama_cpp.builds) == {'linux-x64', 'windows-x64', 'macos-arm64', 'macos-x64'}
    [model] = shipped.models
    assert (model.key, model.repo, model.quantization) == (
        'qwen3-4b-instruct-2507', 'lmstudio-community/Qwen3-4B-Instruct-2507-GGUF', 'Q4_K_M')
    assert model.label.startswith('Qwen3 4B Instruct 2507 · ') and model.label.endswith(' GB')  # (pinned or not)
    assert LocalConnection(name='Local').model == model.key  # (the first, for a new connection)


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


async def test_download_then_replies(local):
    model = local.model
    assert RUNTIME.state(model) == 'missing' and RUNTIME.to_download(model) == local.catalog.llama_cpp.build(
        platform_key()).size + model.file.size
    await RUNTIME.install(model)
    assert RUNTIME.state(model) == 'installed' and RUNTIME.to_download(model) == 0
    program = local.models / 'llama.cpp' / f'{RELEASE}-{platform_key()}'
    info = json.loads((program / 'installed.json').read_text())
    assert info['server'] == f'llama-{RELEASE}/build/bin/llama-server' and info['version'] == 'version: 9999 (fake)'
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
    assert start['cwd'] == str(program / f'llama-{RELEASE}' / 'build' / 'bin')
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


async def test_unloaded_when_idle(local, monkeypatch):
    monkeypatch.setattr(local_models, 'IDLE_CHECK', 0.05)
    monkeypatch.setattr(local_models, 'MIN_IDLE', 0.2)
    await RUNTIME.install(local.model)
    connection = LocalConnection(name='Local', idle_minutes=1)
    await connection.generate([Message(role='user', content='Hi.')])
    server = RUNTIME.running(local.model)
    assert server is not None and server.idle_seconds == 60
    server.idle_seconds = 0.2
    for _ in range(100):
        await asyncio.sleep(0.05)
        if RUNTIME.running(local.model) is None:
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
    local.stand_in.files[path] = tar_gz({'readme.txt': (b'hi', 0o644)})
    pinned = pinned_catalog(local.stand_in.files[path], b'')
    pinned.models = local.catalog.models
    RUNTIME.catalog = lambda: pinned
    (local.models / 'llama.cpp' / 'downloads' / f'{ARCHIVE}.partial').unlink(missing_ok=True)
    with pytest.raises(DownloadError, match=f'{ARCHIVE} has no llama-server in it'):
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
    others = {'llama-b9999-bin-win-cpu-x64.zip': b'windows', 'llama-b9999-bin-macos-arm64.tar.gz': b'mac arm',
              'llama-b9999-bin-macos-x64.tar.gz': b'mac intel'}
    for name, data in others.items():
        s.files[f'/ggml-org/llama.cpp/releases/download/{RELEASE}/{name}'] = data
    s.json['/repos/ggml-org/llama.cpp/releases?per_page=20'] = [
        {'tag_name': 'b10000', 'assets': [{'name': 'llama-b10000-bin-ubuntu-x64.tar.gz'}]},  # (not all there yet)
        {'tag_name': RELEASE, 'assets': [{'name': n} for n in [ARCHIVE, *others, 'cudart-llama-bin-win.zip']]},
    ]
    model = s.files[f'/{REPO}/resolve/{REVISION}/{GGUF}']
    s.json[f'/api/models/{REPO}/revision/main?blobs=true'] = {'sha': REVISION, 'siblings': [
        {'rfilename': 'README.md', 'size': 10},
        {'rfilename': GGUF, 'size': len(model), 'lfs': {'sha256': sha(model), 'size': len(model)}},
        {'rfilename': 'Qwen3-4B-Instruct-2507-Q8_0.gguf', 'size': 9, 'lfs': {'sha256': '1' * 64, 'size': 9}}]}
    catalog = tmp_path / 'local_models.json'
    catalog.write_text(local_models.CATALOG.read_text())
    await RUNTIME.stop_all()
    done = await asyncio.to_thread(subprocess.run, [
        sys.executable, str(TESTS.parent / 'tools' / 'pin_local_models.py'), '--api', s.url, '--github', s.url,
        '--endpoint', s.url, '--catalog', str(catalog), '--install', '--models-dir', str(tmp_path / 'pinned')],
        capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr + done.stdout
    out = done.stdout
    assert 'release b10000: no file for Windows (x64), macOS (arm64), macOS (x64), skipped' in out
    assert 'this computer\'s runs: version: 9999 (fake); options: --no-webui, --alias, --parallel' in out
    assert 'a summary in' in out and 'Mira asks for Brann' in out
    written = json.loads(catalog.read_text())
    llama = written['llama_cpp']
    assert llama['release'] == RELEASE
    assert llama['builds']['linux-x64'] == {'pattern': r'-bin-ubuntu-x64\.(tar\.gz|zip)$', 'file': ARCHIVE,
                                            'size': len(archive), 'sha256': sha(archive)}
    assert llama['builds']['windows-x64']['sha256'] == sha(b'windows')
    assert written['models'][0]['revision'] == REVISION
    assert written['models'][0]['file'] == {'path': GGUF, 'size': len(model), 'sha256': sha(model)}
    assert f'"file": {{"path": "{GGUF}"' in catalog.read_text()  # (a line per file)
    assert (tmp_path / 'pinned' / 'local' / 'qwen3-4b-instruct-2507' / GGUF).read_bytes() == model
