"""The Prompts section: saved prompts, each with the instructions sent with every reply.

    /prompts               the list (each with its description): create, duplicate, export, delete, import
    /prompts/<prompt id>   one prompt

The editor: Identity (its name and description, only for you), always open; then, folding away (open or not as
last left on this device, Instructions open until then): Instructions (and final instructions), Hidden
instructions, Prefill (empty: none; and whether it stays in the reply), and Modules, added and deleted there:
each with a name, whether it's on by default, instructions,
final instructions and memory instructions, added to the prompt's in the chats where it's on (presets.py). Each
chat turns them on or off in its settings (chat_settings.py). Above each text for the AI, its cheat sheet
(cheat_sheet.py): what you can write in it.

Settings › Chat chooses the one chats use; the list and the editor say which one it is, and
the editor can make it the one. (In the code they're presets: see presets.py.)
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from nicegui import ui

from ..connections import Connection
from ..fields import STATUS_INSTRUCTION
from ..memory import MEMORY_SECTION
from ..presets import (
    CONTINUE_INSTRUCTION,
    DAY_INSTRUCTION,
    EXTEND_INSTRUCTION,
    STARTER_FINAL,
    STARTER_INSTRUCTIONS,
    PromptModule,
    PromptPreset,
    new_preset,
)
from ..settings import PresetRef, SettingsStore
from ..storage import JsonStore
from .collection_page import Collection, CollectionPage
from .form import NOT_SET, Form
from .list_view import Row
from .opened import Opened
from .prompt_fields import Preview
from .widgets import (
    Audience,
    audience_legend,
    back_to_chat,
    confirm,
    folding_panel,
    not_found,
    panel,
)

if TYPE_CHECKING:
    from ..conversations import ConversationStore


class PresetsSection:
    def __init__(self, store: JsonStore[PromptPreset], settings: SettingsStore,
                 connections: JsonStore[Connection] | None = None, conversations: ConversationStore | None = None) -> None:
        self.settings = settings
        self.connections = connections  # (for "Conditions as for": None, in some tests)
        self.conversations = conversations  # (back to the chat it was opened from)
        self.collection = Collection(
            title='Prompts', noun='prompt', path='/prompts', store=store,
            row=self._row, create=lambda name, kind: new_preset(name),
            search=lambda p: ' '.join([p.name, p.description, p.instructions, p.final_instructions,
                                       p.day_instruction, p.status_instruction, p.memory_section, p.prefill,
                                       p.extend_instruction, p.continue_instruction,
                                       *(f'{m.name} {m.instructions} {m.final_instructions}' for m in p.modules)]),
            delete_warning=self._delete_warning,
            empty_text='A prompt holds the instructions sent with every reply: the tone and the rules of the chat, '
                       'and what to write now. Keep several to compare them, and choose the one chats use in '
                       'Settings › Chat.',
            name_placeholder='e.g. Slow-burn romance',
        )
        self.pages = CollectionPage(self.collection)
        self.opened = Opened('rp_prompt_sections', default={'instructions'})  # (the parts open: opened.py)

    # -- which one chats use ----------------------------------------------------------------

    def in_use(self) -> str:
        """The id of the prompt chats use ('' if none)."""
        try:
            ref = self.settings.load().chat.preset
        except ValueError:
            return ''
        return ref.id if ref else ''

    def use(self, preset: PromptPreset) -> None:
        settings = self.settings.load()
        settings.chat.preset = PresetRef(id=preset.id, name=preset.name)
        self.settings.save(settings)

    def _row(self, preset: PromptPreset) -> Row:
        return Row(title=preset.name, subtitle=preset.description.strip() or 'No description yet', icon='description',
                   note='Used for chats' if preset.id == self.in_use() else '')

    def _preview(self) -> Preview:
        """Which connection the fields show their conditions for (prompt_fields.py): the one chats use first; on
        this page only (it changes nothing)."""
        connections = {c.id: c for c in self.connections.list()} if self.connections else {}
        try:
            ref = self.settings.load().chat.connection
        except ValueError:
            ref = None
        chosen = {'id': ref.id if ref and ref.id in connections else next(iter(connections), NOT_SET)}
        preview = Preview(lambda: connections.get(chosen['id']))

        def choose(value: str) -> None:
            chosen['id'] = value
            preview.refresh()

        with ui.row().classes('w-full items-center gap-2 no-wrap'):
            options = {c.id: c.name for c in connections.values()} | {NOT_SET: 'No connection'}
            ui.select(options, value=chosen['id'], label='Conditions as for', on_change=lambda e: choose(e.value)) \
                .props('dense options-dense').classes('min-w-[12rem]').mark('conditions-for') \
                .tooltip('In @if lines: the branches this connection wouldn\'t get are greyed, and left out of the '
                         'token counts. It changes nothing else.')
        return preview

    def _delete_warning(self, preset: PromptPreset) -> str:
        if preset.id != self.in_use():
            return ''
        return 'Chats use this prompt: until you choose another in Settings › Chat, replies are sent without instructions.'

    # -- pages ------------------------------------------------------------------------------

    def list_page(self) -> None:
        self.pages.list_page()

    def edit_page(self, preset_id: str, chat: str = '') -> None:
        """`chat`: opened from that chat's settings (?chat=<its id>): the back arrow goes back to it."""
        store = self.collection.store
        try:
            preset = store.get(preset_id)
        except ValueError:
            preset = None
        if preset is None:
            not_found('Prompt', self.collection.path)
            return

        def changed() -> None:
            store.save_soon(preset)
            title.text = preset.name or 'Untitled'

        title = self.pages.item_header(preset, 'Prompt. Changes save automatically.',
                                       back=back_to_chat(self.conversations, chat) or None)

        @ui.refreshable
        def status() -> None:
            if preset.id == self.in_use():
                with ui.row().classes('items-center gap-2').mark('preset-in-use'):
                    ui.icon('check_circle').classes('text-positive')
                    ui.label('Chats use this prompt.').classes('text-sm')
            else:
                with ui.row().classes('items-center gap-2'):
                    ui.label('Chats use another prompt.').classes('text-sm muted')
                    ui.button('Use this one', icon='check', on_click=use).props('outline dense').classes('px-2') \
                        .mark('use-preset')

        def use() -> None:
            store.save(preset)
            self.use(preset)
            ui.notify(f'Chats now use "{preset.name}".', type='positive')
            status.refresh()

        status()
        audience_legend('Instructions, final instructions, hidden instructions, prefill, modules', 'Name, description')
        form = Form(on_change=changed)
        form.preview = self._preview()
        with panel('Identity', audience='you'):
            form.text(preset, 'name', 'Name', hint='How it\'s listed').mark('preset-name')
            form.textarea(preset, 'description', 'Description', hint='What it\'s for: under its name, in the list') \
                .mark('preset-description')

        with self._part('instructions', 'Instructions', 'The tone and the rules of the chat, and what to write now',
                        audience='ai', about='Sent with every reply, in every chat. Each field\'s cheat sheet '
                                             'says what you can write in it: placeholders, comments, conditions.'):
            # stack-label keeps the labels on top, so the examples show while the fields are empty
            form.long_text(preset, 'instructions', 'Instructions', min_height='14rem', comments=True,
                           sheet='instructions', placeholder=f'For example: {STARTER_INSTRUCTIONS}').props('stack-label') \
                .mark('preset-instructions')
            ui.label('At the start of the prompt, before the character, your persona and the scenario: '
                     'the tone and the rules of the chat.').classes('text-sm muted -mt-2')
            form.long_text(preset, 'final_instructions', 'Final instructions', min_height='6rem', comments=True,
                           sheet='final_instructions',
                           placeholder=f'For example: {STARTER_FINAL}').props('stack-label')
            ui.label('At the very end of the prompt, right after the chat. Models follow what comes last '
                     'the most: keep it short, about what to write now.').classes('text-sm muted -mt-2')
            form.long_text(preset, 'day_instruction', 'Header', min_height='4rem', comments=True,
                           sheet='day_instruction', placeholder=DAY_INSTRUCTION).props('stack-label').mark('day-instruction')
            ui.label('Right after the final instructions (and the modules\'), with every reply and continued scene: '
                     'the header the AI opens its replies with: the day the story is on ({{day}}), the time and the '
                     'place. The chat counts the days from it, and shows them. Leave it empty for the one shown '
                     'greyed.').classes('text-sm muted -mt-2')
            form.long_text(preset, 'status_instruction', 'Status line', min_height='4rem', comments=True,
                           sheet='status_instruction',
                           placeholder=STATUS_INSTRUCTION).props('stack-label').mark('preset-status')
            ui.label('Right after the header, when the character has fields "in the status line" (its editor › '
                     'Tracked about {{user}}): how the AI ends its replies with their values, in the place of '
                     '{{status}}. The memory takes the values from the last line it reads. Leave it empty for the one '
                     'shown greyed.') \
                .classes('text-sm muted -mt-2')
            form.long_text(preset, 'memory_section', 'Memory', min_height='6rem', comments=True,
                           sheet='memory_section', placeholder=MEMORY_SECTION).props('stack-label').mark('preset-memory')
            ui.label('Just before the chat, with the memory on (Settings › Memory): where things stood before the '
                     'messages in the prompt, in the places of {{state}}, {{met}}, {{plotlines}}, {{people}} and '
                     '{{events}} (its cheat sheet says what each is). Leave it empty for the one shown greyed.') \
                .classes('text-sm muted -mt-2')

        with self._part('hidden', 'Hidden instructions', 'To extend the last reply, and to continue the scene',
                        audience='ai', about='Sent only when you ask for them, at the very end of the prompt. '
                                             'They never show in the chat.'):
            form.long_text(preset, 'extend_instruction', 'Extend the last reply', min_height='4rem', comments=True,
                           sheet='extend_instruction',
                           placeholder=EXTEND_INSTRUCTION).props('stack-label').mark('extend-instruction')
            ui.label('When you ask the AI to extend its last reply (Send, with nothing written), with a connection '
                     'that extends replies with a hidden instruction. Leave it empty for the one shown greyed.') \
                .classes('text-sm muted -mt-2')
            form.long_text(preset, 'continue_instruction', 'Continue the scene', min_height='4rem', comments=True,
                           sheet='continue_instruction',
                           placeholder=CONTINUE_INSTRUCTION).props('stack-label').mark('continue-instruction')
            ui.label('When you ask the AI to continue the scene: it stands in for your message, so the AI writes '
                     'its next one. Leave it empty for the one shown greyed.').classes('text-sm muted -mt-2')

        with self._part('prefill', 'Prefill', 'The start of every reply, written for the AI', audience='ai',
                        about='The AI goes on from it: at the very end of the prompt, as the start of its own '
                              'message. Not every model or server allows it: if replies fail, or ignore it, empty '
                              'it.'):
            form.long_text(preset, 'prefill', 'Prefill', min_height='3rem', comments=True, sheet='prefill') \
                .props('stack-label').mark('prefill')
            ui.label('Sent with every reply, continued scene, and extension by hidden instruction; not to extend a '
                     'reply by prefill (the reply is the start of the AI\'s message then), nor for the memory, '
                     'summaries and reformatting. Empty, or only spaces: no prefill.').classes('text-sm muted -mt-2')
            form.switch(preset, 'keep_prefill', 'Keep it in the reply').mark('keep-prefill')
            ui.label('On, the reply in the chat starts with it. Off, it\'s only what the AI wrote after it. With a '
                     'local model that\'s let think, the prefill is the start of its thinking: never kept in the '
                     'reply.').classes('text-sm muted -mt-3')

        with self._part('modules', 'Modules', 'Instructions to add, that each chat turns on or off', audience='ai',
                        about='In the chats where a module is on, its instructions come after the prompt\'s '
                              'instructions, its final instructions after the final ones, and its memory instructions '
                              'with the memory\'s own (Settings › Memory) when the memory is written. Those '
                              'left empty are left out. Each chat turns modules on or off in its settings (its ⋮ '
                              'menu › Settings); until it does, they\'re as set here.'):
            self._modules(preset, form, changed)

    @contextmanager
    def _part(self, key: str, title: str, short: str, *, about: str = '',
              audience: Audience | None = None) -> Iterator[None]:
        """One of the editor's parts that fold away, open or not as last left on this device."""
        with folding_panel(title, short, opened=self.opened.is_open(key), audience=audience,
                           about=about) as expansion:
            expansion.mark(f'part-{key}')
            expansion.on_value_change(lambda e: self.opened.set(key, bool(e.value)))
            yield

    def _modules(self, preset: PromptPreset, form: Form, changed) -> None:
        """The prompt's modules, each with its name, instructions and final instructions; Add a module."""
        new: set[str] = set()  # (the one just added: its name is ready to type)

        def add() -> None:
            new.add(preset.add_module().id)
            changed()
            modules.refresh()

        async def delete(module: PromptModule) -> None:
            if (module.instructions.strip() or module.final_instructions.strip()) and not await confirm(
                    f'Delete the module "{module.name or "Untitled"}"?', 'Its instructions will be lost.', 'Delete'):
                return
            preset.remove_module(module.id)
            changed()
            modules.refresh()

        @ui.refreshable
        def modules() -> None:
            if not preset.modules:
                ui.label('No modules yet.').classes('muted text-sm').mark('no-modules')
            for module in preset.modules:
                with ui.column().classes('module-box w-full gap-3').mark(f'module-{module.id}'):
                    with ui.row().classes('w-full items-center no-wrap gap-2'):
                        name = form.text(module, 'name', 'Name').classes('grow').mark('module-name')
                        if module.id in new:  # (its name selected: typing replaces "New module")
                            name.props('autofocus').on('focus', js_handler='(e) => e.target.select()')
                        ui.button(icon='delete_outline', on_click=lambda m=module: delete(m)) \
                            .props('flat round dense aria-label="Delete this module"').tooltip('Delete this module') \
                            .mark('module-delete')
                    form.switch(module, 'on_by_default', 'On by default').mark('module-on-by-default')
                    ui.label('In the chats that haven\'t turned it on or off in their settings.') \
                        .classes('text-sm muted -mt-3')
                    form.long_text(module, 'instructions', 'Instructions', min_height='6rem', comments=True,
                                   sheet='module_instructions') \
                        .props('stack-label').mark('module-instructions')
                    form.long_text(module, 'final_instructions', 'Final instructions', min_height='4rem',
                                   comments=True, sheet='module_final') \
                        .props('stack-label').mark('module-final-instructions')
                    form.long_text(module, 'memory_instructions', 'Memory instructions', min_height='4rem',
                                   comments=True, sheet='module_memory') \
                        .props('stack-label').mark('module-memory-instructions')
            new.clear()
            ui.button('Add a module', icon='add', on_click=add).props('outline').mark('module-add')

        modules()
