"""The fields shown when editing a connection, one editor per connection type.

Each editor is a function decorated with @editor_for(SomeConnectionClass).
A subclass without its own editor uses its parent's. Shared parts (the model
picker, generation settings) are plain functions the editors call.

Adding a field to a connection class? Add one form.xxx(...) line here.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable

from nicegui import background_tasks, ui

from .. import APP_NAME
from ..connections import (
    Connection, ModelError, ModelInfo, ModelReasoning, OpenAICompatibleConnection, OpenAIStyleConnection,
    OpenRouterConnection,
)
from ..embeddings import SOURCES
from ..local_models import (
    RUNS_ON, RUNTIME, Card, Download, DownloadError, LocalConnection, LocalModel, build_key, pick_card, platform_name,
    size_text, why_no_card,
)
from .form import Form
from .widgets import Dialog, confirm, folding_panel, panel

Editor = Callable[[Connection, Form], None]
EDITORS: dict[type, Editor] = {}

KIND_ICONS = {'openrouter': 'hub', 'openai_compatible': 'dns', 'local': 'computer'}


def editor_for(cls: type[Connection]) -> Callable[[Editor], Editor]:
    def decorator(fn: Editor) -> Editor:
        EDITORS[cls] = fn
        return fn
    return decorator


def build_editor(conn: Connection, form: Form) -> None:
    for cls in type(conn).__mro__:
        if cls in EDITORS:
            EDITORS[cls](conn, form)
            return
    ui.label(f'There is no editor for {type(conn).display_name} connections yet.').classes('muted')


def kind_icon(conn: Connection) -> str:
    return KIND_ICONS.get(getattr(conn, 'kind', ''), 'cable')


# -- editors ----------------------------------------------------------------------

LOCAL_PRESETS = {
    'LM Studio': 'http://localhost:1234/v1',
    'Ollama': 'http://localhost:11434/v1',
    'llama.cpp': 'http://localhost:8080/v1',
    'KoboldCpp': 'http://localhost:5001/v1',
}

REASONING_OPTIONS = {
    '': 'Model default', 'none': 'Off', 'minimal': 'Minimal', 'low': 'Low', 'medium': 'Medium',
    'high': 'High', 'xhigh': 'Very high', 'max': 'Maximum',
}
CHECK_MODEL_LIST = True  # how the model thinks, looked up in OpenRouter's model list as it's typed or opened (not in
#                         tests: no network)
TYPING_PAUSE = 0.8      # seconds: a model id typed is looked up once the typing pauses


def find_model(models: list[ModelInfo], model: str) -> ModelInfo | None:
    """The model in the list: by its id, or, with a suffix the list doesn't have (OpenRouter's ":nitro", ":floor",
    ":online"...: shortcuts for how it's routed), by the id before it."""
    found = next((m for m in models if m.id == model), None)
    if found is None and ':' in model:
        found = next((m for m in models if m.id == model.rsplit(':', 1)[0]), None)
    return found


def effort_options(info: ModelReasoning | None, current: str | None) -> dict[str, str]:
    """The reasoning efforts to offer: those the model takes, as its model list says (all, if not known). Its
    default, named; Off, unless it must think. The one set, if the model doesn't take it, still there, said so."""
    if info is None:
        return dict(REASONING_OPTIONS)
    default = 'Off' if info.default_on is False else REASONING_OPTIONS.get(info.default or '', '')
    options = {'': f'Model default ({default})' if default and info.thinks else 'Model default'}
    if info.thinks:
        options.update({k: v for k, v in REASONING_OPTIONS.items() if k and info.takes(k)})
    if current and current not in options:
        options[current] = f'{REASONING_OPTIONS.get(current, current)} (not for this model)'
    return options


