"""The fields of texts written for the AI: prompts' instructions and prefills (their modules' memory
instructions too), Settings' summary instructions, the message format. They can have comments (comments.py) and conditions (conditions.py).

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
from typing import TYPE_CHECKING, Any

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

# Under the fields
COMMENTS_HINT = 'Comments, from // to the end of the line or /* between these */, are notes for you: never sent. ' \
                'Lines between @if and @endif go only to some models.'

HELP: list[tuple[str, Any]] = [  # (the help's paragraphs: code in monospace; names, each with what it is)
    ('text', ('In what you write for the AI (a prompt\'s instructions, hidden instructions, prefill and modules; '
             'Settings\' summary instructions, the summary prefill and your message format):')),
    ('title', ('Comments')),
    ('code', ('// a note, to the end of the line\n/* a note, over several lines if you like,\n'
             '   /* with notes in it */ */')),
    ('text', ('They\'re for you: never sent. A line with only comments goes with them. // right after : or / '
             'isn\'t one, so links stay (https://...).')),
    ('title', ('Conditions')),
    ('code', ('@if model.family == "glm"\nFor GLM only.\n@elif model.family in ["kimi", "deepseek"] and not '
             'model.reasoning\nFor Kimi and DeepSeek, when they don\'t think.\n@else\nFor the others.\n@endif')),
    ('text', ('Only the lines of the first branch whose condition is true are sent (those of @else if none is); '
             'the @ lines never are. They nest. What a condition knows, about the model of the request:')),
    ('names', [('model.id', 'the model, as its connection spells it: "z-ai/glm-5.4", "qwen3.5-4b-q6_k"'),
               ('model.family', 'the first word of its name: "glm", "kimi", "qwen", "claude"...'),
               ('model.reasoning', 'true when it thinks for this request'),
               ('connection.kind', '"openrouter", "local" or "openai_compatible"')]),
    ('text', ('model.reasoning is true for a local model with "Let it think" on, and on OpenRouter with a reasoning '
             'effort set (left to the model\'s default, it\'s false: the app can\'t tell). Summaries and '
             'reformatting turn thinking off where they can (OpenRouter).')),
    ('text', ('Compare with == and !=, or in ["a", "b"] and not in [...]; join with and, or, not, and parentheses. '
             'A * in a text stands for anything: model.id == "z-ai/glm-5*" holds for every GLM 5. Case is '
             'ignored. model.reasoning goes alone, or with not.')),
    ('text', ('Summaries, the memory and reformatting use their own connections (Settings): there, conditions are '
             'about those. A mistake shows under its field, and a request with one isn\'t sent: it says why.')),
]


def show_help() -> None:
    """The help on comments and conditions, in a dialog."""
    from .widgets import Dialog  # (widgets.py imports form.py, which imports this)
    with ui.context.client.layout, Dialog() as dialog, \
            ui.card().classes('dialog-card').mark('conditions-help'):
        with ui.row().classes('w-full items-center no-wrap'):
            ui.label('Comments and conditions').classes('panel-title')
            ui.space()
            ui.button(icon='close', on_click=dialog.close).props('flat round dense aria-label="Close"')
        for kind, text in HELP:
            if kind == 'title':
                ui.label(text).classes('text-subtitle2 mt-2')
            elif kind == 'code':
                ui.label(text).classes('prompt-text rp-code w-full')
            elif kind == 'names':
                with ui.column().classes('w-full gap-1'):
                    for name, what in text:
                        with ui.row().classes('w-full gap-x-2 gap-y-0 items-baseline'):
                            ui.label(name).classes('rp-code text-sm')
                            ui.label(what).classes('text-sm muted')
            else:
                ui.label(text).classes('text-sm')
    dialog.on_value_change(lambda e: dialog.delete() if not e.value else None)
    dialog.open()


def help_button() -> ui.button:
    return ui.button('Comments and conditions', icon='help_outline', on_click=show_help) \
        .props('flat dense no-caps size=sm').classes('muted').mark('conditions-help-button')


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
