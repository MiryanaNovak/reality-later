"""Comments in prompt texts: notes for you, never sent to the AI.

    // a comment, to the end of the line
    /* a comment block, over several lines if you like, /* with comments nested in it */ (as in Rust) */

The texts that can have them, the ones you write for the AI: a prompt's instructions, final instructions, hidden
instructions, prefill and its modules' instructions, memory instructions included (Prompts); the summary
instructions and prefill, and your message format (Settings). uncomment() takes the comments out where those texts go into a request
(prompts.py, presets.py, memory.py, compaction.py, reformat.py); their fields show them in green (ui/comments.js,
which finds them by the same rules: keep the two the same, tests/test_comments.py checks they are).

The rules:
- `//` starts a comment to the end of the line; but not right after ':' or '/', so a link (https://...) stays.
- `/*` starts a block, ended by its own `*/`; a `/*` inside it opens one more, which needs its own `*/`. A block
  never closed runs to the end of the text. In a `//` comment, `/*` is just part of it, and so is `//` in a block.
- A `*/` with no block open is text.

What's left once they're out:
- A line that had only comments (and spaces) goes, with its line break; and if that leaves two blank lines
  together, only one stays (the comment between two paragraphs leaves one blank line, as there was around it).
- A comment at the end of a line goes with the spaces before it (`Be brief. // for now` is `Be brief.`). In the
  middle of one, it leaves one of the spaces around it (`a /* note */ b` is `a b`), none before a mark that ends
  something (`this /* again */.` is `this.`).
- Everything else stays as it is, spaces and line breaks included (a prefill's last line break matters).
"""
from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass


def comment_spans(text: str) -> list[tuple[int, int]]:
    """Where the comments are: (start, end) of each, in order, ends excluded (a `//` comment's ends before the line
    break). ui/comments.js's spans() is the same."""
    spans: list[tuple[int, int]] = []
    size = len(text)
    i = after = 0  # where to look from; where the text after the last comment starts
    while True:
        at = text.find('/', i)
        if at < 0 or at + 1 >= size:
            return spans
        follows, before = text[at + 1], text[at - 1] if at > after else ''
        if follows == '/' and before not in (':', '/'):
            end = text.find('\n', at)
            end = size if end < 0 else end
        elif follows == '*':
            depth, end = 1, at + 2
            while depth and end < size:
                if text.startswith('/*', end):
                    depth, end = depth + 1, end + 2
                elif text.startswith('*/', end):
                    depth, end = depth - 1, end + 2
                else:
                    end += 1
        else:
            i = at + 1
            continue
        spans.append((at, end))
        i = after = end


def has_comments(text: str) -> bool:
    return bool(comment_spans(text))


@dataclass(frozen=True)
class Line:
    """A line of a text, without its comments (as uncomment() leaves it)."""
    number: int           # where it starts in the text as you wrote it, from 1 (for messages: conditions.py)
    text: str
    comments_only: bool   # it had only comments (and spaces): it goes


def lines_of(text: str) -> list[Line]:
    """The text's lines, without their comments. A comment over several lines makes one line of the ones it's on."""
    spans = comment_spans(text)
    if not spans:
        return [Line(number, line, False) for number, line in enumerate(text.split('\n'), start=1)]
    mark = next(c for c in '\x00\x01\x02\ue000\ufdd0' if c not in text)  # (where each comment was)
    pieces, last = [], 0
    for start, end in spans:
        pieces += [text[last:start], mark]
        last = end
    pieces.append(text[last:])
    swallowed = [text[start:end].count('\n') for start, end in spans]  # (line breaks in each comment)

    around = re.compile(rf'([ \t]*)(?:{re.escape(mark)}[ \t]*)+')
    closing = set('.,;:!?)]}…')  # (no space before them)

    def without(line: str) -> str:
        def keep(found: re.Match[str]) -> str:
            if found.end() == len(line):
                return ''  # at the end of the line: with the spaces before it
            if found.start() == 0:
                return found.group(1)  # at the start: the indent stays
            if line[found.end()] in closing:
                return ''
            lead = found.group(1)
            return lead or found.group(0)[len(found.group(0).rstrip(' \t')):]  # (one side's spaces)
        return around.sub(keep, line)

    lines: list[Line] = []
    number, seen = 1, 0
    for line in ''.join(pieces).split('\n'):
        marks = line.count(mark)
        if marks:
            line = without(line)
        lines.append(Line(number, line, bool(marks) and not line.strip()))
        number += 1 + sum(swallowed[seen:seen + marks])
        seen += marks
    return lines


def joined(lines: Sequence[Line], kept: Callable[[int, Line], bool]) -> str:
    """The lines `kept` keeps, put back together: a line that goes takes its line break with it, and where that
    leaves two blank lines together, one stays (the rules at the top). `kept(index, line)`."""
    out: list[str] = []
    dropped = False  # the line before went
    for index, line in enumerate(lines):
        if not kept(index, line):
            if index == len(lines) - 1:
                out.append('')  # (the last line: the line break before it stays)
            dropped = True
            continue
        if dropped and not line.text.strip() and (not out or not out[-1].strip()):
            dropped = False
            continue  # (one blank line, not two, where a line went)
        out.append(line.text)
        dropped = False
    return '\n'.join(out)


def uncomment(text: str) -> str:
    """The text without its comments, as it's sent (see the rules at the top)."""
    if not has_comments(text):
        return text
    return joined(lines_of(text), lambda _, line: not line.comments_only)