def effort_note(info: ModelReasoning | None, current: str | None) -> tuple[str, str]:
    """What to say of the effort set, for this model (and how: 'muted', 'warning', 'negative'), or ('', '')."""
    if info is None:
        return '', ''
    if not info.thinks:
        if not current:
            return 'This model doesn\'t think: there\'s no effort to set.', 'muted'
        return 'This model doesn\'t think: the effort set does nothing for it. Choose "Model default".', 'warning'
    if current == 'none' and info.mandatory:
        return ('This model always thinks: it refuses requests with thinking off, so replies would fail. Choose '
                'another effort.'), 'negative'
    if not info.takes(current):
        return (f'This model doesn\'t have "{REASONING_OPTIONS.get(current or "", current)}": OpenRouter uses the '
                f'nearest effort it has.'), 'warning'
    return '', ''

EXTEND_METHODS = {
    'instruction': 'With a hidden instruction (works with every model)',
    'prefill': 'By prefill: the model writes the rest of its own message',
}

SYSTEM_IN_CHAT = {
    'system': 'Send as system messages',
    'user': 'Send as user messages (for models that only read the first system message)',
}

# OpenRouter's precisions (its provider routing's "quantizations"), in its order; unknown: providers that don't say
QUANTIZATIONS = ['int4', 'int8', 'fp4', 'mxfp4', 'nvfp4', 'fp6', 'fp8', 'mxfp8', 'fp16', 'bf16', 'fp32', 'unknown']


