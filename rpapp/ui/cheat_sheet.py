"""The cheat sheet of a text written for the AI: what you can write in it, beside it.

Above each such field (a prompt's texts, its modules'; Settings' memory and summary instructions, their prefills,
the message format), a small "Cheat sheet" button (sheet_button()) opens its sheet in a panel at the right of the
page: on a wide screen beside the page, which makes room for it, so you can go on writing while you read; on a
narrow one over it (tap outside it, or its ×, to close it). Each sheet says, for its field (SHEETS):
- the placeholders filled in there (macros.py), the field's own first ({{status}}, {{state}}...), and those that
  aren't filled in there ({{day}} and {{format}}, in some);
- comments (comments.py);
- conditions (conditions.py): what goes after @if, about which connection's model, and examples to copy.

One panel per page (per browser tab), made the first time it's needed: it closes when you go to another page.
"""
from __future__ import annotations

from dataclasses import dataclass

from nicegui import ui

# Whose model the conditions are about
CHAT = 'the chat\'s connection: the one the reply is sent with'
MEMORY = 'the memory connection (Settings › Memory), not the chat\'s'
SUMMARIES = 'the summaries connection (Settings › Compaction), not the chat\'s'
REFORMAT = 'the reformat connection (below), when texts are reformatted; in a prompt, through {{format}}, the chat\'s'

# Which connection the field greys the lines of
ON_PROMPTS = 'The field greys the lines that the connection chosen in "Conditions as for", at the top of the page, ' \
             'wouldn\'t get.'
IN_SETTINGS = 'The field greys the lines that this section\'s connection wouldn\'t get.'
BACKGROUND = 'Summaries and reformatting turn thinking off where they can: on OpenRouter, model.reasoning is true ' \
             'there only for a model that must think.'

DAY = 'the day the story is on'
LAST_DAY = 'the last day of the messages the memory reads'


@dataclass(frozen=True)
class Sheet:
    """A field's cheat sheet. `own`: its own placeholders, each with what it becomes (first). `day`: what {{day}}
    is there ('': it isn't filled in there); `format`: whether {{format}} is. `whose`: whose model its conditions are
    about; `greyed`: which connection its greyed lines are for; `background`: a background request's (summaries,
    reformatting: thinking off where it can be). `note`: one more thing about its placeholders. `not_here`: say
    which of {{day}} and {{format}} it doesn't fill in."""
    title: str
    own: tuple[tuple[str, str], ...] = ()
    day: str = DAY
    format: bool = True
    whose: str = CHAT
    greyed: str = ON_PROMPTS
    background: bool = False
    note: str = ''
    not_here: bool = True  # (say which of {{day}} and {{format}} aren't filled in there)


MEMORY_PARTS = (
    ('{{state}}', ('what\'s tracked about your persona, each with its value: the character\'s fields (its editor › '
                   'Tracked about {{user}}), or by default their clothing, condition and what they carry')),
    ('{{met}}', 'the characters met, each with who they are'),
    ('{{plotlines}}', 'the plotlines still open, each with where it stands'),
    ('{{people}}', 'what the memory knows of the people the last messages name or are about'),
    ('{{events}}', 'the past events closest in meaning to the last messages, each with when it happened'),
)

