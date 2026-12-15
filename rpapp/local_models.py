"""Local models: AI models run on this computer, by llama.cpp, for a Local model connection (LocalConnection).

What it takes, downloaded from the connection's page into the models folder (paths.Places.models), once:

    llama.cpp       the program that runs the models: its ready-made build for this computer (Linux x64,
                    Windows x64, macOS), from its releases on GitHub, unpacked; the one for the processor (CPU),
                    or, on Linux and Windows, the one for graphics cards (Vulkan), as the connection says
                        <models>/llama.cpp/<release>-<platform>/          (linux-x64, windows-x64...)
                        <models>/llama.cpp/<release>-<platform>-vulkan/   (linux-x64-vulkan, windows-x64-vulkan)
    the model       one file (GGUF), from Hugging Face (or its mirror, as for vector search's models)
                        <models>/local/<key>/<file>.gguf

local_models.json, beside this file, says which: llama.cpp's release and, for each platform, its file; each
model's repository, version and file; each with its size and SHA-256, recorded by tools/pin_local_models.py. A
file that isn't exactly the one recorded is refused, wherever it came from. An interrupted download goes on
where it stopped, the next time. Once unpacked, llama.cpp is tried (--version): if it can't run here, it says
why, before anything else is downloaded.

Running it
----------
When a call comes (LocalConnection), llama.cpp's server is started with the model (LocalModels.use()): on
127.0.0.1, on a free port, with a random key (other programs on the computer can't use it), and the
connection's context size and threads; one request at a time. On a graphics card (runs_on 'vulkan'): the
Vulkan build, with --device, the card the connection names (its name kept beside its number, which can change:
found again by its name); llama.cpp puts as much of the model on it as its memory holds (its --fit), the rest
on the processor. Which cards there are, llama.cpp's Vulkan build says (--list-devices: cards()). The call waits until the model is loaded. The
server is stopped once it's been idle for the connection's idle time (its memory freed), when the app quits,
or to start it again with other settings; if it stopped by itself (crashed), the next call starts it again.
What it printed is kept in <models>/llama.cpp/server.log, for when something goes wrong.

Thinking is turned off (chat_template_kwargs, which llama.cpp passes to the model's chat template), unless the
connection says otherwise: on a processor, it takes long.
"""
from __future__ import annotations

import asyncio
import errno
import functools
import hashlib
import json
import logging
import os
import platform
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import time
import zipfile
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Literal

import httpx
from pydantic import BaseModel, Field

from .connections import (
    ContinueLast, GenerationParams, Message, ModelError, ModelInfo, OpenAIStyleConnection, register,
)

log = logging.getLogger(__name__)

CATALOG = Path(__file__).parent / 'local_models.json'
INSTALLED = 'installed.json'   # in a folder, once its files are checked
CHUNK = 1 << 16                # bytes read at a time when downloading
GITHUB = 'https://github.com'  # llama.cpp's files: <GITHUB>/<repo>/releases/download/<release>/<file>
START_SECONDS = 300            # for the server to load its model, at most
STOP_SECONDS = 10              # for it to stop, before it's killed
IDLE_CHECK = 15                # seconds between checks for idle servers
MIN_IDLE = 60                  # seconds a server stays loaded unused, at least
SERVER = {'win32': 'llama-server.exe'}.get(sys.platform, 'llama-server')


# --- the catalog --------------------------------------------------------------------------------------

class PinnedFile(BaseModel):
    path: str = ''    # ('': not recorded yet)
    size: int = 0
    sha256: str = ''

    @property
    def pinned(self) -> bool:
        return bool(self.path and self.size and self.sha256)


class Build(BaseModel):
    """llama.cpp's ready-made build for one platform."""
    pattern: str        # its file's name, among the release's (tools/pin_local_models.py)
    file: str = ''
    size: int = 0
    sha256: str = ''


class LlamaCpp(BaseModel):
    repo: str
    release: str = ''   # its tag ('b7123'): '' until pinned
    builds: dict[str, Build]

    def build(self, platform_key: str) -> Build | None:
        build = self.builds.get(platform_key)
        return build if build and self.release and build.file and build.size and build.sha256 else None


class LocalModel(BaseModel):
    key: str
    name: str
    about: str = ''
    license: str
    repo: str                  # on Hugging Face
    quantization: str          # which of its files: Q4_K_M...
    revision: str = ''         # the exact version (a commit): '' until pinned
    file: PinnedFile = Field(default_factory=PinnedFile)
    approx_mb: int
    memory_gb: float           # about what it needs, running (with a context of 8192)

    @property
    def pinned(self) -> bool:
        return bool(self.revision) and self.file.pinned

    @property
    def megabytes(self) -> int:
        return round(self.file.size / 1_000_000) if self.file.size else self.approx_mb

    @property
    def label(self) -> str:
        """'Qwen3 4B Instruct 2507 · Q4_K_M · 2.5 GB': the same model may be offered in several quantizations."""
        return f'{self.name} · {self.quantization} · {size_text(self.megabytes)}'


