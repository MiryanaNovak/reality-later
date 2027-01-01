"""Settings: the file, and the Settings page's Chat, Lorebooks and Memory sections."""
import json

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from rpapp.connections import OpenAICompatibleConnection, OpenRouterConnection, connection_store
from rpapp.memory import DEFAULT_INSTRUCTIONS as MEMORY_INSTRUCTIONS
from rpapp.presets import preset_store
from rpapp.settings import ConnectionRef, MemorySettings, PresetRef, SettingsStore, chat_connection
from rpapp.ui.app import build_root


def test_defaults_file_and_lookup(tmp_path):
    store = SettingsStore(tmp_path)
    settings = store.load()
    assert settings.chat.connection is None and settings.chat.instructions == ''
    assert settings.lore.scan_depth == 2 and settings.lore.budget_percent == 25 and settings.lore.recursive
    assert not store.path.exists()  # nothing written until something changes

    connections = connection_store(tmp_path)
    conn = OpenRouterConnection(name='DeepSeek')
    connections.save(conn)
    settings.chat.connection = ConnectionRef(id=conn.id, name=conn.name)
    settings.chat.instructions = 'You are {{char}}.'
    store.save(settings)

    assert store.path == tmp_path / 'settings.json'
    assert json.loads(store.path.read_text(encoding='utf-8')) == {
        'id': 'settings', 'format_version': 1,
        'chat': {'connection': {'id': conn.id, 'name': 'DeepSeek'}, 'preset': None,
                 'example_dialogues': 'make_room', 'return_key_desktop': 'send',
                 'return_key_mobile': 'new_line'},  # (the instructions now live in prompts: presets.py)
        'lore': {'scan_depth': 2, 'case_sensitive': False, 'whole_words': True, 'recursive': True,
                 'recursion_levels': 1, 'chained_close': True, 'priority': 'relevance', 'placement': 'background',
                 'budget_percent': 25},
        'memory': {'enabled': True, 'connection': None, 'budget_percent': 15, 'temperature': None,
                   'max_tokens': None, 'update_instructions': '', 'prefill': '', 'enforce_shape': True},
        'compaction': {'enabled': False, 'connection': None, 'keep_full': 12, 'batch': 4, 'instructions': '',
                       'prefill': '', 'keep_prefill': False},
        'format': {'connection': None, 'rules': ''},
        'vectors': {'memories': False, 'lore': False, 'memory': True, 'model': 'all-minilm-l6-v2',
                    'source': 'huggingface',
                    'thresholds': {}, 'max_entries': 3},  # (vector search: off until it's turned on)
        'sharing': {'show_nsfw': False, 'languages': [], 'hidden_tags': [], 'hidden_words': [], 'publisher_name': '',
                    'share_downloads': True, 'port': None, 'port_mapping': True, 'publishing_accepted': 0,
                    'following_view': 'characters'},
        'appearance': {'accent': 'jade'},
        'updates': {'notify': True},  # (told when a newer version is out: updates.py)
        'privacy': {'blur_away': True},  # (pictures blurred away from home: privacy.py)
    }
    assert chat_connection(store.load(), connections.get).id == conn.id
    connections.delete(conn.id)
    assert chat_connection(store.load(), connections.get) is None


def test_first_version_file(tmp_path):
    store = SettingsStore(tmp_path)
    store.path.write_text('{"id": "settings", "chat": {"prompt": "You are {{char}}."}}', encoding='utf-8')
    assert store.load().chat.instructions == 'You are {{char}}.'  # "prompt" was its first name


@pytest.fixture
async def setup(tmp_path):
    connections = connection_store(tmp_path)
    async with user_simulation(build_root(tmp_path)) as user:
        yield user, SettingsStore(tmp_path), connections


def by_label(user, kind):
    return {e.props.get('label'): e for e in user.find(kind).elements}


