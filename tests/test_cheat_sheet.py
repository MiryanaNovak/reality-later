"""The cheat sheets (ui/cheat_sheet.py): above each field written for the AI, what you can write in it."""
from nicegui.testing import user_simulation

from rpapp.conditions import Facts, check, prepare
from rpapp.presets import new_preset, preset_store
from rpapp.ui.app import build_root
from rpapp.ui.cheat_sheet import COMPARE, CONDITIONS, EXAMPLES, SHEETS, not_filled

PROMPT_KEYS = ['instructions', 'final_instructions', 'day_instruction', 'status_instruction', 'memory_section',
               'extend_instruction', 'continue_instruction', 'prefill', 'module_instructions', 'module_final',
               'module_memory']
SETTINGS_KEYS = ['memory_instructions', 'memory_prefill', 'summary_instructions', 'summary_prefill', 'format']


def placeholders(user) -> list[str]:
    """The placeholders the sheet shown lists, in order."""
    grid = user.find(marker='cheat-sheet-placeholders').elements.pop()
    return [label.text for label in grid.default_slot.children[::2]]  # (each, then what it becomes)


def one(user, marker: str):
    found = user.find(marker=marker).elements
    assert len(found) == 1, (marker, found)
    return found.pop()


def test_each_sheet_lists_each_placeholder_once():
    for key, sheet in SHEETS.items():
        own = [macro for macro, _ in sheet.own]
        assert len(own) == len(set(own)), key
    assert not_filled(['{{day}}']) == '{{day}} isn\'t filled in here: it\'s sent as written.'
    assert not_filled(['{{day}}', '{{format}}']) == ('{{day}} and {{format}} aren\'t filled in here: they\'re sent '
                                                     'as written.')


def test_its_examples_are_conditions_the_app_takes():
    check(CONDITIONS)
    assert prepare(CONDITIONS, Facts('z-ai/glm-5.4', connection_kind='openrouter')) == 'For GLM only.\n'
    assert prepare(CONDITIONS, Facts('moonshotai/kimi-k2', connection_kind='openrouter')) == \
        'For Kimi and DeepSeek, when they don\'t think.\n'
    for _, code in EXAMPLES:
        check(code)
    for _, _, example in COMPARE:  # (each line: a condition, or an @if line)
        for line in example.split('\n'):
            check(f'{line if line.startswith("@if") else "@if " + line}\nx\n@endif')
    assert prepare(EXAMPLES[-1][1], Facts('z-ai/glm-5.4', reasoning=True, connection_kind='openrouter')) == '...\n'


async def test_every_field_has_its_cheat_sheet(tmp_path):
    assert set(PROMPT_KEYS) | set(SETTINGS_KEYS) == set(SHEETS)
    store = preset_store(tmp_path)
    preset = new_preset('Mine')
    preset.add_module()
    store.save(preset)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/prompts/{preset.id}')
        for key in PROMPT_KEYS:
            await user.should_see(marker=f'cheat-sheet-{key}')
        await user.should_not_see(marker='conditions-help-button')  # (the old help, at the top: in the sheets now)
        await user.should_not_see('Write {{char}} for the character\'s name')  # (nor the long text above the fields)
        await user.open('/settings')
        for key in SETTINGS_KEYS:
            await user.should_see(marker=f'cheat-sheet-{key}')
        await user.should_not_see(marker='conditions-help-button')


async def test_a_sheet_says_what_works_in_its_field(tmp_path):
    store = preset_store(tmp_path)
    preset = new_preset('Mine')
    preset.add_module()
    store.save(preset)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/prompts/{preset.id}')
        await user.should_see(marker='cheat-sheet-status_instruction')
        await user.should_not_see(marker='cheat-sheet')  # (the panel: made the first time it's needed)

        user.find(marker='cheat-sheet-status_instruction').click()
        await user.should_see(marker='cheat-sheet-title')
        panel = one(user, 'cheat-sheet')
        assert panel.value is True
        assert one(user, 'cheat-sheet-title').text == 'Status line'
        shown = placeholders(user)
        assert shown[0] == '{{status}}'  # (its own first)
        assert {'{{char}}', '{{user}}', '{{sub}}', '{{poss_p}}', '{{day}}', '{{format}}'} <= set(shown)
        await user.should_not_see(marker='cheat-sheet-not-here')  # (everything is filled in here)
        await user.should_see('Here, conditions are about the chat\'s connection: the one the reply is sent with.')

        user.find(marker='cheat-sheet-memory_section').click()  # (the same panel, the other field's)
        await user.should_see(marker='cheat-sheet-placeholders')
        assert one(user, 'cheat-sheet') is panel and one(user, 'cheat-sheet-title').text == 'Memory'
        assert placeholders(user)[:5] == ['{{state}}', '{{met}}', '{{plotlines}}', '{{people}}', '{{events}}']

        user.find(marker='cheat-sheet-day_instruction').click()
        await user.should_see(marker='cheat-sheet-placeholders')
        shown = placeholders(user)
        assert shown[0] == '{{day}}' and shown.count('{{day}}') == 1

        user.find(marker='cheat-sheet-module_memory').click()  # (sent with the memory's: its connection's)
        await user.should_see(marker='cheat-sheet-placeholders')
        assert '{{format}}' not in placeholders(user) and '{{day}}' in placeholders(user)
        assert one(user, 'cheat-sheet-not-here').text == '{{format}} isn\'t filled in here: it\'s sent as written.'
        assert 'the memory connection (Settings › Memory)' in one(user, 'cheat-sheet-whose').text

        user.find(marker='cheat-sheet-close').click()
        assert panel.value is False

        user.find(marker='cheat-sheet-prefill').click()
        assert panel.value is True
        user.navigate.to('/settings')  # (another page: it closes)
        await user.should_see(marker='cheat-sheet-summary_instructions')
        assert panel.value is False
        user.find(marker='cheat-sheet-summary_instructions').click()
        await user.should_see(marker='cheat-sheet-placeholders')
        assert one(user, 'cheat-sheet') is panel and panel.value is True
        assert one(user, 'cheat-sheet-not-here').text == ('{{day}} and {{format}} aren\'t filled in here: they\'re '
                                                         'sent as written.')
        await user.should_see('Summaries and reformatting turn thinking off where they can')

        user.find(marker='cheat-sheet-format').click()  # (its own placeholders aren't the question)
        await user.should_see(marker='cheat-sheet-placeholders')
        assert one(user, 'cheat-sheet-title').text == 'Message format'
        await user.should_not_see(marker='cheat-sheet-not-here')