@editor_for(OpenRouterConnection)
def openrouter_editor(conn: OpenRouterConnection, form: Form) -> None:
    with panel('Access'):
        form.text(conn, 'name', 'Name')
        form.text(conn, 'api_key', 'API key', password=True, hint='Create one at openrouter.ai/keys')

    models: list[ModelInfo] = []        # OpenRouter's model list, once loaded (the picker's too)
    missing = {'model': ''}             # a model id typed that the list doesn't have
    typing = {'count': 0}

    @ui.refreshable
    def reasoning() -> None:
        """The efforts the model takes (as its model list says: all, if not known)."""
        info = conn.reasoning_info
        if info is None or info.thinks or conn.reasoning_effort:
            form.select(conn, 'reasoning_effort', 'Reasoning effort', effort_options(info, conn.reasoning_effort),
                        hint='For thinking models. More effort is slower and costs more') \
                .on_value_change(lambda: note.refresh()).mark('reasoning-effort')
        note()

    @ui.refreshable
    def note() -> None:
        text, kind = effort_note(conn.reasoning_info, conn.reasoning_effort)
        if conn.model and missing['model'] == conn.model:
            text, kind = (f'OpenRouter\'s model list has no "{conn.model}": check the model id. Every reasoning '
                          f'effort is offered meanwhile.'), 'warning'
        if text:
            ui.label(text).classes(f'text-sm {"muted" if kind == "muted" else f"text-{kind}"} -mt-2') \
                .mark('reasoning-note')

    def keep(info: ModelReasoning | None) -> None:
        """How the model thinks, kept with the connection (if it changed)."""
        if info is not None and info != conn.model_reasoning:
            conn.model_reasoning = info
            if form.on_change:
                form.on_change()

    async def look_up(model: str) -> None:
        """The model, looked up in OpenRouter's model list (loaded once): how it thinks, kept; not there, said.
        Can't be loaded (offline, say): nothing changes."""
        if not model or not CHECK_MODEL_LIST:
            return
        if not models:
            try:
                models.extend(await conn.list_models())
            except (ModelError, OSError):
                return
        if conn.model != model:  # (typed on meanwhile)
            return
        found = find_model(models, model)
        missing['model'] = '' if found is not None else model
        if found is not None and found.reasoning is not None:
            keep(found.reasoning.model_copy(update={'model': model}))
        reasoning.refresh()

    async def typed() -> None:
        """A model id typed: looked up once the typing pauses."""
        typing['count'] += 1
        count = typing['count']
        await asyncio.sleep(TYPING_PAUSE)
        if count == typing['count']:
            await look_up(conn.model)

    def changed(info: ModelInfo | None) -> None:
        """A model picked from the list (how it thinks: kept, even if it's the model already set), or typed (looked
        up when the typing pauses)."""
        if info is not None:
            missing['model'] = ''
            keep(info.reasoning)
        else:
            background_tasks.create(typed(), name='model typed')
        reasoning.refresh()

    model_panel(conn, form, extra=reasoning, on_model=changed, models=models)
    ui.timer(0.1, lambda: look_up(conn.model), once=True)  # (opened: checked again, OpenRouter may change it)
    generation_panel(conn, form)

    p = conn.provider
    with folding_panel('Provider routing', 'Which companies hosting the model OpenRouter may use'):
        form.select(p, 'data_collection', 'Data policy', {
            'allow': 'Allow all providers',
            'deny': 'Skip providers that may store or train on prompts',
        })
        form.select(p, 'sort', 'Prefer', {
            '': 'OpenRouter default', 'price': 'Lowest price', 'throughput': 'Fastest output',
            'latency': 'Quickest first word',
        })
        form.chips(p, 'order', 'Try these providers first',
                   hint='e.g. deepinfra, together. Press Enter after each. With any, OpenRouter no longer keeps '
                        'each chat on the provider that has its start cached')
        form.switch(p, 'allow_fallbacks', 'Use other providers when those are unavailable')
        form.chips(p, 'only', 'Use only these providers', hint='Empty means any provider')
        form.chips(p, 'ignore', 'Never use these providers')
        form.multi_select(p, 'quantizations', 'Allowed precisions', QUANTIZATIONS,
                          hint='Empty means any. The 4-bit ones (int4, fp4, mxfp4, nvfp4) can hurt quality')

    with folding_panel('Advanced'):
        form.text(conn, 'app_name', 'App name', placeholder=APP_NAME,
                  hint=f'Shown in your OpenRouter activity page. Empty: {APP_NAME}')
        form.text(conn, 'app_url', 'App URL', hint='Optional, sent along with the app name')
        form.text(conn, 'base_url', 'Base URL')
        form.number(conn, 'timeout', 'Timeout (seconds)', min=1, step=10, optional=False,
                    hint='How long to wait for the model before giving up')
        form.switch(conn, 'echo_upstream', 'Keep what OpenRouter sends the provider').mark('echo-upstream')
        ui.label('To see how OpenRouter passes your settings on: each reply\'s Details, and each memory request, then '
                 'show what the app sent it and what the provider got. It keeps the whole prompt twice with each, '
                 'so turn it off when you\'re done.').classes('text-sm muted -mt-2')


@editor_for(OpenAICompatibleConnection)
def compatible_editor(conn: OpenAICompatibleConnection, form: Form) -> None:
    with panel('Server'):
        form.text(conn, 'name', 'Name')
        url = form.text(conn, 'base_url', 'Base URL', hint='Usually ends with /v1')
        with ui.row().classes('items-center gap-1 -mt-1'):
            ui.label('Fill in for').classes('text-sm muted mr-1')
            for label, value in LOCAL_PRESETS.items():
                ui.chip(label, on_click=lambda v=value: url.set_value(v)).props('outline dense clickable')
        form.text(conn, 'api_key', 'API key', password=True,
                  hint='Leave empty if the server doesn\'t need one')
    model_panel(conn, form)
    generation_panel(conn, form)
    with folding_panel('Advanced'):
        form.number(conn, 'timeout', 'Timeout (seconds)', min=1, step=10, optional=False,
                    hint='Local models can be slow on long chats')