async def test_choose_connection_and_write_prompt(setup):
    user, store, connections = setup
    deepseek = OpenRouterConnection(name='DeepSeek', model='deepseek/deepseek-chat')
    local = OpenAICompatibleConnection(name='LM Studio')
    connections.save(deepseek)
    connections.save(local)

    await user.open('/')
    user.find(marker='nav-settings').click()
    await user.should_see('Chat')
    select = by_label(user, ui.select)['Chat connection']
    assert select.value == ''  # none chosen yet
    select.set_value(deepseek.id)
    await user.should_see('OpenRouter, model deepseek/deepseek-chat.')
    await user.should_see('Context size unknown')
    prompts = by_label(user, ui.select)['Prompt']
    [starter] = preset_store(store.path.parent).list()  # made on the first start
    assert prompts.value == starter.id and starter.name == 'Default'
    prompts.set_value('')  # none: no instructions

    saved = store.load()  # reading writes the pending (delayed) save first
    assert saved.chat.connection == ConnectionRef(id=deepseek.id, name='DeepSeek')
    assert saved.chat.preset is None
    prompts.set_value(starter.id)
    await user.should_see('Edit this prompt')
    assert store.load().chat.preset == PresetRef(id=starter.id, name='Default')

    select.set_value('')
    assert store.load().chat.connection is None


async def test_missing_connection_and_rename(setup):
    user, store, connections = setup
    conn = OpenRouterConnection(name='Old name')
    connections.save(conn)
    settings = store.load()
    settings.chat.connection = ConnectionRef(id=conn.id, name=conn.name)
    store.save(settings)

    conn.name = 'New name'
    connections.save(conn)
    await user.open('/settings')
    await user.should_see('New name')
    assert store.load().chat.connection.name == 'New name'  # the remembered name follows renames

    connections.delete(conn.id)
    await user.open('/settings')
    await user.should_see('Connection "New name" is missing')
    assert by_label(user, ui.select)['Chat connection'].options[conn.id] == 'New name (missing)'


async def test_no_connections_yet(setup):
    user, *_ = setup
    await user.open('/settings')
    await user.should_see('You have no connections yet')
    assert 'Chat connection' not in by_label(user, ui.select)


async def test_broken_file_is_left_alone(setup, tmp_path):
    user, store, _ = setup
    store.path.write_text('{"chat": {"prompt": ["not", "text"]}}', encoding='utf-8')
    await user.open('/settings')
    await user.should_see("The settings file can't be read")
    await user.should_not_see(kind=ui.textarea)
    assert store.path.read_text(encoding='utf-8') == '{"chat": {"prompt": ["not", "text"]}}'


async def test_return_key_settings(setup):
    user, store, _ = setup
    await user.open('/settings')
    await user.should_see('The Return key, when you write a message')
    desktop, mobile = (user.find(marker=m).elements.pop() for m in ('return-key-desktop', 'return-key-mobile'))
    assert (desktop.value, mobile.value) == ('send', 'new_line')  # the defaults
    desktop.set_value('new_line')
    mobile.set_value('send')
    store.flush()
    chat = store.load().chat
    assert (chat.return_key_desktop, chat.return_key_mobile) == ('new_line', 'send')


def the_chaining(user):
    return next(e for e in user.client.layout.descendants() if 'chaining' in e.classes)


async def test_lore_settings(setup):
    user, store, _ = setup
    await user.open('/settings')
    await user.should_see('Lorebooks')
    numbers = by_label(user, ui.number)
    numbers['Messages to scan'].set_value(4)
    numbers['Lore budget (%)'].set_value(40)
    switches = {e.text: e for e in user.find(ui.switch).elements}
    numbers['Levels'].set_value(2)
    switches['Only if close in meaning to the chat'].set_value(False)
    by_label(user, ui.select)['When they don\'t all fit'].set_value('order')
    switches['Entries can trigger other entries'].set_value(False)
    switches['Match whole words'].set_value(False)
    lore = store.load().lore
    assert (lore.scan_depth, lore.budget_percent, lore.recursive, lore.whole_words, lore.case_sensitive) == \
        (4, 40, False, False, False)
    assert (lore.recursion_levels, lore.chained_close, lore.priority) == (2, False, 'order')
    assert not the_chaining(user).visible  # (chaining off: its levels and closeness hidden)


async def test_context_size_shown(setup):
    user, store, connections = setup
    conn = OpenRouterConnection(name='DeepSeek', model='deepseek/deepseek-chat', context_window=64000)
    connections.save(conn)
    settings = store.load()
    settings.chat.connection = ConnectionRef(id=conn.id, name=conn.name)
    store.save(settings)
    await user.open('/settings')
    await user.should_see('Context size: 64,000 tokens. Longer chats are trimmed to fit.')


