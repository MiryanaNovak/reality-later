"""The Settings page: one folding section per topic (Chat, Lore books, Memory, Vector search, Sharing cards,
Appearance, Privacy, Updates, Devices).

    /settings

To add a section: add a sub-object to Settings (settings.py) and a
`with folding_panel(...)` block below, editing it with the same Form.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from nicegui import background_tasks, ui

from ..access import Access
from ..comments import uncomment
from ..compaction import DEFAULT_INSTRUCTIONS as SUMMARY_INSTRUCTIONS
from ..connections import Connection
from ..embeddings import SOURCES, DownloadError, EmbeddingModel, catalog, download, is_installed, runtime_problem, \
    uninstall
from ..memory import DEFAULT_INSTRUCTIONS as MEMORY_INSTRUCTIONS
from ..memory import DEFAULT_MAX_TOKENS
from ..prompts import DEFAULT_CONTEXT
from ..reformat import DEFAULT_RULES, INSTRUCTIONS
from ..presets import PromptPreset
from ..settings import CompactionSettings, ConnectionRef, MemorySettings, PresetRef, Settings, SettingsStore
from ..storage import JsonStore
from ..vector_files import delete_model_vectors
from . import appearance, privacy, theme
from .devices_page import DevicesSection
from .form import NOT_SET, Form, error_text
from .prompt_fields import COMMENTS_HINT, Preview, help_button, prompt_field, prompt_stats
from .widgets import confirm, folding_panel, page_bar, time_ago

if TYPE_CHECKING:
    from .sharing_page import SharingSection
    from ..updates import Updates
    from ..vectors import Vectorizer

LORE_PLACEMENT = {
    'background': 'With the background, before the chat',
    'end': 'Just before the last message',
}
LORE_PRIORITY = {
    'relevance': 'The most related to the chat first',
    'order': 'The highest Order first (as SillyTavern)',
}
EXAMPLE_DIALOGUES = {
    'make_room': 'Send them while the whole chat fits',
    'always': 'Always send them',
}
RETURN_KEY = {
    'send': 'Sends the message',
    'new_line': 'Adds a new line',
}


@dataclass
class Download:
    """A model being downloaded (in the background: it goes on if the page is left)."""
    model: EmbeddingModel
    done: int = 0
    total: int = 0
    task: asyncio.Task | None = field(default=None, repr=False)


class SettingsSection:
    def __init__(self, store: SettingsStore, connections: JsonStore[Connection], access: Access | None = None,
                 presets: JsonStore[PromptPreset] | None = None, vectors: Vectorizer | None = None,
                 sharing: SharingSection | None = None, updates: Updates | None = None) -> None:
        self.store = store
        self.connections = connections
        self.presets = presets
        self.devices = DevicesSection(access)
        self.vectors = vectors       # vector search (None: no section, in some tests)
        self.sharing = sharing       # sharing cards (None: no section, in some tests)
        self.updates = updates       # whether a newer version is out (None: no section, in some tests)
        self.download: Download | None = None

    def page(self) -> None:
        page_bar('Settings')
        try:
            settings = self.store.load()
        except ValueError as err:
            with ui.column().classes('panel gap-2').mark('settings-error'):
                ui.label('The settings file can\'t be read').classes('panel-title text-negative')
                ui.label(f'{self.store.path}: {error_text(err)}').classes('text-sm break-all')
                ui.label('Nothing is saved over it. Fix or delete the file, then reload this page.').classes('muted')
            return
        ui.label('Changes save automatically.').classes('muted')

        form = Form(on_change=lambda: self.store.save_soon(settings))
        connections = {c.id: c for c in self.connections.list()}
        self._refresh_names(settings, connections)

        with folding_panel('Chat', 'The model and prompt chats use, and the Return key', opened=True):
            self._chat_connection(settings, connections, form)
            self._chat_preset(settings, form)
            form.select(settings.chat, 'example_dialogues', 'Characters\' example dialogues', EXAMPLE_DIALOGUES,
                        hint='They show the character\'s voice, which matters most early on: once the chat is long, '
                             'it shows that voice by itself. By default, the examples then make room for it, the '
                             'last ones first.').mark('example-dialogues-setting')
            self._return_key(settings, form)

        lore = settings.lore
        with folding_panel('Lore books', 'How lore book entries are picked for a reply'):
            with ui.element('div').classes('field-grid'):
                form.number(lore, 'scan_depth', 'Messages to scan', integer=True, min=0, max=1000, optional=False,
                            hint='How many of the last messages are searched for keywords')
                form.number(lore, 'budget_percent', 'Lore budget (%)', integer=True, min=1, max=100, step=5,
                            optional=False, hint='The most of the prompt\'s space lore entries may take. Kept for '
                                                 'them, used or not (at most what the books hold)')
            form.select(lore, 'priority', 'When they don\'t all fit', LORE_PRIORITY,
                        hint='Most related: those whose keyword is in the last message go first, then the one '
                             'before, and so on; then those found in the scenario; then by meaning; then those '
                             'brought in by other entries. Among equals: the closest in meaning, then the higher '
                             'Order') \
                .mark('lore-priority')
            form.select(lore, 'placement', 'Lore and memories that come and go', LORE_PLACEMENT,
                        hint='Those always included stay with the background. Just before the last message, the '
                             'chat before it stays the same from one reply to the next: providers that cache '
                             'prompts reuse it, which is cheaper and quicker. But the AI pays more attention to '
                             'what\'s near the end') \
                .mark('lore-placement')
            chaining = form.switch(lore, 'recursive', 'Entries can trigger other entries')
            ui.label('The text of the entries found is searched for keywords too: the Council\'s entry can bring '
                     'in Lord Seravold\'s.').classes('text-sm muted -mt-3 ml-12')
            with ui.column().classes('w-full gap-3 pl-12 chaining').bind_visibility_from(chaining, 'value'):
                form.number(lore, 'recursion_levels', 'Levels', integer=True, min=1, max=9, optional=False,
                            hint='1: only entries named in those found in the chat. 2: also those named in '
                                 'these, and so on').classes('max-w-xs').mark('recursion-levels')
                form.switch(lore, 'chained_close', 'Only if close in meaning to the chat').mark('chained-close')
                ui.label('An entry brought in by another must be as close in meaning to the last messages as one '
                         'found by meaning alone. Needs vector search for lore books (below).') \
                    .classes('text-sm muted -mt-3 ml-12')
            form.switch(lore, 'whole_words', 'Match whole words')
            ui.label('On: "dragon" finds "dragons" and "dragon\'s", not "dragonfly". End a keyword with * to '
                     'allow any ending: "duel*" finds "dueling". Off: keywords are found even inside words '
                     '("art" in "start"), except those of 3 letters or fewer.') \
                .classes('text-sm muted -mt-3 ml-12').mark('whole-words-hint')
            form.switch(lore, 'case_sensitive', 'Case-sensitive')
            ui.label('Off: "Brann" also matches "brann" and "BRANN".').classes('text-sm muted -mt-3 ml-12')
            ui.label('Entries can override these three settings, and the number of messages to scan.') \
                .classes('text-sm muted')

        with folding_panel('Memory', 'What the AI keeps of each chat\'s story'):
            self._memory(settings.memory, connections, form, self._preview(settings, settings.memory, connections))

        with folding_panel('Compaction', 'Older messages sent in short, for smaller, cheaper prompts'):
            self._compaction(settings.compaction, connections, form,
                             self._preview(settings, settings.compaction, connections, background=True))

        with folding_panel('Message format', 'How messages are written: narration, dialogue, thoughts...'):
            self._format(settings, connections, form,
                         self._preview(settings, settings.format, connections, background=True))

        if self.vectors is not None:
            with folding_panel('Vector search', 'Lore entries picked by meaning too'):
                self._vector_search(settings, form)

        if self.sharing is not None:
            with folding_panel('Sharing cards',
                               'Which shared cards show, your publisher key, the relays, the publishers you blocked'):
                self.sharing.settings_panel(settings, form)

        with folding_panel('Appearance', 'Light or dark, text size, accent color'):
            self._appearance(settings)

        with folding_panel('Privacy', 'Pictures blurred when the app is opened away from home'):
            self._privacy(settings, form)

        if self.updates is not None:
            with folding_panel('Updates', 'Whether the app tells you when a new version is out'):
                self._updates(settings, form, self.updates)

        self.devices.section()

    @staticmethod
    def _return_key(settings: Settings, form: Form) -> None:
        ui.label('The Return key, when you write a message').classes('step-title mt-2')
        with ui.element('div').classes('field-grid'):
            form.select(settings.chat, 'return_key_desktop', 'On computers', RETURN_KEY).mark('return-key-desktop')
            form.select(settings.chat, 'return_key_mobile', 'On phones and tablets', RETURN_KEY) \
                .mark('return-key-mobile')
        ui.label('Either way, Shift+Return adds a new line and Ctrl+Return sends. Phones and tablets are the '
                 'devices you use by touch; pages already open change when reloaded.').classes('text-sm muted')

    # -- connections -------------------------------------------------------------------

    def _refresh_names(self, settings: Settings, connections: dict[str, Connection]) -> None:
        """Keep the remembered names of the chosen connections up to date while they exist."""
        changed = False
        for section in (settings.chat, settings.memory, settings.compaction, settings.format):
            ref = section.connection
            if ref and ref.id in connections and connections[ref.id].name != ref.name:
                section.connection = ConnectionRef(id=ref.id, name=connections[ref.id].name)
                changed = True
        preset = settings.chat.preset
        found = self.presets.get(preset.id) if preset and self.presets else None
        if preset and found and found.name != preset.name:  # renamed on the Prompts page
            settings.chat.preset = PresetRef(id=preset.id, name=found.name)
            changed = True
        if changed:
            self.store.save_soon(settings)

    def _chat_connection(self, settings: Settings, connections: dict[str, Connection], form: Form) -> None:
        chat = settings.chat
        if not connections and not chat.connection:
            with ui.row().classes('items-center gap-1').mark('no-connections'):
                ui.label('You have no connections yet: chats need one to reach a model.').classes('muted')
                ui.link('Create one', '/connections')
            return

        def context_line(connection: Connection) -> None:
            context = connection.context_window
            ui.label(f'Context size: {context:,} tokens. Longer chats are trimmed to fit.' if context else
                     f'Context size unknown: set it in the connection, or chats are trimmed to {DEFAULT_CONTEXT:,} tokens.') \
                .classes('text-sm muted -mt-1').mark('context-size')

        self._connection_choice(chat, connections, form, label='Chat connection', none_label='None chosen',
                                hint='The connection that writes the replies, unless a character or a chat has its own',
                                more=context_line)

    def _chat_preset(self, settings: Settings, form: Form) -> None:
        """Which prompt (presets.py) chats use."""
        chat = settings.chat
        presets = {p.id: p for p in sorted(self.presets.list(), key=lambda p: p.name.lower())} if self.presets else {}
        options: dict[str, str] = {NOT_SET: 'None: no instructions'} | {p.id: p.name for p in presets.values()}
        if chat.preset and chat.preset.id not in presets:
            options[chat.preset.id] = f'{chat.preset.name} (missing)'

        def choose(value: str) -> None:
            chat.preset = PresetRef(id=value, name=presets[value].name) if value in presets else None
            details.refresh()

        form.choice('Prompt', options, get=lambda: chat.preset.id if chat.preset else NOT_SET, set=choose,
                    hint='The instructions sent with every reply, unless a character or a chat has its own') \
            .mark('chat-preset')

        @ui.refreshable
        def details() -> None:
            ref = chat.preset
            with ui.row().classes('items-center gap-3 text-sm -mt-1'):
                if ref is not None and ref.id not in presets:
                    ui.label(f'Prompt "{ref.name}" is missing: it was deleted, or its file was renamed. Choose '
                             'another one.').classes('text-negative').mark('preset-missing')
                elif ref is not None:
                    ui.link('Edit this prompt', f'/prompts/{ref.id}')
                ui.link('All prompts' if presets else 'Make a prompt', '/prompts')

        details()

    @staticmethod
    def _preview(settings: Settings, section: Any, connections: dict[str, Connection], *,
                 background: bool = False) -> Preview:
        """For the section's texts for the AI (prompt_fields.py): its connection, else the chat's (Settings › Chat;
        a character's or a chat's own can differ: this is a preview)."""
        def connection() -> Connection | None:
            ref = section.connection or settings.chat.connection
            return connections.get(ref.id) if ref is not None else None
        return Preview(connection, background=background)

    def _connection_choice(self, section: Any, connections: dict[str, Connection], form: Form, *, label: str,
                           none_label: str, hint: str, more: Callable[[Connection], None] | None = None,
                           marker: str = 'connection-missing', preview: Preview | None = None) -> None:
        """A dropdown for `section.connection` (a ConnectionRef or None), with the chosen one's model below.
        `preview`: the section's texts' (prompt_fields.py), redrawn for it."""
        options: dict[str, str] = {NOT_SET: none_label} | {c.id: c.name for c in connections.values()}
        if section.connection and section.connection.id not in connections:
            options[section.connection.id] = f'{section.connection.name} (missing)'

        def choose(value: str) -> None:
            section.connection = ConnectionRef(id=value, name=connections[value].name) \
                if value in connections else None
            details.refresh()
            if preview is not None:
                preview.refresh()

        form.choice(label, options, get=lambda: section.connection.id if section.connection else NOT_SET,
                    set=choose, hint=hint)

        @ui.refreshable
        def details() -> None:
            ref = section.connection
            if ref is None:
                return
            connection = connections.get(ref.id)
            if connection is None:
                ui.label(f'Connection "{ref.name}" is missing. It was deleted, or its file was renamed: '
                         'choose another one.').classes('text-sm text-negative').mark(marker)
                return
            with ui.row().classes('items-center gap-2 text-sm muted'):
                ui.label(f'{type(connection).display_name}, model {connection.model or "not chosen yet"}.')
                ui.link('Edit connection', f'/connections/{connection.id}')
            if more:
                more(connection)

        details()

    # -- memory ------------------------------------------------------------------------

    # -- vector search -----------------------------------------------------------------

    def _vector_search(self, settings: Settings, form: Form) -> None:
        vs = settings.vectors
        models = catalog()
        ui.label('An entry then also comes into the prompt when it\'s close in meaning to the last messages, even '
                 'without its keywords: an entry about Brann the ferryman comes back when the chat talks about "the '
                 'old man at the river crossing". Keywords work as before. For lore books, it also keeps out the '
                 'entries brought in by others that aren\'t close to the chat, and puts the closest first when they '
                 'don\'t all fit (Lore books, above). It runs on this computer, with a model you download once.') \
            .classes('text-sm muted -mt-2')
        form.switch(vs, 'lore', 'For lore books').mark('vectors-lore')
        form.switch(vs, 'memory', 'For the memory').mark('vectors-memory')
        ui.label('The past events of a chat\'s memory come back with a reply when they\'re close in meaning to the '
                 'last messages, and the people too, besides those the messages name (Settings › Memory). '
                 'Without vector search, the last few events come instead.').classes('text-sm muted -mt-2')
        choice = form.select(vs, 'model', 'Model', {key: m.label for key, m in models.items()},
                             hint='English-only models don\'t understand chats in other languages. Changing the '
                                  'model vectorizes the lore books again, before the next replies.') \
            .mark('vectors-model')

        @ui.refreshable
        def state() -> None:
            self._model_state(settings, form, models.get(vs.model), state.refresh)

        def chosen() -> None:
            if self.vectors is not None:
                self.vectors.unload()  # (the next reply loads the one chosen)
            state.refresh()

        choice.on_value_change(chosen)
        state()
        form.number(vs, 'max_entries', 'At most, by meaning alone', integer=True, min=1, max=20, optional=False,
                    hint='Entries it may bring in for a reply, closest first: for the memories, and for the lore '
                         'books. They count in the same budget as those found by keywords, after them.') \
            .mark('vectors-max')

    def _model_state(self, settings: Settings, form: Form, model: EmbeddingModel | None, refresh: Callable) -> None:
        """The chosen model: downloaded or not, and how close is close enough with it."""
        vs = settings.vectors
        if model is None:
            ui.label(f'The model "{vs.model}" isn\'t one this version of the app knows: choose another one.') \
                .classes('text-sm text-negative')
            return
        models_dir = self.vectors.models_dir
        ui.label(f'{model.languages}. {model.about} License: {model.license}.').classes('text-sm muted')
        problem = runtime_problem()
        downloading = self.download if self.download and self.download.model.key == model.key else None
        with ui.column().classes('w-full gap-1').mark('vectors-state'):
            if problem:
                ui.label(f'Vector search can\'t run on this computer: {problem}.').classes('text-sm text-negative')
            elif downloading:
                self._progress(downloading, refresh)
            elif is_installed(models_dir, model):
                with ui.row().classes('items-center gap-2'):
                    ui.icon('check_circle', size='sm').classes('text-positive')
                    ui.label(f'Downloaded ({model.megabytes} MB)').classes('text-sm').mark('vectors-installed')

                    async def delete() -> None:
                        if not await confirm(f'Delete {model.name}?', 'Vector search then works again once '
                                             'it\'s downloaded again.', 'Delete'):
                            return
                        if self.vectors is not None:
                            self.vectors.unload()
                        uninstall(models_dir, model)
                        delete_model_vectors(self.vectors.data_dir, model.key)
                        refresh()

                    ui.button('Delete', icon='delete', on_click=delete).props('flat dense no-caps') \
                        .mark('vectors-delete')
            elif not model.pinned:
                ui.label('This model can\'t be downloaded yet: its files\' fingerprints aren\'t recorded in the app '
                         '(tools/pin_models.py records them).').classes('text-sm text-negative').mark('vectors-unpinned')
            else:
                with ui.row().classes('w-full items-end no-wrap gap-2'):
                    form.select(vs, 'source', 'Download from', {k: src.name for k, src in SOURCES.items()}) \
                        .classes('grow').mark('vectors-source')
                    ui.button(f'Download ({model.megabytes} MB)', icon='download',
                              on_click=lambda: self._start_download(model, vs.source, refresh)) \
                        .props('unelevated no-caps').mark('vectors-download')
                ui.label('Each file is checked before it\'s used: one that isn\'t exactly the expected one is '
                         'refused, wherever it came from.').classes('text-sm muted')
                if vs.lore:
                    ui.label('Until it\'s downloaded, lore entries are picked by their keywords only.') \
                        .classes('text-sm text-warning').mark('vectors-not-downloaded')

        def set_threshold(value: float | None) -> None:
            thresholds = dict(vs.thresholds)
            if value is None or round(value, 2) == model.threshold:
                thresholds.pop(model.key, None)
            else:
                thresholds[model.key] = round(min(1.0, max(0.0, value)), 2)
            vs.thresholds = thresholds

        form.bind(ui.number('Closeness needed', min=0, max=1, step=0.01, format='%.2f',
                            placeholder=f'{model.threshold:.2f}'),
                  lambda: vs.threshold(model.key, model.threshold), set_threshold,
                  hint=f'From 0 (unrelated) to 1: higher brings in fewer entries. Each model has its own scale: '
                       f'{model.threshold:.2f} by default for this one. The prompt view shows how close each entry '
                       f'was.').mark('vectors-threshold')

    def _start_download(self, model: EmbeddingModel, source: str, refresh: Callable) -> None:
        if self.download is not None:
            ui.notify(f'{self.download.model.name} is being downloaded: wait for it, or stop it.')
            return
        state = self.download = Download(model)

        def progress(done: int, total: int) -> None:
            state.done, state.total = done, total

        async def run() -> None:
            try:
                await download(model, self.vectors.models_dir, source, on_progress=progress)
                if self.vectors is not None:
                    self.vectors.unload()
                _notify_all(f'{model.name} is downloaded: vector search can use it.', 'positive')
            except asyncio.CancelledError:
                pass
            except DownloadError as e:
                _notify_all(f'Not downloaded: {e}', 'negative')
            except Exception as e:  # (a disk full...)
                _notify_all(f'Not downloaded: {e}', 'negative')
            finally:
                self.download = None

        state.task = background_tasks.create(run(), name=f'download {model.key}')
        refresh()

    def _progress(self, state: Download, refresh: Callable) -> None:
        bar = ui.linear_progress(value=0, show_value=False).props('rounded size=8px').mark('vectors-progress')
        with ui.row().classes('w-full items-center justify-between'):
            text = ui.label('Downloading…').classes('text-sm muted')

            def stop() -> None:
                if state.task:
                    state.task.cancel()

            ui.button('Stop', icon='close', on_click=stop).props('flat dense no-caps').mark('vectors-stop')

        def update() -> None:
            if self.download is not state:  # done (or stopped): show what's next
                timer.cancel()
                refresh()
                return
            if state.total:
                bar.value = state.done / state.total
                text.text = f'Downloading… {state.done / 1e6:.0f} / {state.total / 1e6:.0f} MB'

        timer = ui.timer(0.3, update)

    def _appearance(self, settings: Settings) -> None:
        look = appearance.device_look()

        def changed() -> None:
            appearance.change_look(look)

        ui.label('On this device').classes('step-title')
        ui.label('Each device keeps its own: your phone can be dark and your computer light.') \
            .classes('text-sm muted -mt-2')
        with ui.column().classes('gap-1'):
            ui.label('Light or dark').classes('text-sm')
            ui.toggle(appearance.MODES, value=look.mode,
                      on_change=lambda e: (setattr(look, 'mode', e.value), changed())) \
                .props('no-caps unelevated toggle-color=primary').mark('look-mode')
        with ui.column().classes('gap-1'):
            ui.label('Text size in chats').classes('text-sm')
            ui.toggle({key: label for key, (label, _) in appearance.SIZES.items()}, value=look.size,
                      on_change=lambda e: (setattr(look, 'size', e.value), changed())) \
                .props('no-caps unelevated toggle-color=primary').mark('look-size')

        ui.label('On every device').classes('step-title mt-3')

        @ui.refreshable
        def swatches() -> None:
            current = settings.appearance.accent if settings.appearance.accent in theme.ACCENTS \
                else theme.DEFAULT_ACCENT
            with ui.row().classes('gap-3 items-start').mark('accents'):
                for name, (label, light, dark) in theme.ACCENTS.items():
                    with ui.column().classes('items-center gap-1'):
                        with ui.button(on_click=lambda n=name: choose(n)) \
                                .props(f'round unelevated aria-label="{label}" aria-pressed={str(name == current).lower()}') \
                                .classes('accent-swatch' + (' chosen' if name == current else '')) \
                                .style(f'--swatch-light: {light}; --swatch-dark: {dark}').mark(f'accent-{name}'):
                            if name == current:
                                ui.icon('check')
                        ui.label(label).classes('text-xs' + ('' if name == current else ' muted'))

        def choose(name: str) -> None:
            settings.appearance.accent = name
            self.store.save(settings)
            css = theme.accent_css(name)
            ui.run_javascript(f'document.getElementById("rp-accent").textContent = {json.dumps(css)}')
            swatches.refresh()

        ui.label('Accent color: buttons, links and highlights. Pages open elsewhere change when reloaded.') \
            .classes('text-sm muted -mt-2')
        swatches()

    @staticmethod
    def _privacy(settings: Settings, form: Form) -> None:
        def switched(on: bool) -> None:
            privacy.changed(on)
            status.refresh()

        form.switch(settings.privacy, 'blur_away', 'Blur pictures away from home') \
            .on_value_change(lambda e: switched(bool(e.value))).mark('privacy-blur-away')
        ui.label('When the app is opened from the internet, or through a service like Tailscale, every picture is '
                 'blurred, on every page: characters\', personas\', those in descriptions and in chats. On this '
                 'computer and on your home network, they show. It keeps them from the eyes of people around you; '
                 'the pictures still reach that browser.').classes('text-sm muted -mt-3 ml-12')

        @ui.refreshable
        def status() -> None:
            place, on = privacy.this_place(), settings.privacy.blur_away
            text = {
                'computer': 'This browser is on this computer: its pictures show.',
                'home': 'This browser connects from your home network: its pictures show.',
                'away': 'This browser connects from away from home: its pictures are blurred.' if on else
                        'This browser connects from away from home: its pictures would be blurred.',
            }[place]
            with ui.row().classes('items-center no-wrap gap-2').mark(f'privacy-{place}'):
                ui.icon({'computer': 'computer', 'home': 'home', 'away': 'public'}[place], size='1.2em') \
                    .classes('text-primary')
                ui.label(text).classes('text-sm')

        status()

    @staticmethod
    def _updates(settings: Settings, form: Form, updates: Updates) -> None:
        form.switch(settings.updates, 'notify', 'Tell me when a new version is out') \
            .on_value_change(lambda e: updates.set_notify(bool(e.value))).mark('updates-notify')
        ui.label('Once a day, the app asks GitHub, where it\'s published, for its latest version: GitHub sees this '
                 'computer\'s internet address, and nothing else. A notice at the top of every page then says '
                 'when a newer one is out.').classes('text-sm muted -mt-3 ml-12')
        checking = [False]

        @ui.refreshable
        def status() -> None:
            state, newer = updates.state, updates.newer()
            with ui.column().classes('gap-1').mark('updates-status'):
                ui.label(f'This is version {updates.current}.')
                if checking[0]:
                    with ui.row().classes('items-center gap-2'):
                        ui.spinner(size='1.2em')
                        ui.label('Asking GitHub…').classes('text-sm muted')
                elif newer is not None:
                    with ui.row().classes('items-center gap-2'):
                        ui.label(f'{newer.version} is out.').classes('text-sm')
                        ui.link('Get it', newer.url, new_tab=True).classes('text-sm').mark('updates-get')
                elif state.error and state.tried_at is not None:
                    ui.label(f'Couldn\'t check ({_ago(state.tried_at)}): {state.error}.').classes('text-sm muted')
                elif state.checked_at is not None:
                    ui.label(f'It\'s the latest (checked {_ago(state.checked_at)}).').classes('text-sm muted')
                else:
                    ui.label('Not checked yet.').classes('text-sm muted')

        async def check_now() -> None:
            checking[0] = True
            button.disable()
            status.refresh()
            try:
                await updates.check()
            finally:
                checking[0] = False
                button.enable()
                status.refresh()

        with ui.row().classes('w-full items-center justify-between gap-2 no-wrap'):
            status()
            button = ui.button('Check now', on_click=check_now).props('outline dense').classes('px-3') \
                .mark('updates-check-now')

    def _memory(self, memory: MemorySettings, connections: dict[str, Connection], form: Form,
                preview: Preview | None = None) -> None:
        form.switch(memory, 'enabled', 'Keep a memory of each chat')
        ui.label('As old messages leave the prompt (with compaction on, their summaries), the AI writes down what '
                 'must not be lost: what\'s tracked about your persona (by default, their clothing, condition and '
                 'what they carry; a character can have its own, in its editor), the characters you met, '
                 'the plotlines still open, the people, and the events, each with its day. It reads them, about 15 at '
                 'a time, just before the prompt has to drop them, in the background, and they leave once it has: a '
                 'message is always in the prompt or in the memory. Every reply gets where things stood before the '
                 'chat in the prompt, and the people and past events the last messages bring back (the prompt\'s '
                 'Memory text says how). Each chat\'s Memory page (its ⋮ menu) shows what it keeps, and where you '
                 'set how your persona starts.').classes('text-sm muted -mt-2')
        self._connection_choice(memory, connections, form, label='Memory connection',
                                none_label='Same as the chat\'s connection', marker='memory-connection-missing',
                                preview=preview, hint='A capable model does it well, much better with thinking on. '
                                                      'The chat\'s: its own, its character\'s, or the one above')
        with ui.element('div').classes('field-grid'):
            # stack-label: the label stays on top, so the default shows in the empty field
            form.number(memory, 'temperature', 'Temperature', min=0, max=2, step=0.05,
                        placeholder='The model\'s (default)',
                        hint='Instead of the connection\'s').props('stack-label')
            form.number(memory, 'max_tokens', 'Max answer length (tokens)', integer=True, min=1, step=1000,
                        placeholder=f'{DEFAULT_MAX_TOKENS:,} (default)',
                        hint='Thinking included: a busy batch can take 16,000').props('stack-label')
            form.number(memory, 'budget_percent', 'Memory room (%)', integer=True, min=1, max=100, step=5,
                        optional=False, hint='Share of a chat prompt kept for the memory, used or not')

        self._instructions_editor(memory, form, label='Memory instructions', default=MEMORY_INSTRUCTIONS,
                                  marker='memory', height=14, preview=preview, whose='memory',
                                  field='update_instructions')
        ui.label('The app writes three parts of them: {{fields}}, your persona\'s fields (the character\'s, or '
                 'Clothing, Condition and Carrying), each with what to keep in it; {{modules}}, the memory instructions of the prompt\'s modules on in the '
                 'chat; {{shape}}, the answer\'s shape. Without {{modules}} or {{shape}}, they go at the end. {{char}}, '
                 '{{user}}, {{day}} (the last day of the messages read) and the pronoun placeholders work too. The '
                 'app reads the answer only in that shape: change what it asks for, not its shape.') \
            .classes('text-sm muted mt-2').mark('memory-parts')
        ui.label('With them, the AI is given the scenario, your persona\'s description, the lore book entries the '
                 'messages bring in, the memory so far (the people the messages name, the last events), and the '
                 'messages, each with the day it starts on.').classes('text-sm muted').mark('memory-material')
        form.preview = preview  # (the prefill's: the memory connection's)
        form.long_text(memory, 'prefill', 'Prefill', min_height='3rem', comments=True).props('stack-label') \
            .classes('mt-4').mark('memory-prefill')
        form.preview = None
        ui.label('The start of each answer, written for the AI: it goes on from it, at the very end of the request. '
                 'Empty, or only spaces (or comments): no prefill. {{char}}, {{user}}, {{day}} and the pronoun '
                 'placeholders work here too. Not every model or server allows it: if updates fail, or ignore it, '
                 'empty it.').classes('text-sm muted -mt-2')
        ui.label('The answer is read from the prefill on, so it can start the JSON, or open the AI\'s thinking '
                 '(<think>, and the start of short notes, to keep it short): the JSON is then what follows it. With a '
                 'local model that\'s let think, the prefill is the start of its thinking: no <think> needed.') \
            .classes('text-sm muted').mark('memory-prefill-hint')
        form.switch(memory, 'enforce_shape', 'Hold the answer to its shape').classes('mt-2').mark('memory-enforce-shape')
        ui.label('The server is given the answer\'s shape (a JSON schema) and makes the AI write only that. Where the '
                 'server can\'t, it\'s asked again without. Off: the answer is only checked, and what\'s off in it is '
                 'left out.').classes('text-sm muted -mt-1')

    # -- compaction (compaction.py) -------------------------------------------------------------------------

    def _compaction(self, compaction: CompactionSettings, connections: dict[str, Connection], form: Form,
                    preview: Preview | None = None) -> None:
        form.switch(compaction, 'enabled', 'Send older messages as summaries').mark('compaction-enabled')
        ui.label('The last messages go in full; the older ones in short, an exchange at a time (a message of yours '
                 'and what the AI wrote after it), summarized by a cheap model in the background after each reply. '
                 'The prompt is smaller, so cheaper and quicker, and the AI follows the recent messages better. '
                 'The memory still reads the messages themselves.').classes('text-sm muted -mt-2')
        ui.label('With it on, a smaller context size is enough: lower it in the chat connection (Connections › '
                 'Model) to keep prompts small. The story so far stays in them, in short; what leaves them is '
                 'kept by the memory.').classes('text-sm muted').mark('compaction-context-hint')
        self._connection_choice(compaction, connections, form, label='Summaries connection',
                                none_label='Same as the chat\'s connection', marker='compaction-connection-missing',
                                preview=preview, hint='A cheap, fast model does this well: each summary is a short paragraph. A '
                                     'Local model connection runs one on this computer. The chat\'s: its own, its '
                                     'character\'s, or the one above')
        with ui.element('div').classes('field-grid'):
            form.number(compaction, 'keep_full', 'Last messages in full', integer=True, min=2, max=200,
                        optional=False, hint='Those are never summarized: the AI sees the recent scene as it was '
                                             'written').mark('compaction-keep-full')
            form.number(compaction, 'batch', 'Exchanges swapped at a time', integer=True, min=1, max=50,
                        optional=False, hint='Summaries replace the older messages this many at a time, so that the '
                                             'start of the prompt stays the same (and cached) in between') \
                .mark('compaction-batch')
        self._instructions_editor(compaction, form, label='Summary instructions', default=SUMMARY_INSTRUCTIONS,
                                  marker='compaction', height=10, preview=preview, whose='summaries')
        ui.label('With them, the AI is given the exchange, and the two summaries before it, to know who\'s who. '
                 'In the exchange, your messages start with your persona\'s name and the AI\'s with "Narrator:". '
                 'In your instructions, {{char}} is still the character\'s name.') \
            .classes('text-sm muted mt-2').mark('compaction-narrator')
        form.preview = preview  # (the prefill's: the summaries connection's)
        form.long_text(compaction, 'prefill', 'Prefill', min_height='3rem', comments=True).props('stack-label') \
            .classes('mt-4').mark('compaction-prefill')
        form.preview = None
        ui.label('The start of each summary, written for the AI: it goes on from it, at the very end of the request. '
                 'Empty, or only spaces (or comments): no prefill. {{char}}, {{user}} and the pronoun placeholders '
                 'work here too. Not every model or server allows it: if summaries fail, or ignore it, empty it.') \
            .classes('text-sm muted -mt-2')
        form.switch(compaction, 'keep_prefill', 'Keep it in the summary').mark('compaction-keep-prefill')
        ui.label('On, the summary starts with it. Off, it\'s only what the AI wrote after it. Either way, if the AI '
                 'thinks first (a prefill can open its thinking: <think>), the summary is what follows its '
                 'thinking. With a local model that\'s let think, the prefill is the start of its thinking: no '
                 '<think> needed, and it\'s never kept.').classes('text-sm muted -mt-3')

    # -- the message format ------------------------------------------------------------------------------

    def _format(self, settings: Settings, connections: dict[str, Connection], form: Form,
                preview: Preview | None = None) -> None:
        fmt = settings.format
        ui.label('The marks messages use, for narration, dialogue, thoughts... Write {{format}} in a prompt\'s '
                 'instructions to send these rules with every reply (Prompts). Characters written in another way '
                 'can be reformatted to follow them: Reformat, in their First messages and Example dialogues.') \
            .classes('text-sm muted -mt-2')

        def set_rules(value: str | None) -> None:
            value = value or ''
            fmt.rules = '' if value.strip() == DEFAULT_RULES.strip() else value
            state.refresh()

        editor = ui.textarea('Your message format') \
            .props('autogrow stack-label input-style="min-height: 9rem"').mark('format-rules')
        form.bind(editor, lambda: fmt.rules or DEFAULT_RULES, set_rules)

        @ui.refreshable
        def state() -> None:
            with ui.row().classes('w-full items-center gap-2 -mt-2 text-sm muted'):
                ui.space()
                if not fmt.rules:
                    ui.label('The default format.').mark('format-default')
                else:
                    ui.label('Only comments: the default format is used.' if not uncomment(fmt.rules).strip()
                             else 'Your own format.').mark('format-own')
                    ui.button('Reset to default', icon='restart_alt',
                              on_click=lambda: editor.set_value(DEFAULT_RULES)) \
                        .props('flat dense no-caps').mark('format-reset')

        state()
        prompt_field(editor, preview, stats=state.refresh)
        _hint('the reformat connection\'s (in a prompt, with {{format}}: the chat\'s)')
        self._connection_choice(fmt, connections, form, label='Reformat connection',
                                none_label='Same as the chat\'s connection', marker='format-connection-missing',
                                preview=preview,
                                hint='A cheap model does it well: it only moves the marks. The chat\'s: the '
                                     'character\'s own, or the one above')
        ui.label('Reformatting sends each text on its own, with your format in these instructions. The answer is '
                 'checked: it\'s used only if its words are the text\'s, and you see each one before it\'s '
                 'applied.').classes('text-sm muted mt-2')
        ui.label(INSTRUCTIONS.replace('{rules}', '(your message format)')).classes('prompt-text') \
            .mark('format-instructions')

    @staticmethod
    def _instructions_editor(section: Any, form: Form, *, label: str, default: str, marker: str,
                             height: int, preview: Preview | None = None, whose: str = '',
                             field: str = 'instructions') -> None:
        """`section.instructions` (or its `field`), showing the default ones until you change them ('' is saved for
        the default)."""
        def set_value(value: str | None) -> None:
            value = value or ''
            setattr(section, field, '' if value.strip() == default.strip() else value)
            state.refresh()

        editor = ui.textarea(label) \
            .props(f'autogrow stack-label input-style="min-height: {height}rem"').mark(f'{marker}-instructions')
        form.bind(editor, lambda: getattr(section, field) or default, set_value)

        @ui.refreshable
        def state() -> None:
            own = getattr(section, field)
            with ui.row().classes('w-full items-center gap-2 -mt-2 text-sm muted'):
                ui.label(prompt_stats(editor.value or '', preview))
                ui.space()
                if not own:
                    ui.label('Empty: the default instructions are used.' if not (editor.value or '').strip()
                             else 'The default instructions.').mark(f'{marker}-default')
                else:
                    ui.label('Only comments: the default instructions are used.'
                             if not uncomment(own).strip() else 'Your own instructions.') \
                        .mark(f'{marker}-own')
                    ui.button('Reset to default', icon='restart_alt',
                              on_click=lambda: editor.set_value(default)) \
                        .props('flat dense no-caps').mark(f'{marker}-reset')

        state()
        prompt_field(editor, preview, stats=state.refresh)
        _hint(f'the {whose} connection\'s' if whose else '')


def _hint(whose: str) -> None:
    """Under a text for the AI: comments and conditions, and whose model its conditions are about."""
    with ui.row().classes('w-full items-center gap-x-2 gap-y-0'):
        ui.label(f'{COMMENTS_HINT}' + (f' Here, conditions are about {whose}.' if whose else '')) \
            .classes('text-sm muted')
        help_button()


def _ago(seconds: int) -> str:
    """'5 minutes ago', 'yesterday'... (widgets.time_ago), of a time in Unix seconds."""
    return time_ago(datetime.fromtimestamp(seconds, timezone.utc))


def _notify_all(message: str, kind: str) -> None:
    """A notice in every tab open on the app (a download finishes in the background, maybe after the page was left)."""
    from nicegui import Client
    for client in list(Client.instances.values()):
        if client.has_socket_connection:
            with client:
                ui.notify(message, type=kind)