class Catalog(BaseModel):
    llama_cpp: LlamaCpp
    models: list[LocalModel]

    def model(self, key: str) -> LocalModel | None:
        return next((m for m in self.models if m.key == key), None)


def load_catalog(path: Path = CATALOG) -> Catalog:
    return Catalog.model_validate(json.loads(Path(path).read_text(encoding='utf-8')))


@functools.cache
def catalog() -> Catalog:
    return load_catalog()


def size_text(megabytes: float) -> str:
    return f'{megabytes / 1000:.1f} GB' if megabytes >= 1000 else f'{megabytes:.0f} MB'


RunsOn = Literal['cpu', 'vulkan']
RUNS_ON: dict[str, str] = {'cpu': 'Processor (CPU)', 'vulkan': 'Graphics card (Vulkan)'}


def platform_key(system: str | None = None, machine: str | None = None) -> str:
    """This computer, as the catalog names llama.cpp's builds: 'linux-x64', 'windows-x64', 'macos-arm64'..."""
    system = system or sys.platform
    machine = (machine or platform.machine()).lower()
    arch = {'x86_64': 'x64', 'amd64': 'x64', 'arm64': 'arm64', 'aarch64': 'arm64'}.get(machine, machine)
    name = 'windows' if system.startswith('win') else 'macos' if system == 'darwin' else \
        'linux' if system.startswith('linux') else system
    return f'{name}-{arch}'


def build_key(runs_on: str = 'cpu', platform_key_: str | None = None) -> str:
    """The build of llama.cpp for this computer that runs on that: 'linux-x64', or 'linux-x64-vulkan'."""
    key = platform_key_ or platform_key()
    return f'{key}-vulkan' if runs_on == 'vulkan' else key


PLATFORM_NAMES = {'linux': 'Linux', 'windows': 'Windows', 'macos': 'macOS'}


def platform_name(key: str) -> str:
    """'Linux (x64)'; a Vulkan build's: 'Linux (x64), for graphics cards (Vulkan)'."""
    key, vulkan = (key[:-len('-vulkan')], True) if key.endswith('-vulkan') else (key, False)
    system, _, arch = key.partition('-')
    return f'{PLATFORM_NAMES.get(system, system)} ({arch})' + (', for graphics cards (Vulkan)' if vulkan else '')


# --- downloading --------------------------------------------------------------------------------------

class DownloadError(Exception):
    """The download failed or was refused, or llama.cpp can't run here: the message says why."""


async def fetch(client: httpx.AsyncClient, url: str, target: Path, size: int, sha256: str,
                progress: Callable[[int], None] | None = None) -> None:
    """Download `url` to `target`, checked: the bytes already there from an interrupted download are kept, and
    the rest asked for. `progress(bytes so far)`."""
    partial = target.with_name(target.name + '.partial')
    partial.parent.mkdir(parents=True, exist_ok=True)
    have = partial.stat().st_size if partial.is_file() else 0
    if have > size:
        partial.unlink()
        have = 0
    digest = await asyncio.to_thread(_digest_of, partial) if have else hashlib.sha256()
    headers = {'Range': f'bytes={have}-'} if have else {}
    name = target.name
    try:
        async with client.stream('GET', url, headers=headers) as answer:
            if answer.status_code == 206 and have:
                mode = 'ab'
            elif answer.status_code == 200:
                mode, have, digest = 'wb', 0, hashlib.sha256()
            elif answer.status_code == 416 and have == size:  # (all there already)
                mode = ''
            else:
                raise DownloadError(f'{name}: the server answered {answer.status_code} ({url})')
            if progress:
                progress(have)
            if mode:
                with open(partial, mode) as out:
                    async for chunk in answer.aiter_bytes(CHUNK):
                        out.write(chunk)
                        digest.update(chunk)
                        have += len(chunk)
                        if have > size:
                            break
                        if progress:
                            progress(have)
    except httpx.HTTPError as e:
        raise DownloadError(f'{name}: {e or type(e).__name__} ({url})') from None
    if have != size or digest.hexdigest() != sha256:
        if have >= size:  # (complete, and wrong: of no use to go on with)
            partial.unlink(missing_ok=True)
            raise DownloadError(f'{name} isn\'t the expected file (its size or SHA-256 differs): refused')
        raise DownloadError(f'{name}: the download stopped at {have / 1e6:.0f} of {size / 1e6:.0f} MB. Try again: '
                            'it goes on from there')
    os.replace(partial, target)


def _digest_of(path: Path) -> Any:
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            digest.update(chunk)
    return digest


def unpack(archive: Path, folder: Path) -> None:
    """A .zip or .tar.gz, into `folder`: nothing outside it, no links out of it."""
    folder.mkdir(parents=True, exist_ok=True)
    root = folder.resolve()
    try:
        if zipfile.is_zipfile(archive):  # (by what it is, whatever its name)
            with zipfile.ZipFile(archive) as z:
                for info in z.infolist():
                    target = (folder / info.filename).resolve()
                    if not target.is_relative_to(root):
                        raise DownloadError(f'{archive.name}: "{info.filename}" would go outside its folder: '
                                            'refused')
                    z.extract(info, folder)
                    mode = (info.external_attr >> 16) & 0o777
                    if mode and not info.is_dir():
                        target.chmod(mode | stat.S_IRUSR | stat.S_IWUSR)
        else:
            with tarfile.open(archive) as t:
                t.extractall(folder, filter='data')
    except (zipfile.BadZipFile, tarfile.TarError) as e:
        raise DownloadError(f'{archive.name} can\'t be unpacked: {e}') from None


