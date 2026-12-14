"""Comments in prompt texts: notes for you, never sent to the AI.

    // a comment, to the end of the line
    /* a comment block, over several lines if you like, /* with comments nested in it */ (as in Rust) */

The texts that can have them, the ones you write for the AI: a prompt's instructions, final instructions, hidden
instructions, prefill and its modules' instructions (Prompts); the memory instructions, the summary instructions and
prefill, and your message format (Settings). uncomment() takes the comments out where those texts go into a request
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


def uncomment(text: str) -> str:
    """The text without its comments, as it's sent (see the rules at the top)."""
    spans = comment_spans(text)
    if not spans:
        return text
    mark = next(c for c in '\x00\x01\x02﷐' if c not in text)  # (where each comment was)
    pieces, last = [], 0
    for start, end in spans:
        pieces += [text[last:start], mark]
        last = end
    pieces.append(text[last:])
    lines = ''.join(pieces).split('\n')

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

    kept: list[str] = []
    dropped = False  # the line before had only comments, and went
    for number, line in enumerate(lines):
        if mark in line:
            line = without(line)
            if not line.strip():
                if number == len(lines) - 1:
                    kept.append('')  # (the last line: the line break before it stays)
                dropped = True
                continue
        elif dropped and not line.strip() and (not kept or not kept[-1].strip()):
            dropped = False
            continue  # (one blank line, not two, where a comment's line went)
        kept.append(line)
        dropped = False
    return '\n'.join(kept)