SHEETS: dict[str, Sheet] = {
    # The Prompts page
    'instructions': Sheet('Instructions'),
    'final_instructions': Sheet('Final instructions'),
    'day_instruction': Sheet('Header', own=(
        ('{{day}}', (f'{DAY}: the chat counts the days from the lines starting with "Day" and a number in the '
                     'AI\'s messages ("[Day 3, ..." too)')),)),
    'status_instruction': Sheet('Status line', own=(
        ('{{status}}', ('the character\'s fields shown in the status line, as the line gives them: '
                        '"HP: … · Gold: …"')),)),
    'memory_section': Sheet('Memory', own=MEMORY_PARTS,
                            note='Each is a list, or a line saying there\'s none ("No one yet.", "None.").'),
    'extend_instruction': Sheet('Extend the last reply'),
    'continue_instruction': Sheet('Continue the scene'),
    'prefill': Sheet('Prefill'),
    'module_instructions': Sheet('A module\'s instructions'),
    'module_final': Sheet('A module\'s final instructions'),
    'module_memory': Sheet(
        'A module\'s memory instructions', day=LAST_DAY, format=False, whose=MEMORY,
        greyed='The field greys the lines that the connection chosen in "Conditions as for", at the top of the '
               'page, wouldn\'t get: choose the memory\'s there to see what it gets.',
        note='They go with the memory instructions (Settings › Memory), where those have {{modules}}.'),
    # Settings
    'memory_instructions': Sheet(
        'Memory instructions', day=LAST_DAY, format=False, whose=MEMORY, greyed=IN_SETTINGS, own=(
            ('{{fields}}', ('your persona\'s fields (the character\'s, or Clothing, Condition and Carrying), '
                            'each with what to keep in it')),
            ('{{modules}}', 'the memory instructions of the prompt\'s modules on in the chat'),
            ('{{shape}}', 'the shape of the answer the app reads'),
        ), note='Without {{modules}} or {{shape}}, the app puts them at the end; without {{fields}}, no fields are '
                'asked for.'),
    'memory_prefill': Sheet('Memory prefill', day=LAST_DAY, format=False, whose=MEMORY, greyed=IN_SETTINGS),
    'summary_instructions': Sheet(
        'Summary instructions', day='', format=False, whose=SUMMARIES, greyed=IN_SETTINGS, background=True,
        note='In the exchange the AI is given, its own messages start with "Narrator:", but {{char}} is still the '
             'character\'s name.'),
    'summary_prefill': Sheet('Summary prefill', day='', format=False, whose=SUMMARIES, greyed=IN_SETTINGS,
                             background=True),
    'format': Sheet(
        'Message format', day=f'in a prompt: {DAY}', format=False, whose=REFORMAT, greyed=IN_SETTINGS,
        background=True, not_here=False,
        note='In a prompt, through {{format}}, they\'re filled in as in the rest of the prompt. When a text is '
             'reformatted, your format is sent as written: the text keeps its own placeholders too.'),
}

NAMES = (
    ('{{char}}', 'the character\'s name'),
    ('{{user}}', 'your persona\'s name'),
    ('{{sub}}', 'your persona\'s pronoun as a subject: she, he, they'),
    ('{{obj}}', 'as an object: her, him, them'),
    ('{{poss}}', 'before a noun: her, his, their (book)'),
    ('{{poss_p}}', 'on its own: hers, his, theirs'),
    ('{{ref}}', 'reflexive: herself, himself, themselves'),
)
FORMAT = ('{{format}}', 'your message format (Settings › Message format): its rules, in its place')

COMMENTS = '''Write in the present tense.  // a note, to the end of the line
/* a note over several lines,
   /* with notes in it */ */'''

CONDITIONS = '''@if model.family == "glm"
For GLM only.
@elif model.family in ["kimi", "deepseek"] and not model.reasoning
For Kimi and DeepSeek, when they don't think.
@else
For all the others.
@endif'''

KNOWN = (
    ('model.id', 'the model, as its connection spells it: "z-ai/glm-5.4", "qwen3.5-4b-q6_k"'),
    ('model.family', 'the first word of its name: "glm", "kimi", "qwen", "claude"... ("" if it has none)'),
    ('model.reasoning', ('true when the model thinks for the request: a local model with "Let it think" on; on '
                         'OpenRouter, with a reasoning effort set (or left to the model\'s default, if it thinks by '
                         'default). Otherwise false: with other servers, the app can\'t tell')),
    ('connection.kind', '"openrouter", "local" or "openai_compatible"'),
)