@editor_for(LocalConnection)
def local_editor(conn: LocalConnection, form: Form) -> None:
    models = {m.key: m for m in RUNTIME.catalog().models}
    with panel('Model', 'It runs on this computer, with llama.cpp: no account, nothing sent anywhere.'):
        form.text(conn, 'name', 'Name')
        options = {key: m.label for key, m in models.items()}
        if conn.model not in options:
            options[conn.model] = f'{conn.model} (unknown)'
        choice = form.select(conn, 'model', 'Model', options).mark('local-model')

        @ui.refreshable
        def about() -> None:
            _about(models.get(conn.model))

        about()
        runs_on = None
        if RUNTIME.offers('vulkan') or conn.runs_on != 'cpu':  # (not on a Mac: no Vulkan build)
            build = RUNTIME.catalog().llama_cpp.build(build_key('vulkan'))
            runs_on = form.select(conn, 'runs_on', 'Runs on', RUNS_ON,
                                  hint='A graphics card is much faster. Its own llama.cpp is downloaded the first time'
                                  + (f' ({size_text(build.size / 1e6)})' if build else '')).mark('local-runs-on')

        @ui.refreshable
        def state() -> None:
            _local_state(conn, models.get(conn.model), form, state.refresh)

        choice.on_value_change(lambda: (about.refresh(), state.refresh()))
        if runs_on is not None:
            runs_on.on_value_change(lambda: state.refresh())
        state()
    with panel('Running it', 'Changes apply from the next call.'):
        with ui.element('div').classes('field-grid'):
            form.number(conn, 'context_window', 'Context size (tokens)', integer=True, min=512, max=262_144,
                        step=1024, optional=False,
                        hint='What it reads at once. More takes more memory: 8192 suits summaries') \
                .mark('local-context')
            form.number(conn, 'threads', 'Processor threads', integer=True, min=1, max=512, placeholder='Automatic',
                        hint='Empty: llama.cpp\'s choice').props('stack-label').mark('local-threads')
            form.number(conn, 'idle_minutes', 'Unloaded after (minutes unused)', integer=True, min=1, max=1440,
                        optional=False, hint='Frees its memory. Loading it again takes a few seconds') \
                .mark('local-idle')
        form.switch(conn, 'thinking', 'Let it think before answering').mark('local-thinking')
        ui.label('Only for models that can. Much slower on a processor. A prefill (the prompt\'s, the summaries\') is '
                 'then the start of its thinking.').classes('text-sm muted -mt-3 ml-12')
        form.select(conn, 'system_in_chat', 'Instructions inside the chat', SYSTEM_IN_CHAT)
        form.select(conn, 'extend_method', 'Extending a reply', EXTEND_METHODS,
                    hint='Prefill is the most seamless, and llama.cpp allows it')
    generation_panel(conn, form)
    with folding_panel('Advanced'):
        form.number(conn, 'timeout', 'Timeout (seconds)', min=1, step=10, optional=False,
                    hint='How long a call may wait: its turn (one call at a time), then the model')


def _about(model: LocalModel | None) -> None:
    """The model chosen: what it's like (or that this version doesn't know it)."""
    if model is None:
        ui.label('This model isn\'t one this version of the app knows: choose another one.') \
            .classes('text-sm text-negative -mt-2').mark('local-unknown')
    else:
        ui.label(f'{model.about} Needs about {model.memory_gb:g} GB of memory. License: {model.license}.') \
            .classes('text-sm muted -mt-2')