async def test_memory_settings(setup):
    user, store, connections = setup
    cheap = OpenRouterConnection(name='Cheap', model='some/small-model')
    connections.save(cheap)
    await user.open('/settings')
    await user.should_see('Memory')
    selects = by_label(user, ui.select)
    assert selects['Memory connection'].options[''] == 'Same as the chat\'s connection'
    selects['Memory connection'].set_value(cheap.id)
    numbers = by_label(user, ui.number)
    numbers['Temperature'].set_value(0.2)
    numbers['Max answer length (tokens)'].set_value(3000)
    numbers['Memory room (%)'].set_value(10)
    {e.text: e for e in user.find(ui.switch).elements}['Keep a memory of each chat'].set_value(False)
    memory = store.load().memory
    assert memory.connection == ConnectionRef(id=cheap.id, name='Cheap')
    assert (memory.enabled, memory.temperature, memory.max_tokens, memory.budget_percent) == (False, 0.2, 3000, 10)

    # Its instructions: the default ones until you change them (with the parts the app writes, as placeholders)
    instructions = user.find(marker='memory-instructions').elements.pop()
    assert instructions.value == MEMORY_INSTRUCTIONS and '{{shape}}' in instructions.value
    await user.should_see(marker='memory-default')
    await user.should_see(marker='memory-parts')
    await user.should_see('the lorebook entries the messages bring in')  # (what the AI is given with them)
    instructions.set_value('Keep what {{user}} will need. {{shape}}')
    await user.should_see(marker='memory-reset')
    prefill = user.find(marker='memory-prefill').elements.pop()
    assert prefill.value == '' and 'rp-comments' in prefill.classes  # (empty: none)
    prefill.set_value('<think>\nShort notes:')
    store.flush()
    memory = store.load().memory
    assert (memory.update_instructions, memory.prefill) == ('Keep what {{user}} will need. {{shape}}',
                                                            '<think>\nShort notes:')
    user.find(marker='memory-reset').click()
    store.flush()
    assert store.load().memory.update_instructions == ''
    shape = user.find(marker='memory-enforce-shape').elements.pop()
    assert shape.value is True  # (on unless you say otherwise)
    shape.set_value(False)
    store.flush()
    assert store.load().memory.enforce_shape is False
    # (the instructions of the memory before this one, if a file still has them, aren't these)
    assert MemorySettings.model_validate({'instructions': 'Old ones.'}).update_instructions == ''
    s = store.load()
    s.memory.max_tokens = None
    store.save(s)
    await user.open('/settings')
    assert by_label(user, ui.number)['Max answer length (tokens)'].props['placeholder'] == '32,000 (default)'


async def test_missing_memory_connection(setup):
    user, store, _ = setup
    settings = store.load()
    settings.memory.connection = ConnectionRef(id='gone-123456', name='Old cheap one')
    store.save(settings)
    await user.open('/settings')
    await user.should_see(marker='memory-connection-missing')
    assert by_label(user, ui.select)['Memory connection'].options['gone-123456'] == 'Old cheap one (missing)'


# --- Appearance -----------------------------------------------------------------------------------

async def test_appearance(tmp_path):
    from nicegui import ui
    from nicegui.testing import user_simulation

    from rpapp.ui.app import build_root
    from rpapp.ui.theme import ACCENTS, accent_css
    store = SettingsStore(tmp_path)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open('/settings')
        await user.should_see('Appearance')
        user.find(marker='accent-violet').click()
        await user.should_see(marker='accents')
        assert store.load().appearance.accent == 'violet'  # for every device
        assert accent_css('violet').startswith(f'body {{ --q-primary: {ACCENTS["violet"][1]} !important')
        assert accent_css('nonsense') == accent_css('jade')

        user.find(marker='look-mode').elements.pop().set_value('dark')  # for this device: a cookie
        user.find(marker='look-size').elements.pop().set_value('large')
        await user.should_see(marker='look-mode')
        dark = [e for e in user.client.layout.descendants() if isinstance(e, ui.dark_mode)]
        assert [d.value for d in dark] == [True]  # switched at once


def test_the_device_cookie(monkeypatch):
    from types import SimpleNamespace

    from rpapp.ui import appearance
    for value, expected in (('dark.large', ('dark', 'large')), ('', ('auto', 'normal')),
                            ('purple.huge', ('auto', 'normal')), ('light', ('light', 'normal'))):
        request = SimpleNamespace(cookies={appearance.COOKIE: value})
        monkeypatch.setattr(appearance.ui, 'context', SimpleNamespace(client=SimpleNamespace(request=request)))
        look = appearance.device_look()
        assert (look.mode, look.size) == expected
    assert appearance.Look('dark', 'larger').text_size == '1.25rem'
