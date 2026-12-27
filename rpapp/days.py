"""The day count: which day of the story each message is on.

Every chat counts days, whatever its character: it starts on day 1, and only the AI moves it, with a line that
starts with the day in its message ("day lines"):

    Day 4 — Rooftop, Western Arcadia — Early Evening
    **Day 5**
    [Day 6 | The market]
    [Day 7, 08:15 AM, March 3rd, 1890][Weather: light rain]

"Day" and a number at the start of a line (markup before it is fine: # > * _ ` ~ [ ( and dashes), then nothing but
markup to the end of the line, or a separator (— – - | : , . ·) and anything. "Day 7 will be the full moon" isn't
one: after the number come words. The prompt asks the AI to open every reply with a header that starts with one,
and to write another where the time or the place changes (presets.DAY_INSTRUCTION, the prompt's Header: prompts.py).

The count only goes forward: a day line with an earlier day, or the same one, changes nothing, and a message with
none stays on the day it starts on. Your messages never move it (a "Day 4" line you write is plain text): they're
on the day of the message before them. The days come from the messages' text each time (days_of()), so another
version of a reply, an edit, a deletion or a fork has the right days by itself.

Where it's used: the prompt tells the AI the day ({{day}}, macros.py), lore entries can be triggered by "Day N"
for the whole of that day (lore.py), and the chat shows a divider where the day changes (ui/chat_page.py).
"""
from __future__ import annotations

import functools
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .conversations import ChatMessage

FIRST_DAY = 1
MAX_DAY = 99_999  # (more digits: not a day line)

_MARKUP_BEFORE = r'[ \t#>*_`~\[(\-\u2014\u2013]*'
_MARKUP_AFTER = r'[ \t\r*_`~\])]*'
_SEPARATORS = '\u2014\u2013\\-|:,.\u00b7'
DAY_LINE = re.compile(rf'^{_MARKUP_BEFORE}day[ \t]+(\d{{1,5}}){_MARKUP_AFTER}(?:$|[{_SEPARATORS}])',
                      re.IGNORECASE | re.MULTILINE)


@functools.lru_cache(maxsize=4096)
def day_lines(text: str) -> tuple[tuple[int, int], ...]:
    """The day lines in a text: (where the line starts in it, its day), in order."""
    return tuple((m.start(), int(m.group(1))) for m in DAY_LINE.finditer(text) if 0 < int(m.group(1)) <= MAX_DAY)


@dataclass(frozen=True)
class MessageDays:
    """The days of one message."""
    start: int  # the day it starts on: its own, if it starts with a day line moving the count
    end: int    # the day it ends on
    inside: tuple[tuple[int, int], ...] = ()  # where the day moves after its start: (where the line starts, the day)


def days_of(messages: Sequence[ChatMessage]) -> list[MessageDays]:
    """Each message's days, in order (see the notes at the top)."""
    day, result = FIRST_DAY, []
    for message in messages:
        if message.role != 'assistant':
            result.append(MessageDays(day, day))
            continue
        start, inside = day, []
        for at, number in day_lines(message.content):
            if number <= day:
                continue
            day = number
            if message.content[:at].strip():
                inside.append((at, number))
            else:  # nothing before it: the message starts on that day
                start = number
        result.append(MessageDays(start, day, tuple(inside)))
    return result


def current_day(messages: Sequence[ChatMessage]) -> int:
    """The day the chat is on: where its last message ends (day 1 for an empty chat)."""
    days = days_of(messages)
    return days[-1].end if days else FIRST_DAY


def dividers(messages: Sequence[ChatMessage]) -> dict[str, tuple[int | None, tuple[tuple[int, int], ...]]]:
    """For the chat: by message id, the day to show in a divider above it (None: none) and those inside it.

    Above the first message, the day it starts on; above another, its day when it starts a new one."""
    days = days_of(messages)
    shown = {}
    for i, (message, these) in enumerate(zip(messages, days)):
        above = these.start if i == 0 or these.start > days[i - 1].end else None
        shown[message.id] = (above, these.inside)
    return shown


def split_at_days(text: str, inside: Sequence[tuple[int, int]]) -> list[tuple[int | None, str]]:
    """A message's text cut where the day moves inside it: (the new day, None for the first piece; the piece)."""
    pieces, last, day = [], 0, None
    for at, number in inside:
        pieces.append((day, text[last:at]))
        last, day = at, number
    pieces.append((day, text[last:]))
    return pieces
