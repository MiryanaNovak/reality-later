"""Tags as they're typed: the tags the app knows, with their hints, and what to offer for what's typed.

Tags are written one way, and matched by their key (publishing/catalog_format.py: normalize_tag(), tag_key()):
'call-of-duty' and 'callofduty' are one tag. Two sources of known tags:

- the app's own list, tags.json: common tags by category (gender, POV, genre...), each with a one-line hint
  that says what it means (`female`: the character is a woman; `female-pov`: written for a user who plays
  one). Their names follow what other platforms use, so people's habits carry over;
- the tags of the catalogs on this computer (others' cards: SharingStore.known_tags()), the most used first.

suggest() offers, for what's typed: the known tag it is but for its dashes (`callofduty` → `call-of-duty`),
then those it starts (or one of whose words it starts), then those a letter or two away, only suggested:
`male` and `female` are two letters apart, so nothing is ever changed without being chosen. in_text() finds
the known tags a card's name or summary mentions (Call of Duty → `call-of-duty`), to offer them too."""
from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from .publishing.catalog_format import normalize_tag, tag_key

TAGS_FILE = Path(__file__).parent / 'tags.json'
MAX_SUGGESTIONS = 6


@dataclass(frozen=True, slots=True)
class KnownTag:
    tag: str
    category: str       # its category's id ('gender', 'pov'...)
    hint: str


@dataclass(frozen=True, slots=True)
class Category:
    id: str
    name: str
    about: str
    tags: tuple[KnownTag, ...]


@dataclass(frozen=True, slots=True)
class Suggestion:
    tag: str
    hint: str = ''      # a known tag's
    count: int = 0      # how many cards on this computer have it
    near: bool = False  # a letter or two from what's typed: a typo, perhaps (or another tag)


@cache
def categories() -> tuple[Category, ...]:
    """The app's own tags, by category (tags.json)."""
    data = json.loads(TAGS_FILE.read_text(encoding='utf-8'))
    return tuple(Category(id=c['id'], name=c['name'], about=c['about'],
                          tags=tuple(KnownTag(tag=t['tag'], category=c['id'], hint=t['hint']) for t in c['tags']))
                 for c in data['categories'])


def category(category_id: str) -> Category:
    return next(c for c in categories() if c.id == category_id)


@cache
def _by_key() -> dict[str, KnownTag]:
    return {tag_key(t.tag): t for c in categories() for t in c.tags}


def kind_of(tag: str) -> str:
    """Which of a character's tag fields a tag belongs in (characters.py): 'gender' or 'pov' (the app's own tags of
    those categories), 'original', or '' (the others: franchises, names, any other)."""
    k = known(tag)
    if k is None:
        return ''
    if tag_key(k.tag) == tag_key('original'):
        return 'original'
    return next((c.id for c in categories() if c.id in ('gender', 'pov') and k in c.tags), '')


def known(tag: str) -> KnownTag | None:
    """The app's own tag this one is (but for its spelling), if it's one."""
    return _by_key().get(tag_key(tag))


def hint(tag: str) -> str:
    """What a tag means, if it's one of the app's own ('' if not)."""
    k = known(tag)
    return k.hint if k else ''