COMPARE = (  # (how, what it means, an example)
    ('==  !=', 'is, isn\'t', 'model.family == "glm"\nconnection.kind != "local"'),
    ('in [...]  not in [...]', 'is one of the texts in the list, or none of them', 'model.family in ["kimi", "deepseek"]'),
    ('and  or  not  ( )', 'both, either, the opposite; parentheses group',
     '(model.family == "glm" or model.family == "kimi") and not model.reasoning'),
    ('*', 'in a text, stands for anything: here, every GLM 5', 'model.id == "z-ai/glm-5*"'),
    ('model.reasoning', 'true or false: alone, or with not', '@if model.reasoning\n@if not model.reasoning'),
)

EXAMPLES = (
    ('Only for local models', '@if connection.kind == "local"\nKeep your replies short.\n@endif'),
    ('Only when the model doesn\'t think', '@if not model.reasoning\nThink about the scene before you write.\n@endif'),
    ('For every GLM 5', '@if model.id == "z-ai/glm-5*"\n...\n@endif'),
    ('For all but Claude', '@if model.family != "claude"\n...\n@endif'),
    ('One inside another', '@if connection.kind == "openrouter"\n@if model.reasoning\n...\n@endif\n@endif'),
)


def sheet_button(key: str, *, classes: str = '') -> ui.button:
    """The button that opens the field's cheat sheet (SHEETS[key]): small, at the right, just above the field (its
    row with `classes` too: a margin above it, say)."""
    with ui.row().classes(f'cheat-sheet-row w-full justify-end {classes}'.strip()):
        return ui.button('Cheat sheet', icon='help_outline', on_click=lambda: show_sheet(key)) \
            .props('flat dense no-caps').classes('cheat-sheet-button').mark(f'cheat-sheet-{key}')


def show_sheet(key: str) -> None:
    """Show the field's sheet in the page's panel (made the first time), from its top."""
    drawer = _panel()
    drawer.clear()
    with drawer:
        _sheet(SHEETS[key], drawer)
    drawer.set_value(True)
    ui.run_javascript(f'(() => {{ const e = getHtmlElement({drawer.id}); const c = e && '
                      f'(e.querySelector(".q-drawer__content") || e); if (c) c.scrollTop = 0; }})()')


def _panel() -> ui.right_drawer:
    """The page's panel for the sheets: at its right, closed until a sheet is shown, closed again on another page."""
    client = ui.context.client
    for child in client.layout.default_slot.children:
        if isinstance(child, ui.right_drawer) and 'cheat-sheet' in child.classes:
            return child
    with client.content:  # (a drawer goes there: in the page's layout, beside its content)
        drawer = ui.right_drawer(value=False) \
            .props('width=380 no-swipe-open').classes('cheat-sheet').mark('cheat-sheet')
    router = getattr(client, 'sub_pages_router', None)
    if router is not None:
        router.on_path_changed(lambda _: drawer.set_value(False))
    return drawer