def _local_state(conn: LocalConnection, model: LocalModel | None, form: Form, refresh: Callable[[], None]) -> None:
    """The model chosen, and the llama.cpp it runs with (for the processor, or graphics cards): downloaded or not
    (with the button to), loaded or not, and what went wrong; on a graphics card, which."""
    if model is None:
        return
    state = RUNTIME.state(model, conn.runs_on)
    with ui.column().classes('w-full gap-1').mark('local-state', f'local-{state}'):
        if state == 'unsupported':
            ui.label(f'There\'s no ready-made llama.cpp for this computer ({platform_name(build_key(conn.runs_on))})'
                     + ('. Choose the processor.' if conn.runs_on != 'cpu' else '.')).classes('text-sm text-negative')
        elif state == 'unpinned':
            ui.label('It can\'t be downloaded yet: its files\' fingerprints aren\'t recorded in the app '
                     '(tools/pin_local_models.py records them).').classes('text-sm text-negative')
        elif state == 'downloading':
            _download_progress(RUNTIME.downloads[model.key], refresh)
        elif state == 'installed':
            _installed(model, refresh)
            if conn.runs_on == 'vulkan':
                _cards(conn, form)
        else:
            source = {'value': 'huggingface'}
            with ui.row().classes('w-full items-end no-wrap gap-2'):
                ui.select({k: src.name for k, src in SOURCES.items()}, label='Download from', value='huggingface',
                          on_change=lambda e: source.update(value=e.value)).classes('grow').mark('local-source')

                def start() -> None:
                    RUNTIME.start_download(model, source['value'], conn.runs_on)
                    refresh()

                ui.button(f'Download ({size_text(RUNTIME.to_download(model, conn.runs_on) / 1e6)})', icon='download',
                          on_click=start).props('unelevated no-caps').mark('local-download')
            program = 'llama.cpp for graphics cards' if conn.runs_on == 'vulkan' else 'llama.cpp'
            ui.label(f'With {program}, the program that runs it, if it isn\'t there yet. Each file is checked before '
                     'it\'s used: one that isn\'t exactly the expected one is refused.').classes('text-sm muted')
        if problem := RUNTIME.problems.get(model.key):
            ui.label(problem).classes('text-sm text-negative break-words').mark('local-problem')


def _installed(model: LocalModel, refresh: Callable[[], None]) -> None:
    with ui.row().classes('items-center gap-2'):
        ui.icon('check_circle', size='sm').classes('text-positive')
        ui.label(f'Downloaded ({size_text(model.megabytes)})').classes('text-sm').mark('local-installed')
        loaded = ui.label().classes('text-sm muted').mark('local-loaded')

        async def unload() -> None:
            await RUNTIME.unload(model)
            refresh()

        async def delete() -> None:
            if not await confirm(f'Delete {model.name}?', 'Connections using it then work again once it\'s '
                                 'downloaded again.', 'Delete'):
                return
            await RUNTIME.uninstall(model)
            refresh()

        unload_button = ui.button('Unload', icon='eject', on_click=unload).props('flat dense no-caps') \
            .mark('local-unload')
        ui.button('Delete', icon='delete', on_click=delete).props('flat dense no-caps').mark('local-delete')

    def show() -> None:
        running = RUNTIME.running(model) is not None
        loaded.text = '· loaded, ready' if running else '· loads at the first call (a few seconds)'
        unload_button.set_visibility(running)

    show()
    ui.timer(2, show)


