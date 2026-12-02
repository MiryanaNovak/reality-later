"""What the builds install: pip installs the package (the Flatpak, and Windows before PyInstaller), and takes only the
data files pyproject.toml lists (package-data). A data file the app reads but that isn't listed is missing from the
builds, though everything works from the source folder: local_models.json nearly was."""
import fnmatch
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib


def listed(path: str, patterns: list[str]) -> bool:
    """Whether setuptools' package-data patterns take the file (** for any folders)."""
    return any(fnmatch.fnmatch(path, p) or fnmatch.fnmatch(path, p.replace('**/', '')) for p in patterns)


def test_every_data_file_is_installed():
    patterns = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))['tool']['setuptools'][
        'package-data']['rpapp']
    package = ROOT / 'rpapp'
    shipped = [p.relative_to(package).as_posix() for p in package.rglob('*') if p.is_file()
               and p.suffix not in ('.py', '.pyc') and '__pycache__' not in p.parts
               and p.relative_to(package).parts[0] not in ('data', 'certificates')]
    assert 'local_models.json' in shipped and 'embedding_models.json' in shipped
    missing = [p for p in shipped if not listed(p, patterns)]
    assert not missing, f'not in pyproject.toml\'s package-data, so missing from the builds: {missing}'
