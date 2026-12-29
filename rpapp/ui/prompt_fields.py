"""The fields of texts written for the AI: prompts' instructions and prefills (their modules' memory
instructions too), Settings' summary instructions, the message format. They can have comments (comments.py) and
conditions (conditions.py). What you can write in each: its cheat sheet (cheat_sheet.py), from the button above it.

Each field (prompt_field()):
- shows its comments in green, its @if lines in their own color and the lines its page's connection doesn't get
  greyed (comments.js draws them; the greyed lines are worked out here, rpConditionsOff() gives them);
- says its first mistake under it, in red, as you write it (the same for every request: check());
- counts the tokens of what's sent, to its page's connection (prompt_stats()).

A page's Preview says which connection: the Prompts page lets you choose ("Conditions as for", the chat connection
first), each section of Settings has its own (memory, summaries, reformatting). A field without a Preview greys
nothing, and counts the tokens without comments, every branch in.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from nicegui import ui

from ..comments import has_comments, uncomment
from ..conditions import (
    ConditionError,
    Facts,
    check,
    has_conditions,
    lines_not_sent,
    prepare,
)
from ..tokens import estimate

if TYPE_CHECKING:
    from ..connections import Connection


class Preview:
    """For which connection a page's prompt fields show their conditions: the branches it doesn't take greyed, the
    tokens of what it gets. `connection()`: it (None: no connection: every text "", reasoning false).
    `background`: for background work (summaries, reformatting: Facts.of())."""

    def __init__(self, connection: Callable[[], Connection | None], *, background: bool = False) -> None:
        self.connection = connection
        self.background = background
        self.fields: list[Callable[[], None]] = []

    def facts(self) -> Facts:
        return Facts.of(self.connection(), background=self.background)

    def name(self) -> str:
        connection = self.connection()
        return connection.name if connection is not None else ''

    def refresh(self) -> None:
        """After its connection changed: its fields again."""
        for field in list(self.fields):
            field()


def prompt_stats(text: str, preview: Preview | None = None) -> str:
    """'914 characters, about 262 tokens' for a text for the AI: its tokens are those sent, without comments, and
    with conditions, those of the branches taken by `preview`'s connection."""
    if preview is not None and has_conditions(text):
        try:
            sent = prepare(text, preview.facts())
        except ConditionError:
            sent = uncomment(text)
        return f'{len(text)} characters, about {estimate(sent)} tokens for {preview.name() or "no connection"}'
    if has_comments(text):
        return f'{len(text)} characters, about {estimate(uncomment(text))} tokens without the comments'
    return f'{len(text)} characters, about {estimate(text)} tokens'


def prompt_field(element: ui.textarea, preview: Preview | None = None,
                 stats: Callable[[], None] | None = None) -> Callable[[], None]:
    """Make `element` a field of a text for the AI (see the top): its mistake under it (a label made here: call it
    right after the field and what goes under it), its greyed lines; `stats()`, called too, to count its tokens.
    Returns what redraws it all (when its text or its preview's connection changes)."""
    element.classes('rp-comments')
    problem = ui.label().classes('text-sm text-negative -mt-1').mark('condition-problem')
    shown = {'off': None}

    def off_now(text: str) -> str:
        if preview is None:
            return ''
        return ','.join(f'{first}-{last}' for first, last in lines_not_sent(text, preview.facts()))

    def redraw() -> None:
        if element.is_deleted:
            if preview is not None and redraw in preview.fields:
                preview.fields.remove(redraw)
            return
        text = element.value or ''
        mistake = check(text)
        problem.set_text(str(mistake) if mistake else '')
        problem.set_visibility(mistake is not None)
        off = off_now(text)
        if off != shown['off']:
            shown['off'] = off
            # (not as a prop: updating the field while you write it could undo what you just wrote)
            element.client.run_javascript(f'window.rpConditionsOff && rpConditionsOff({element.id}, "{off}")')
        if stats is not None:
            stats()

    shown['off'] = off_now(element.value or '')
    element.props(f'data-off="{shown["off"]}"')  # (the first ones, with the page)
    mistake = check(element.value or '')
    problem.set_text(str(mistake) if mistake else '')
    problem.set_visibility(mistake is not None)
    element.on_value_change(lambda: redraw())
    if preview is not None:
        preview.fields.append(redraw)
    return redraw