def suggest(typed: str, *, local: Iterable[tuple[str, int]] = (), taken: Iterable[str] = (),
            limit: int = MAX_SUGGESTIONS) -> list[Suggestion]:
    """The tags to offer for what's typed: of the app's own and those on this computer (`local`: (tag, cards),
    the most used first), not `taken` (by key). The one it is but for its dashes first, then those it starts
    or starts a word of (the app's own, then the fewest words: female before female-pov, then by how many cards
    have them), then those a letter or two away (near)."""
    key = tag_key(typed)
    if not key:
        return []
    words = [w for w in normalize_tag(typed).split('-') if w]
    taken_keys = {tag_key(t) for t in taken}
    candidates = _candidates(local)
    out: list[tuple[tuple, Suggestion]] = []
    for k, (tag, count) in candidates.items():
        if k in taken_keys:
            continue
        own = known(tag)
        if k == key:
            rank = 0
        elif k.startswith(key):
            rank = 1
        elif any(part.startswith(words[0]) for part in tag.split('-')[1:]) and _all_words(words, tag):
            rank = 2
        else:
            continue
        out.append(((rank, own is None, tag.count('-'), -count, len(tag), tag),
                    Suggestion(tag=tag, hint=own.hint if own else '', count=count)))
    out.sort(key=lambda x: x[0])
    found = [s for _, s in out[:limit]]
    if len(found) < limit and len(key) >= 4:
        seen = {tag_key(s.tag) for s in found}
        near: list[tuple[tuple, Suggestion]] = []
        most = 2 if len(key) >= 7 else 1
        for k, (tag, count) in candidates.items():
            if k in taken_keys or k in seen or len(k) < len(key) - 2:
                continue
            distance = _distance(key, k, most) if len(k) <= len(key) + 2 else None
            if distance is None and len(k) > len(key):  # (still being typed: a letter or two from its start)
                found_near = [d for n in (len(key) - 1, len(key), len(key) + 1)
                              if (d := _distance(key, k[:n], most)) is not None]
                distance = min(found_near) + 1 if found_near else None
            if distance is not None:
                own = known(tag)
                near.append(((distance, own is None, -count, tag),
                             Suggestion(tag=tag, hint=own.hint if own else '', count=count, near=True)))
        near.sort(key=lambda x: x[0])
        found += [s for _, s in near[:limit - len(found)]]
    return found


def in_text(*texts: str, local: Iterable[tuple[str, int]] = (), taken: Iterable[str] = (),
            limit: int = MAX_SUGGESTIONS) -> list[Suggestion]:
    """The tags a text mentions, as words ('Call of Duty', 'call-of-duty' → call-of-duty): of the app's own and
    those on this computer, not `taken`; the longest first (a franchise's name before a word of it)."""
    words = ' ' + ' '.join(w for t in texts for w in normalize_tag(t).split('-') if w) + ' '
    taken_keys = {tag_key(t) for t in taken}
    out: list[tuple[tuple, Suggestion]] = []
    for k, (tag, count) in _candidates(local).items():
        if k in taken_keys or len(k) < 3:
            continue
        if ' ' + tag.replace('-', ' ') + ' ' in words:
            own = known(tag)
            out.append(((-len(tag), own is None, -count, tag),
                        Suggestion(tag=tag, hint=own.hint if own else '', count=count)))
    out.sort(key=lambda x: x[0])
    found: list[Suggestion] = []
    for _, s in out:  # (not a part of a longer one found: 'fantasy' in 'dark-fantasy')
        if not any(f'-{s.tag}-' in f'-{f.tag}-' for f in found):
            found.append(s)
    return found[:limit]


def _candidates(local: Iterable[tuple[str, int]]) -> dict[str, tuple[str, int]]:
    """key → (the tag as it's offered, cards): the app's own spelling, else the most used one here."""
    out: dict[str, tuple[str, int]] = {tag_key(t.tag): (t.tag, 0) for c in categories() for t in c.tags}
    for tag, count in local:
        k = tag_key(tag)
        if not k:
            continue
        if k in out:
            spelled, before = out[k]
            out[k] = (spelled, before + count)
        else:
            out[k] = (normalize_tag(tag), count)
    return out


def _all_words(words: list[str], tag: str) -> bool:
    """Whether each word typed starts a word of the tag, in order ('of duty' in call-of-duty)."""
    parts = tag.split('-')
    i = 0
    for word in words:
        while i < len(parts) and not parts[i].startswith(word):
            i += 1
        if i == len(parts):
            return False
        i += 1
    return True


def _distance(a: str, b: str, most: int) -> int | None:
    """The edit distance (Damerau–Levenshtein: a letter added, removed, changed, or two swapped), if it's at most
    `most`; None otherwise."""
    if a == b:
        return 0
    previous2: list[int] | None = None
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            current[j] = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb))
            if previous2 is not None and i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                current[j] = min(current[j], previous2[j - 2] + 1)
        if min(current) > most:
            return None
        previous2, previous = previous, current
    return previous[-1] if previous[-1] <= most else None