def _cards(conn: LocalConnection, form: Form) -> None:
    """Which graphics card it runs on: those llama.cpp's Vulkan build finds (asked once, in the background; again
    with "Look again")."""
    found: dict[str, list[Card] | str] = {}

    @ui.refreshable
    def section() -> None:
        cards = found.get('cards')
        if cards is None:
            if 'problem' in found:
                ui.label(str(found['problem'])).classes('text-sm text-negative').mark('local-cards-problem')
            else:
                with ui.row().classes('items-center gap-2'):
                    ui.spinner(size='sm')
                    ui.label('Looking for graphics cards…').classes('text-sm muted')
                return
        elif not cards:
            ui.label(f'llama.cpp finds no graphics card it can use. {found.get("why", "")} Until then, choose the '
                     'processor.').classes('text-sm text-negative break-words').mark('local-no-card')
        else:
            assert isinstance(cards, list)
            chosen = pick_card(cards, conn.card, conn.card_name)
            options = {c.id: c.label for c in cards}
            if chosen is None:
                options[''] = f'{conn.card_name or conn.card} (not found)'

            def choose(card_id: str) -> None:
                card = next((c for c in cards if c.id == card_id), None)
                if card is not None:
                    conn.card, conn.card_name = card.id, card.name

            form.choice('Graphics card', options, lambda: chosen.id if chosen else '', choose,
                        hint='Its memory holds as much of the model as fits; the rest runs on the processor') \
                .mark('local-card')
            if chosen is None:
                ui.label('This graphics card isn\'t found: choose one of those there are.') \
                    .classes('text-sm text-negative').mark('local-card-gone')
        with ui.row().classes('items-center gap-2'):
            ui.button('Look again', icon='refresh', on_click=lambda: look(again=True)) \
                .props('flat dense no-caps').mark('local-cards-again')
            if cards:
                ui.label('If its answers come out garbled, choose the processor: some graphics chips built into '
                         'processors have had bugs.').classes('text-sm muted')

    async def look(again: bool = False) -> None:
        found.clear()
        section.refresh()
        try:
            found['cards'] = await RUNTIME.find_cards(again=again)
            if not found['cards']:
                found['why'] = await asyncio.to_thread(why_no_card)
        except DownloadError as e:
            found['problem'] = str(e)
        section.refresh()

    if (known := RUNTIME.cards.get(build_key('vulkan'))) is not None:
        found['cards'] = known
        if not known:
            found['why'] = why_no_card()
    with ui.column().classes('w-full gap-1 mt-2').mark('local-cards'):
        section()
    if known is None:
        ui.timer(0, look, once=True)


def _download_progress(state: Download, refresh: Callable[[], None]) -> None:
    bar = ui.linear_progress(value=0, show_value=False).props('rounded size=8px').mark('local-progress')
    with ui.row().classes('w-full items-center justify-between no-wrap'):
        text = ui.label('Downloading…').classes('text-sm muted')
        ui.button('Stop', icon='close', on_click=lambda: RUNTIME.stop_download(state.model)) \
            .props('flat dense no-caps').mark('local-stop')

    def update() -> None:
        if RUNTIME.downloads.get(state.model.key) is not state:  # done (or stopped): show what's next
            timer.cancel()
            refresh()
            return
        if state.total:
            bar.value = state.done / state.total
            program = 'llama.cpp for graphics cards' if state.runs_on == 'vulkan' else 'llama.cpp'
            what = f'{program}, the program that runs it' if state.step == 'llama.cpp' else state.step
            text.text = f'Downloading {what}… {state.done / 1e6:,.0f} / {state.total / 1e6:,.0f} MB'

    timer = ui.timer(0.3, update)


# -- shared parts -----------------------------------------------------------------