def find_server(folder: Path) -> Path | None:
    """llama.cpp's server program, wherever the archive put it."""
    found = sorted(folder.rglob(SERVER), key=lambda p: len(p.parts))
    return found[0] if found else None


def _child_options() -> dict[str, Any]:
    """For the programs started here: no console window on Windows; on Linux, stopped if the app dies."""
    if sys.platform == 'win32':
        return {'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0)}
    if sys.platform.startswith('linux'):
        return {'preexec_fn': _die_with_parent}
    return {}


def _die_with_parent() -> None:
    try:
        import ctypes
        import signal
        ctypes.CDLL('libc.so.6', use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    except Exception:
        pass


def _environment(folder: Path) -> dict[str, str]:
    """The program's libraries are beside it."""
    env = dict(os.environ)
    for name in ('LD_LIBRARY_PATH', 'DYLD_LIBRARY_PATH'):
        env[name] = os.pathsep.join(p for p in (str(folder), env.get(name, '')) if p)
    return env


def try_server(server: Path) -> tuple[str, list[str]]:
    """llama.cpp's version, and which of the options used here it knows (from its --help). DownloadError if it
    can't run on this computer: with what it said."""
    def run(option: str) -> subprocess.CompletedProcess:
        return subprocess.run([str(server), option], capture_output=True, text=True, timeout=60,
                              cwd=server.parent, env=_environment(server.parent), errors='replace',
                              **_child_options())
    try:
        version = run('--version')
        helped = run('--help') if version.returncode == 0 else version
    except (OSError, subprocess.SubprocessError) as e:
        raise DownloadError(f'llama.cpp can\'t run on this computer: {e}') from None
    said = (version.stdout + version.stderr).strip()
    if version.returncode != 0:
        raise DownloadError(f'llama.cpp can\'t run on this computer: {said[-500:] or f"error {version.returncode}"}')
    known = [option for option in OPTIONAL if option in helped.stdout + helped.stderr]
    return said.splitlines()[0] if said else '', known


OPTIONAL = ('--no-webui', '--alias', '--parallel')  # used only when this llama.cpp knows them


@dataclass(frozen=True)
class Card:
    """A graphics card llama.cpp's Vulkan build can use."""
    id: str          # 'Vulkan0': what --device takes (the number can change: a card added, a driver updated)
    name: str        # 'NVIDIA GeForce RTX 3060'
    memory_mb: int   # its memory (MiB; shared with the processor for one built in)
    free_mb: int

    @property
    def label(self) -> str:
        """'NVIDIA GeForce RTX 3060 · 12 GB of memory' (as cards are sold: 1 GB, 1024 MiB)."""
        gb = f'{self.memory_mb / 1024:.1f}'.removesuffix('.0')
        return f'{self.name} · {gb} GB of memory' if self.memory_mb >= 1024 else \
            f'{self.name} · {self.memory_mb} MB of memory'


CARD_LINE = re.compile(r'^\s*([A-Za-z][\w-]*\d+):\s+(.+?)\s+\((\d+) MiB, (\d+) MiB free\)\s*$')


def parse_cards(text: str) -> list[Card]:
    """From what --list-devices prints: "  Vulkan0: NVIDIA GeForce RTX 3060 (12288 MiB, 11800 MiB free)" (none:
    "  (none)")."""
    return [Card(m[1], m[2], int(m[3]), int(m[4])) for line in text.splitlines() if (m := CARD_LINE.match(line))]


def list_cards(server: Path) -> list[Card]:
    """The graphics cards this llama.cpp can use (DownloadError: it couldn't say)."""
    try:
        done = subprocess.run([str(server), '--list-devices'], capture_output=True, text=True, timeout=60,
                              cwd=server.parent, env=_environment(server.parent), errors='replace',
                              **_child_options())
    except (OSError, subprocess.SubprocessError) as e:
        raise DownloadError(f'llama.cpp couldn\'t look for graphics cards: {e}') from None
    if done.returncode != 0:
        said = (done.stdout + done.stderr).strip()
        raise DownloadError(f'llama.cpp couldn\'t look for graphics cards: {said[-400:] or done.returncode}')
    return parse_cards(done.stdout)


DRIVER = 'Is the card\'s Vulkan driver installed (on Linux, Mesa\'s mesa-vulkan-drivers, or NVIDIA\'s own)?'
FLATPAK_APP = 'io.github.MiryanaNovak.RealityLater'


def why_no_card(root: Path = Path('/'), environ: Any = None) -> str:
    """Why llama.cpp may find no graphics card, as far as the app can tell. On Linux, whether this process can
    reach one at all: its devices hidden (a systemd service's PrivateDevices=yes, a Flatpak without --device=dri),
    not allowed (its user not in the device's group, or added after it started), or kept out (a service's
    DevicePolicy=); else, the driver. (`root`, `environ`: the tests'.)"""
    if not sys.platform.startswith('linux'):
        return DRIVER
    env = os.environ if environ is None else environ
    service = bool(env.get('INVOCATION_ID'))  # (systemd sets it for the services it starts)
    nvidia = (root / 'proc/driver/nvidia/version').exists()  # (NVIDIA's own driver: its devices too)
    nodes = sorted((root / 'dev/dri').glob('renderD*')) + \
        [n for n in (root / 'dev/nvidiactl', root / 'dev/nvidia0') if nvidia and n.exists()]
    restart = 'then restart the app'
    allow = ('add DevicePolicy=closed and DeviceAllow=char-drm rw' + (' and DeviceAllow=char-nvidia-frontend rw'
                                                                         if nvidia else ''))
    if not nodes:
        if (root / '.flatpak-info').exists():
            return ('This Flatpak can\'t reach the graphics card: install its latest version (it asks for it), or '
                    f'allow it: flatpak override --user --device=dri {env.get("FLATPAK_ID", FLATPAK_APP)}.')
        if service:
            return ('The app runs as a system service that hides the computer\'s devices from it, the graphics card '
                    'included (PrivateDevices=yes in its unit). In the unit, set PrivateDevices=no (to keep the others '
                    f'hidden: {allow}), run systemctl daemon-reload, {restart}.')
        return ('The app sees no graphics card on this computer (no /dev/dri): no graphics driver is loaded, or the '
                'app runs where devices are hidden (a container).')
    failed: list[tuple[Path, int]] = []
    for node in nodes:
        try:
            _try_device(node)
        except OSError as e:
            failed.append((node, e.errno or 0))
        else:
            return f'The app can reach the graphics card, but llama.cpp finds none it can use. {DRIVER}'
    node, error = failed[0]
    if error == errno.EPERM:  # (kept out whatever the permissions: a service's, or a container's, device policy)
        return ((f'The app runs as a system service that isn\'t allowed to use the graphics card ({node}): in its '
                 f'unit, {allow}, run systemctl daemon-reload, {restart}.') if service else
                f'The app isn\'t allowed to use the graphics card ({node}): something keeps it out (a container?).')
    if error == errno.EACCES:  # (its permissions: the user, its groups)
        import grp
        import pwd
        info = node.stat()
        try:
            group = grp.getgrgid(info.st_gid).gr_name
        except KeyError:
            group = str(info.st_gid)
        try:
            user = pwd.getpwuid(os.getuid()).pw_name
            member = info.st_gid in os.getgrouplist(user, os.getgid())
        except KeyError:
            user, member = str(os.getuid()), False
        if member and info.st_gid not in os.getgroups():
            return (f'The app\'s user ({user}) is in the "{group}" group that may use the graphics card, but the app '
                    f'started before it joined: restart the app.')
        return (f'The app\'s user ({user}) isn\'t allowed to use the graphics card ({node}): add it to the "{group}" '
                f'group (sudo usermod -aG {group} {user}), {restart}.')
    return f'The app can\'t open the graphics card ({node}: {os.strerror(error)}).'


def _try_device(node: Path) -> None:
    """Opened and closed at once, as llama.cpp's driver would (OSError: it can't be)."""
    os.close(os.open(node, os.O_RDWR | getattr(os, 'O_CLOEXEC', 0)))


def pick_card(cards: Sequence[Card], card: str = '', card_name: str = '') -> Card | None:
    """The card a connection names: by its name (the same number first, of two alike), else its number; none
    named, the first. None: it isn't there (or there's none)."""
    if card_name:
        alike = [c for c in cards if c.name == card_name]
        return next((c for c in alike if c.id == card), alike[0] if alike else None)
    if card:
        return next((c for c in cards if c.id == card), None)
    return cards[0] if cards else None


# --- the installed files ------------------------------------------------------------------------------

def program_folder(models_dir: Path, llama: LlamaCpp, platform_key_: str) -> Path:
    return Path(models_dir) / 'llama.cpp' / f'{llama.release}-{platform_key_}'


def model_folder(models_dir: Path, model: LocalModel) -> Path:
    return Path(models_dir) / 'local' / model.key


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def installed_program(models_dir: Path, llama: LlamaCpp, platform_key_: str) -> dict:
    """What's recorded of llama.cpp installed for this computer ({} if it isn't: or another version is)."""
    build = llama.build(platform_key_)
    if build is None:
        return {}
    folder = program_folder(models_dir, llama, platform_key_)
    info = _read(folder / INSTALLED)
    if info.get('sha256') != build.sha256 or not (folder / info.get('server', '?')).is_file():
        return {}
    return info


def model_installed(models_dir: Path, model: LocalModel) -> bool:
    folder = model_folder(models_dir, model)
    target = folder / model.file.path
    return model.pinned and _read(folder / INSTALLED).get('sha256') == model.file.sha256 and \
        target.is_file() and target.stat().st_size == model.file.size


# --- what's going on ----------------------------------------------------------------------------------

@dataclass(eq=False)
class Download:
    """A model (and llama.cpp, if it isn't there yet) being downloaded."""
    model: LocalModel
    runs_on: str = 'cpu'      # which llama.cpp: for the processor, or graphics cards
    total: int = 0
    done: int = 0
    step: str = ''            # what's being downloaded: 'llama.cpp', the model's name; 'trying llama.cpp'
    task: asyncio.Task | None = None


@dataclass(eq=False)
class Server:
    """llama.cpp's server running, with a model."""
    model: LocalModel
    settings: tuple             # (context, threads, runs on, card): to start it again when they change
    process: subprocess.Popen
    port: int
    key: str
    busy: int = 0               # calls using it
    last_used: float = field(default_factory=time.monotonic)
    idle_seconds: float = 300

    @property
    def base_url(self) -> str:
        return f'http://127.0.0.1:{self.port}/v1'

    @property
    def alive(self) -> bool:
        return self.process.poll() is None


class LocalModels:
    """The local models of the app: their downloads, and their servers. One for the app (RUNTIME)."""

    def __init__(self) -> None:
        self.models_dir: Path | None = None
        self.github = GITHUB
        self.sources: dict[str, str] = {}   # (tests: other servers than Hugging Face's)
        self.downloads: dict[str, Download] = {}
        self.problems: dict[str, str] = {}  # by model: why the last download or start failed
        self.servers: dict[str, Server] = {}
        self.cards: dict[str, list[Card]] = {}  # by build: the graphics cards its llama.cpp found (find_cards())
        self._locks: dict[int, asyncio.Lock] = {}  # (by event loop: the tests run several)
        self._watcher: asyncio.Task | None = None
        self.catalog: Callable[[], Catalog] = catalog

    def setup(self, models_dir: Path) -> None:
        self.models_dir = Path(models_dir)

    # -- state

    def state(self, model: LocalModel, runs_on: str = 'cpu') -> Literal['unsupported', 'unpinned', 'downloading',
                                                                        'installed', 'missing']:
        """The model and the llama.cpp it runs with (for the processor, or graphics cards): 'unsupported', none
        for this computer; 'unpinned', not recorded yet (tools/pin_local_models.py)..."""
        llama, key = self.catalog().llama_cpp, build_key(runs_on)
        if self.downloads.get(model.key):
            return 'downloading'
        if llama.release and llama.builds.get(key) is None:
            return 'unsupported'
        if not model.pinned or llama.build(key) is None:
            return 'unpinned'
        return 'installed' if self.installed(model, runs_on) else 'missing'

    def offers(self, runs_on: str) -> bool:
        """Whether there's a llama.cpp for this computer that runs on that (recorded yet or not)."""
        return build_key(runs_on) in self.catalog().llama_cpp.builds

    def installed(self, model: LocalModel, runs_on: str = 'cpu') -> bool:
        return self.program_installed(runs_on) and self.models_dir is not None and \
            model_installed(self.models_dir, model)

    def program_installed(self, runs_on: str = 'cpu') -> bool:
        return self.models_dir is not None and \
            bool(installed_program(self.models_dir, self.catalog().llama_cpp, build_key(runs_on)))

    def to_download(self, model: LocalModel, runs_on: str = 'cpu') -> int:
        """Bytes to download for it: the model's, and llama.cpp's if it isn't there yet."""
        build = self.catalog().llama_cpp.build(build_key(runs_on))
        program = 0 if self.program_installed(runs_on) or build is None else build.size
        return program + (0 if self.models_dir and model_installed(self.models_dir, model) else model.file.size)

    async def find_cards(self, *, again: bool = False) -> list[Card]:
        """The graphics cards llama.cpp's Vulkan build finds here: asked once (`again`: asked again). DownloadError:
        that build isn't downloaded, or it couldn't say."""
        key = build_key('vulkan')
        if not again and key in self.cards:
            return self.cards[key]
        info = installed_program(self.models_dir, self.catalog().llama_cpp, key) if self.models_dir else {}
        if not info:
            raise DownloadError('llama.cpp\'s build for graphics cards isn\'t downloaded yet')
        folder = program_folder(self.models_dir, self.catalog().llama_cpp, key)
        self.cards[key] = await asyncio.to_thread(list_cards, folder / info['server'])
        return self.cards[key]

    # -- downloading

    def start_download(self, model: LocalModel, source: str = 'huggingface', runs_on: str = 'cpu') -> Download:
        """Download it, and the llama.cpp it runs with, in the background (the download of it already going, if
        one is)."""
        if (going := self.downloads.get(model.key)) is not None:
            return going
        state = self.downloads[model.key] = Download(model, runs_on)
        self.problems.pop(model.key, None)

        async def run() -> None:
            try:
                await self.install(model, source, state, runs_on=runs_on)
            except asyncio.CancelledError:
                pass
            except DownloadError as e:
                self.problems[model.key] = str(e)
            except Exception as e:  # (a disk full...)
                log.exception('Downloading %s failed', model.key)
                self.problems[model.key] = f'{e}'
            finally:
                self.downloads.pop(model.key, None)

        state.task = asyncio.create_task(run(), name=f'download {model.key}')
        return state

    def stop_download(self, model: LocalModel) -> None:
        if (going := self.downloads.get(model.key)) is not None and going.task:
            going.task.cancel()

    async def install(self, model: LocalModel, source: str = 'huggingface', state: Download | None = None, *,
                      runs_on: str = 'cpu', client: httpx.AsyncClient | None = None) -> None:
        """llama.cpp for this computer if it isn't there yet (tried at once), the one for the processor or for
        graphics cards, then the model: downloaded, checked."""
        from .embeddings import SOURCES
        if self.models_dir is None:
            raise DownloadError('Local models aren\'t set up in this app')
        llama, key = self.catalog().llama_cpp, build_key(runs_on)
        build = llama.build(key)
        if build is None:
            raise DownloadError(f'There\'s no ready-made llama.cpp for this computer ({platform_name(key)})'
                                if llama.release and key not in llama.builds else
                                f'llama.cpp{" for graphics cards" if runs_on == "vulkan" else ""} can\'t be '
                                'downloaded yet: its files\' fingerprints aren\'t recorded (tools/pin_local_models.py'
                                f'{" --builds" if runs_on == "vulkan" else ""})')
        if not model.pinned:
            raise DownloadError(f'{model.name} can\'t be downloaded yet: its file\'s fingerprint isn\'t recorded '
                                '(tools/pin_local_models.py)')
        state = state or Download(model, runs_on)
        need_program = not installed_program(self.models_dir, llama, key)
        state.total = (build.size if need_program else 0) + model.file.size
        owned = client is None
        client = client or httpx.AsyncClient(timeout=httpx.Timeout(30, read=120), follow_redirects=True)
        try:
            base = 0
            if need_program:
                state.step = 'llama.cpp'
                await self._install_program(client, llama, key, build, lambda n: setattr(state, 'done', n))
                base = build.size
            if not model_installed(self.models_dir, model):
                state.step = model.name
                site = self.sources.get(source) or SOURCES[source].url
                url = f'{site.rstrip("/")}/{model.repo}/resolve/{model.revision}/{model.file.path}'
                folder = model_folder(self.models_dir, model)
                (folder / INSTALLED).unlink(missing_ok=True)
                await fetch(client, url, folder / model.file.path, model.file.size, model.file.sha256,
                            lambda n: setattr(state, 'done', base + n))
                (folder / INSTALLED).write_text(json.dumps({'path': model.file.path, 'sha256': model.file.sha256},
                                                           indent=2), encoding='utf-8')
            state.done = state.total
        finally:
            if owned:
                await client.aclose()

    async def _install_program(self, client: httpx.AsyncClient, llama: LlamaCpp, key: str, build: Build,
                               progress: Callable[[int], None]) -> None:
        assert self.models_dir is not None
        home = Path(self.models_dir) / 'llama.cpp'
        archive = home / 'downloads' / build.file
        url = f'{self.github.rstrip("/")}/{llama.repo}/releases/download/{llama.release}/{build.file}'
        await fetch(client, url, archive, build.size, build.sha256, progress)
        folder = program_folder(self.models_dir, llama, key)
        partial = folder.with_name(folder.name + '.partial')
        shutil.rmtree(partial, ignore_errors=True)
        try:
            await asyncio.to_thread(unpack, archive, partial)
            server = find_server(partial)
            if server is None:
                raise DownloadError(f'{build.file} has no {SERVER} in it: refused')
            server.chmod(server.stat().st_mode | stat.S_IXUSR)
            version, known = await asyncio.to_thread(try_server, server)
            self.cards.pop(key, None)  # (its cards: asked again, of this one)
            (partial / INSTALLED).write_text(json.dumps({
                'file': build.file, 'sha256': build.sha256, 'server': server.relative_to(partial).as_posix(),
                'version': version, 'options': known}, indent=2), encoding='utf-8')
            shutil.rmtree(folder, ignore_errors=True)
            os.replace(partial, folder)
        except BaseException:
            shutil.rmtree(partial, ignore_errors=True)
            raise
        archive.unlink(missing_ok=True)
        for old in home.glob(f'*-{key}'):  # (other versions of it, for this computer)
            if old != folder and old.is_dir():
                shutil.rmtree(old, ignore_errors=True)

    async def uninstall(self, model: LocalModel) -> None:
        """Delete its file (and llama.cpp, once no model is left)."""
        if self.models_dir is None:
            return
        await self.unload(model)
        shutil.rmtree(model_folder(self.models_dir, model), ignore_errors=True)
        local = Path(self.models_dir) / 'local'
        if not local.is_dir() or not any(local.iterdir()):
            shutil.rmtree(Path(self.models_dir) / 'llama.cpp', ignore_errors=True)

    # -- running

    @asynccontextmanager
    async def use(self, connection: LocalConnection) -> AsyncIterator[Server]:
        """Its server, running (started if it isn't, with the connection's settings), while a call uses it."""
        server = await self._ensure(connection)
        try:
            yield server
        finally:
            server.busy -= 1
            server.last_used = time.monotonic()

    def running(self, model: LocalModel) -> Server | None:
        server = self.servers.get(model.key)
        return server if server is not None and server.alive else None

    async def unload(self, model: LocalModel) -> None:
        if (server := self.servers.pop(model.key, None)) is not None:
            await _stop(server)

    async def stop_all(self) -> None:
        servers, self.servers = list(self.servers.values()), {}
        for server in servers:
            await _stop(server)
        if self._watcher is not None:
            self._watcher.cancel()

    async def _ensure(self, connection: LocalConnection) -> Server:
        model = self.catalog().model(connection.model)
        if model is None:
            raise ModelError(f'"{connection.model}" isn\'t a model this version of the app knows: choose another '
                             f'one on the connection\'s page')
        if self.models_dir is None:
            raise ModelError('Local models aren\'t set up in this app')
        if not self.installed(model, connection.runs_on):
            program = 'llama.cpp for graphics cards' if connection.runs_on == 'vulkan' else 'llama.cpp'
            what = program if model_installed(self.models_dir, model) else model.name
            raise ModelError(f'{what} isn\'t downloaded yet: download it on the page of the connection '
                             f'"{connection.name}" (Connections)')
        card = ''
        if connection.runs_on == 'vulkan':
            card = (await self._card(connection)).id
        settings = (connection.context_window or DEFAULT_CONTEXT, connection.threads, connection.runs_on, card)
        async with self._locks.setdefault(id(asyncio.get_running_loop()), asyncio.Lock()):
            server = self.servers.get(model.key)
            if server is not None and (not server.alive or (server.settings != settings and not server.busy)):
                self.servers.pop(model.key, None)
                await _stop(server)  # (crashed, or to start again with the new settings)
                server = None
            if server is None:
                try:
                    server = await self._start(model, settings)
                except ModelError as e:
                    self.problems[model.key] = str(e)
                    raise
                self.problems.pop(model.key, None)
                self.servers[model.key] = server
            server.busy += 1
            server.idle_seconds = max(MIN_IDLE, connection.idle_minutes * 60)
            if self._watcher is None or self._watcher.done():
                self._watcher = asyncio.create_task(self._unload_idle(), name='local models: unload idle')
            return server

    async def _card(self, connection: LocalConnection) -> Card:
        """The graphics card the connection names (ModelError: there's none, or not that one)."""
        try:
            cards = await self.find_cards()
        except DownloadError as e:
            raise ModelError(str(e)) from None
        found = pick_card(cards, connection.card, connection.card_name)
        if found is None:
            self.cards.pop(build_key('vulkan'), None)  # (asked again next time: a card may come back)
            page = f'on the page of the connection "{connection.name}" (Connections)'
            if not cards:
                raise ModelError(f'llama.cpp finds no graphics card it can use (Vulkan). {why_no_card()} Or choose '
                                 f'the processor {page}.')
            raise ModelError(f'The graphics card "{connection.card_name or connection.card}" isn\'t found: choose '
                             f'one of those there are ({", ".join(c.name for c in cards)}) {page}')
        return found

    async def _start(self, model: LocalModel, settings: tuple) -> Server:
        assert self.models_dir is not None
        context, threads, runs_on, card = settings
        llama, key = self.catalog().llama_cpp, build_key(runs_on)
        folder = program_folder(self.models_dir, llama, key)
        info = installed_program(self.models_dir, llama, key)
        program = folder / info['server']
        port, secret = free_port(), secrets.token_urlsafe(24)
        options = set(info.get('options') or [])
        args = [str(program), '-m', str(model_folder(self.models_dir, model) / model.file.path),
                '--host', '127.0.0.1', '--port', str(port), '-c', str(context), '--api-key', secret]
        args += ['--parallel', '1'] if '--parallel' in options else []
        args += ['--alias', model.name] if '--alias' in options else []
        args += ['--no-webui'] if '--no-webui' in options else []
        args += ['-t', str(threads)] if threads else []
        args += ['--device', card] if card else []  # (as much of it on the card as fits: llama.cpp's --fit)
        log_path = Path(self.models_dir) / 'llama.cpp' / 'server.log'
        with open(log_path, 'wb') as log_file:
            try:
                process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=log_file, stderr=subprocess.STDOUT,
                                           cwd=program.parent, env=_environment(program.parent), **_child_options())
            except OSError as e:
                raise ModelError(f'llama.cpp didn\'t start: {e}') from None
        server = Server(model, settings, process, port, secret)
        started = time.monotonic()
        async with httpx.AsyncClient() as http:
            while True:
                if not server.alive:
                    if card:
                        self.cards.pop(key, None)  # (the card gone, perhaps: asked again next time)
                    raise ModelError(f'llama.cpp stopped while loading {model.name}: {_tail(log_path)}')
                try:
                    answer = await http.get(f'http://127.0.0.1:{port}/health', timeout=2,
                                            headers={'Authorization': f'Bearer {secret}'})
                    if answer.status_code == 200:
                        return server
                except httpx.HTTPError:
                    pass
                if time.monotonic() - started > START_SECONDS:
                    await _stop(server)
                    raise ModelError(f'llama.cpp took more than {START_SECONDS // 60} minutes to load {model.name}: '
                                     f'stopped. {_tail(log_path)}')
                await asyncio.sleep(0.25)

    async def _unload_idle(self) -> None:
        while self.servers:
            await asyncio.sleep(IDLE_CHECK)
            now = time.monotonic()
            for key, server in list(self.servers.items()):
                if not server.alive or (not server.busy and now - server.last_used > server.idle_seconds):
                    self.servers.pop(key, None)
                    await _stop(server)


RUNTIME = LocalModels()


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


async def _stop(server: Server) -> None:
    if server.alive:
        server.process.terminate()
        try:
            await asyncio.wait_for(asyncio.to_thread(server.process.wait), STOP_SECONDS)
        except asyncio.TimeoutError:
            server.process.kill()
            await asyncio.to_thread(server.process.wait)


def _tail(path: Path, lines: int = 6) -> str:
    """The end of what the server printed (its last lines say why it stopped)."""
    try:
        text = path.read_text(encoding='utf-8', errors='replace').strip()
    except OSError:
        return ''
    found = [line.strip() for line in text.splitlines() if line.strip()][-lines:]
    return ' / '.join(found)[-600:]


# --- the connection ------------------------------------------------------------------------------------

DEFAULT_CONTEXT = 8192


def _default_model() -> str:
    """A new connection's: the first model of the catalog the app runs with."""
    try:
        return RUNTIME.catalog().models[0].key
    except (OSError, ValueError, IndexError):
        return ''


@register
class LocalConnection(OpenAIStyleConnection):
    """A model run on this computer by llama.cpp (see the notes at the top): downloaded from the connection's page."""
    kind: Literal['local'] = 'local'
    display_name: ClassVar[str] = 'Local model (on this computer)'

    model: str = Field(default_factory=_default_model)  # its key in local_models.json
    context_window: int | None = DEFAULT_CONTEXT         # what llama.cpp is started with
    base_url: str = ''                                   # (the server's own, when it runs)
    threads: int | None = None                           # of the processor: None, llama.cpp's choice
    runs_on: RunsOn = 'cpu'                              # which llama.cpp: for the processor, or graphics cards
    card: str = ''                                       # on a graphics card: which ('Vulkan1'; '': the first)
    card_name: str = ''                                  # and its name, to find it again if its number changes
    idle_minutes: int = Field(5, ge=1, le=1440)          # unloaded after that long unused
    thinking: bool = False                               # for models that can think: let them (slower)
    timeout: float = 600                                 # a processor is slow, and calls wait their turn

    def _body(self, messages: Sequence[Message], params: GenerationParams | None, *,
              continue_last: ContinueLast = False) -> dict[str, Any]:
        body = {**super()._body(messages, params), 'stream_options': {'include_usage': True}}
        body.pop('model', None)  # (one model per server)
        if continue_last:  # llama.cpp goes on with the last message: its answer, or its thinking
            part = 'reasoning_content' if continue_last == 'prefill' and self.thinking else 'content'
            if part == 'reasoning_content':  # (a prefill, for a model that thinks: the start of its thinking)
                last = body['messages'][-1]
                started = re.sub(r'^\s*<think>\s*', '', last.get('content') or '')  # (its template adds that)
                body['messages'][-1] = {**last, 'content': '', 'reasoning_content': started}
            body.update(continue_final_message=part, add_generation_prompt=False)
        if not self.thinking:
            body['chat_template_kwargs'] = {'enable_thinking': False}
        return body

    def thinks_first(self) -> bool:
        return self.thinking

    def reasoning_on(self, *, background: bool = False) -> bool:
        return self.thinking  # ("Let it think": background work too)

    @asynccontextmanager
    async def _request(self, method: str, path: str, client: httpx.AsyncClient | None,
                       **kwargs: Any) -> AsyncIterator[httpx.Response]:
        async with RUNTIME.use(self) as server:
            running = self.model_copy(update={'base_url': server.base_url, 'api_key': server.key})
            try:
                async with OpenAIStyleConnection._request(running, method, path, client, **kwargs) as response:
                    yield response
            except ModelError:
                for _ in range(20):  # (a server that crashed takes a moment to be seen as stopped)
                    if not server.alive:
                        break
                    await asyncio.sleep(0.05)
                if server.alive or RUNTIME.models_dir is None:
                    raise
                raise ModelError(f'llama.cpp stopped while answering: '
                                 f'{_tail(RUNTIME.models_dir / "llama.cpp" / "server.log")}') from None

    async def list_models(self, *, client: httpx.AsyncClient | None = None) -> list[ModelInfo]:
        return [ModelInfo(id=m.key, name=m.name) for m in RUNTIME.catalog().models]

    @property
    def model_name(self) -> str:
        """Its model's name, for the list of connections (and on what it runs, on a graphics card)."""
        found = RUNTIME.catalog().model(self.model)
        name = found.name if found else self.model
        return f'{name} · on a graphics card' if self.runs_on == 'vulkan' else name