def _sheet(sheet: Sheet, drawer: ui.right_drawer) -> None:
    with ui.column().classes('w-full gap-2 p-4'):
        with ui.row().classes('w-full items-start no-wrap gap-2'):
            with ui.column().classes('gap-0 min-w-0'):
                ui.label('Cheat sheet').classes('text-sm muted')
                ui.label(sheet.title).classes('panel-title').mark('cheat-sheet-title')
            ui.space()
            ui.button(icon='close', on_click=lambda: drawer.set_value(False)) \
                .props('flat round dense aria-label="Close the cheat sheet"').mark('cheat-sheet-close')

        _title('Filled in by the app')
        ui.label('Before the text is sent, these become what they stand for.').classes('text-sm')
        own = {macro for macro, _ in sheet.own}
        shown = [*sheet.own, *(name for name in NAMES if name[0] not in own)]
        if sheet.day and '{{day}}' not in own:
            shown.append(('{{day}}', sheet.day))
        if sheet.format:
            shown.append(FORMAT)
        _names(shown, 'cheat-sheet-placeholders')
        if sheet.note:
            ui.label(sheet.note).classes('text-sm')
        missing = [macro for macro, there in (('{{day}}', sheet.day), ('{{format}}', sheet.format)) if not there]
        if missing and sheet.not_here:
            ui.label(not_filled(missing)).classes('text-sm').mark('cheat-sheet-not-here')
        _code('{{Sub}} smiles at {{char}}. {{sub}} waves.')
        ui.label('With Mira as the character and a persona who\'s "she", the AI gets "She smiles at Mira. She '
                 'waves." A pronoun starts with a capital at the start of a sentence or a line, or when you write '
                 'it with one: {{Sub}}. Otherwise case doesn\'t matter: {{CHAR}} is {{char}}. Without a persona, '
                 'or without pronouns chosen, they\'re they/them.').classes('text-sm')

        _title('Comments: notes for you')
        _code(COMMENTS)
        ui.label('Never sent. They show in green, and the token count leaves them out. A line with only comments '
                 'goes with them. // right after : or / isn\'t a comment, so links stay: https://...') \
            .classes('text-sm')

        _title('Conditions: lines for some models only')
        _code(CONDITIONS)
        ui.label('The lines of the first branch whose condition is true are sent, or those after @else if none '
                 'is. The @ lines themselves never are. Each goes alone on its line, at its start (a comment after '
                 'it is fine), and an @if can go inside another.').classes('text-sm')
        ui.label(f'Here, conditions are about {sheet.whose}.').classes('text-sm').mark('cheat-sheet-whose')

        _title('What goes after @if and @elif', small=True)
        ui.label('What the app knows about the request\'s model:').classes('text-sm')
        _names(KNOWN, 'cheat-sheet-known', stacked=True)
        if sheet.background:
            ui.label(BACKGROUND).classes('text-sm')
        ui.label('How to compare it:').classes('text-sm')
        with ui.column().classes('w-full gap-1').mark('cheat-sheet-compare'):
            for how, means, example in COMPARE:
                with ui.row().classes('w-full gap-x-2 gap-y-0 items-baseline'):
                    ui.label(how).classes('rp-code text-sm')
                    ui.label(means).classes('text-sm muted')
                _code(example)
        ui.label('A condition goes on its @if line, all of it. Texts go in quotes, "..." or \'...\'. Case is '
                 'ignored: "GLM" is "glm", and AND is and.') \
            .classes('text-sm')

        _title('Examples to copy', small=True)
        for what, code in EXAMPLES:
            ui.label(what).classes('text-sm muted')
            _code(code)

        _title('Mistakes', small=True)
        ui.label('A mistake (a name the app doesn\'t know, a quote or an @if not closed, an @elif after the '
                 '@else...) shows in red under the field, and a request with one isn\'t sent: it says why. '
                 f'{sheet.greyed}').classes('text-sm')


def not_filled(macros: list[str]) -> str:
    """'{{day}} isn't filled in here: it's sent as written.' (or both)."""
    if len(macros) == 1:
        return f'{macros[0]} isn\'t filled in here: it\'s sent as written.'
    return f'{" and ".join(macros)} aren\'t filled in here: they\'re sent as written.'


def _title(text: str, *, small: bool = False) -> None:
    ui.label(text).classes('text-sm font-semibold mt-1' if small else 'text-subtitle1 font-semibold mt-3')


def _code(text: str) -> None:
    ui.label(text).classes('prompt-text rp-code w-full')


def _names(names: list[tuple[str, str]] | tuple[tuple[str, str], ...], marker: str, *,
           stacked: bool = False) -> None:
    """Names, each with what it is: the name in monospace; in two columns, or `stacked` (what it is under it)."""
    with ui.element('div').classes(f'cheat-sheet-names w-full{" stacked" if stacked else ""}').mark(marker):
        for name, what in names:
            ui.label(name).classes('rp-code text-sm')
            ui.label(what).classes('text-sm muted min-w-0')