def model_panel(conn: OpenAIStyleConnection, form: Form, extra: Callable[[], None] | None = None,
                on_model: Callable[[ModelInfo | None], None] | None = None,
                models: list[ModelInfo] | None = None) -> None:
    """The model, its context size, then `extra` (OpenRouter's reasoning effort). `on_model`: told when the
    model changes, with its list entry when picked from the list (None: typed). `models`: the model list, if the
    editor loads it too (loaded once, for both)."""
    with panel('Model'):
        model_input = form.text(conn, 'model', 'Model id', hint='Type it, or pick one from the list')
        with model_input.add_slot('append'):
            ui.button(icon='list', on_click=lambda: browse()) \
                .props('flat round dense aria-label="Browse models"').tooltip('Browse models').mark('browse-models')
        context = form.number(conn, 'context_window', 'Context size (tokens)', integer=True, min=1, step=1024,
                              placeholder='Unknown',
                              hint='Filled in when you pick a model from the list. Long chats are trimmed to '
                                   'fit: lower it to spend less on them')
        if extra:
            extra()
        if on_model is not None:
            model_input.on_value_change(lambda: on_model(None))
        form.select(conn, 'system_in_chat', 'Instructions inside the chat', SYSTEM_IN_CHAT,
                    hint='Lore placed among the messages, and the final instructions. Choose "user" if the '
                         'model ignores them')
        form.select(conn, 'extend_method', 'Extending a reply', EXTEND_METHODS,
                    hint='How "Extend the last reply" asks the model to go on. Prefill is the most seamless, but not '
                         'every model or server allows it: llama.cpp and vLLM do, OpenAI\'s models and the latest '
                         'Claude ones don\'t. If extending fails, switch back.').mark('extend-method')

    models = models if models is not None else []

    with Dialog() as dialog, ui.card().classes('dialog-card'):
        ui.label('Choose a model').classes('panel-title')
        search = ui.input(placeholder='Search').props('clearable debounce=200 autofocus').classes('w-full')
        status = ui.label().classes('text-sm muted')
        results = ui.list().classes('w-full browse-list')
        with ui.row().classes('w-full justify-end'):
            ui.button('Cancel', on_click=dialog.close).props('flat')

    def show_results() -> None:
        query = (search.value or '').lower().strip()
        hits = [m for m in models if query in m.id.lower() or query in m.name.lower()]
        status.text = (f'{len(hits)} of {len(models)} models' if query else f'{len(models)} models') + \
            (', showing the first 100. Type to narrow down.' if len(hits) > 100 else '')
        results.clear()
        with results:
            for m in hits[:100]:
                with ui.item(on_click=lambda m=m: pick(m)).mark(f'model-{m.id}'):
                    with ui.item_section():
                        ui.item_label(m.name)
                        if m.name != m.id:
                            ui.item_label(m.id).props('caption').classes('break-all')
                    if m.context_length:
                        with ui.item_section().props('side'):
                            ui.label(f'{m.context_length // 1000}k').classes('text-sm muted')

    search.on_value_change(show_results)

    async def browse() -> None:
        dialog.open()
        if models:
            show_results()
            return
        status.text = 'Loading the model list…'
        results.clear()
        try:
            listed = await conn.list_models()
        except ModelError as err:
            status.text = f'Couldn\'t load the list. {err}'
            return
        if not models:  # (the editor may have loaded it meanwhile)
            models.extend(listed)
        show_results()

    def pick(m: ModelInfo) -> None:
        if on_model is not None:
            on_model(m)  # (first: then the model's change saves it too)
        model_input.value = m.id
        if m.context_length:
            context.value = m.context_length
        dialog.close()


def generation_panel(conn: Connection, form: Form) -> None:
    p = conn.params
    with folding_panel('Generation defaults',
                       'Used unless a character or chat sets its own. Empty fields use the model\'s default.'):
        with ui.element('div').classes('field-grid'):
            form.number(p, 'max_tokens', 'Max reply length (tokens)', integer=True, min=1, step=50)
            form.number(p, 'temperature', 'Temperature', min=0, max=2, step=0.05,
                        hint='0 to 2. Higher gives more varied replies')
            form.number(p, 'min_p', 'Min P', min=0, max=1, step=0.01, hint='0 to 1')
            form.number(p, 'top_p', 'Top P', min=0, max=1, step=0.01, hint='Above 0, up to 1')
            form.number(p, 'top_k', 'Top K', integer=True, min=0, step=1)
            form.number(p, 'top_a', 'Top A', min=0, max=1, step=0.01, hint='0 to 1')
            form.number(p, 'repetition_penalty', 'Repetition penalty', min=0, max=2, step=0.01,
                        hint='Above 0, up to 2. 1 means off')
            form.number(p, 'frequency_penalty', 'Frequency penalty', min=-2, max=2, step=0.05, hint='-2 to 2')
            form.number(p, 'presence_penalty', 'Presence penalty', min=-2, max=2, step=0.05, hint='-2 to 2')
            form.number(p, 'seed', 'Seed', integer=True,
                        hint='Repeatable replies, where supported')
        form.chips(p, 'stop', 'Stop sequences',
                   hint='The reply stops at any of these. Press Enter after each')
