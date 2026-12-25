"""What the memory keeps about you (fields.py): the character's own fields, their starting values, numbers' limits and
the status line; in the card, the prompt, the memory and its page, and the character's editor."""
import asyncio
import json

from nicegui import ui
from nicegui.testing import user_simulation
from test_memory import make_chat, memory_settled, send, the

from rpapp.cards import card_data, read_card
from rpapp.characters import Character, CharacterStore, new_character
from rpapp.connections import OpenRouterConnection, Reply
from rpapp.fields import (
    DEFAULT_FIELDS,
    MAX_FIELDS,
    STATUS_INSTRUCTION,
    StateField,
    fields_of,
    from_card,
    last_status,
    starts,
    status_instruction,
    status_line,
    to_card,
)
from rpapp.memory import Memory, MemoryState, changes_from, memory_instructions, schema
from rpapp.settings import Settings
from rpapp.ui.app import build_root


def hp(**more) -> StateField:
    return StateField(name='HP', type='number', instruction='{{user}}\'s hit points', start=20, minimum=0,
                      maximum=20, status=True, **more)


GOLD = StateField(name='Gold', type='number', start='5 coins', status=True)
CURSED = StateField(name='Cursed', type='yes/no', start='no', status=True)
FORM = StateField(name='Form', type='choice', choices=['human', 'wolf'], start='Wolf')
SPELLS = StateField(name='Spells', instruction='the spells {{user}} knows')
FIELDS = [hp(), GOLD, CURSED, FORM, SPELLS]


async def until(condition, timeout: float = 3.0) -> None:
    for _ in range(int(timeout / 0.03)):
        if condition():
            return
        await asyncio.sleep(0.03)
    raise AssertionError('timed out')


# --- the fields ---------------------------------------------------------------------------------

def test_values_of_their_type():
    """A value as one of the field's: a number within its limits, yes or no, one of its choices; else not known."""
    field = hp()
    assert [field.typed(v) for v in (12, 25, -3, '14 HP', 'lots', None, True, 7.0)] == \
        [12, 20, 0, 14, None, None, None, 7]
    assert (field.limits(), StateField(name='x', minimum=1).limits(), StateField(name='x', maximum=3).limits(),
            StateField(name='x').limits()) == ('from 0 to 20', 'at least 1', 'at most 3', '')
    assert [CURSED.typed(v) for v in ('Yes', 'no', True, 'maybe')] == [True, False, True, None]
    assert [FORM.typed(v) for v in ('WOLF', 'human, for now', 'cat', '')] == ['wolf', 'human', None, None]
    assert SPELLS.typed('  Light ') == 'Light' and SPELLS.typed('') == ''  # (an empty text: none)
    # Their values when a chat starts: those known, as their type has them
    assert starts(FIELDS) == {'hp': 20, 'gold': 5, 'cursed': False, 'form': 'wolf'}


def test_a_characters_fields():
    """The card's (named, a name once), or the defaults."""
    character = new_character('Seraphina')
    assert fields_of(character) == fields_of(None) == DEFAULT_FIELDS
    character.tracked = [StateField(name=' '), hp(), StateField(name='hp', type='text'), GOLD]
    assert [f.name for f in fields_of(character)] == ['HP', 'Gold']
    # A character saved before (no fields): the defaults, nothing changed
    assert Character.model_validate({'id': 'old', 'title': 'Old'}).tracked == []


def test_the_status_line():
    """Replies end with the values of the fields in the status line; the memory takes them from the last one."""
    in_status = [f for f in FIELDS if f.status]
    assert status_line(in_status) == 'HP: … · Gold: … · Cursed: yes or no'
    assert status_instruction('', in_status) == STATUS_INSTRUCTION.replace('{{status}}', status_line(in_status))
    assert status_instruction('End with ({{ Status }}).', in_status) == f'End with ({status_line(in_status)}).'

    replies = ['*She smiles.*\n\n[HP: 14 · Gold: 3 · Cursed: yes]', '*She waves.*\n\n[HP: 12/20 · Gold: 3 coins]',
               'Day 3\n*Nothing here.*']
    assert last_status(replies, FIELDS) == {'hp': 12, 'gold': 3}  # (the last one with any, as their type has them)
    assert last_status(replies[:1], FIELDS) == {'hp': 14, 'gold': 3, 'cursed': True}
    assert last_status(['[HP 30 | Gold 7]'], FIELDS) == {'hp': 20, 'gold': 7}  # (bracketed: no colon needed; limits)
    assert last_status(['She has HP: 3 left.\nThen she leaves.'], FIELDS) == {}  # (only the last line)
    assert last_status(['HP: 4, Gold: 1'], FIELDS) == {'hp': 4, 'gold': 1}
    assert last_status(['[HP: 4]'], [SPELLS]) == {}  # (no field in the status line)


def test_in_the_card():
    """In the card exported (extensions.reality_later.tracked), and read back; a card from elsewhere, as it reads."""
    character = new_character('Seraphina')
    character.tracked = FIELDS
    card = card_data(character)
    saved = card['data']['extensions']['reality_later']['tracked']
    assert saved == to_card(FIELDS) and saved[0] == {
        'name': 'HP', 'type': 'number', 'instruction': '{{user}}\'s hit points', 'start': 20, 'minimum': 0,
        'maximum': 20, 'status': True}
    assert saved[3] == {'name': 'Form', 'type': 'choice', 'instruction': '', 'choices': ['human', 'wolf'],
                        'start': 'wolf'}
    back = read_card('x.json', json.dumps(card).encode()).character
    assert [f.model_dump() for f in back.tracked] == \
        [f.model_copy(update={'start': f.typed_start}).model_dump() for f in FIELDS]
    assert 'tracked' not in card_data(new_character('Plain'))['data']['extensions']['reality_later']

    odd = [{'name': 'Mana', 'type': 'number', 'minimum': 10, 'maximum': 0, 'start': 50, 'status': 'yes'},
           {'name': 'mana'}, 'nonsense', {'name': ''}, {'type': 'number'}, {'name': 'Mood', 'type': 'feeling'},
           {'name': 'Form', 'type': 'choice', 'choices': ['a', 'a', 3, ' b '], 'start': 'B'},
           {'name': 'N' * 100, 'instruction': 'x' * 1000, 'start': ['a list']},
           *({'name': f'Extra {i}'} for i in range(30))]
    found = from_card(odd)
    assert len(found) == MAX_FIELDS
    mana, mood, form, long = found[:4]
    assert (mana.minimum, mana.maximum, mana.start, mana.status) == (0, 10, 10, False)  # (limits swapped; clamped)
    assert mood.type == 'text' and (form.choices, form.start) == (['a', 'b'], 'b')
    assert (len(long.name), len(long.instruction), long.start) == (40, 600, None)
    assert from_card('nonsense') == from_card(None) == []


# --- in the memory -------------------------------------------------------------------------------

def test_in_the_memory_request():
    """Each field said for the AI (a number's limits too; those in the status line, where to take them from), in
    the schema as well, and the answer brought back within the limits."""
    text = memory_instructions(user='Mira', char='Seraphina', fields=FIELDS)
    assert '- hp (a whole number from 0 to 20): Mira\'s hit points. Its exact value is in the status line at the end ' \
           'of the narrator\'s replies: take it from the last one.' in text
    assert '- gold (a whole number): Its exact value is in the status line' in text
    assert '- form (one of "human", "wolf")\n\n- spells: the spells Mira knows' in text
    state = schema(MemoryState(), days=[1], fields=FIELDS)['properties']['state']['properties']
    assert state['hp'] == {'anyOf': [{'type': 'integer', 'minimum': 0, 'maximum': 20}, {'type': 'null'}]}
    assert state['gold'] == {'type': ['integer', 'null']}

    changes, notes = changes_from({'state': {'hp': 25, 'gold': 3.0, 'form': 'cat'}}, MemoryState(), days=[1],
                                  fields=FIELDS)
    assert changes.state == {'hp': 20, 'gold': 3}
    assert notes == ['state: HP can\'t be 25 (from 0 to 20): 20', 'state: Form can\'t be \'cat\': left as it was']


def test_starting_values():
    """The card's starting values; the chat's own win (Memory.start)."""
    memory = Memory(id='c', start={'gold': 9})
    assert memory.now(starts(FIELDS)).state == {'hp': 20, 'gold': 9, 'cursed': False, 'form': 'wolf'}
    assert memory.now().state == {'gold': 9}


def test_in_the_prompt():
    """The status line: right after the day count when the card has fields in it (not to extend a reply). The memory's
    section: the card's fields, from their starting values."""
    from test_prompts import cast, chat

    from rpapp.presets import new_preset
    from rpapp.prompts import build_prompt
    character, persona = cast()
    character.tracked = FIELDS
    conn = OpenRouterConnection(name='Big', model='m', context_window=20_000)
    c = chat('*She smiles.*', 'Hello.')

    def build(memory=None, **more):
        return build_prompt(c, character=character, persona=persona, settings=Settings(), connection=conn,
                            memorized=0 if memory else None, memory=memory, **more)

    prompt = build()
    final = [p for p in prompt.parts if p.kind == 'final']
    assert [p.source for p in final] == ['Day count', 'Status line']
    assert final[1].content == STATUS_INSTRUCTION.replace('{{status}}', 'HP: … · Gold: … · Cursed: yes or no')
    assert 'Status line' not in [p.source for p in build(extend='instruction').parts]
    preset = new_preset('Mine')
    preset.status_instruction = 'Close with [{{status}}] about {{user}}. // a note for me'
    [mine] = [p for p in build(preset=preset).parts if p.source == 'Status line (Mine)']
    assert mine.content == 'Close with [HP: … · Gold: … · Cursed: yes or no] about Mira.'
    character.tracked = [SPELLS]
    assert not [p for p in build().parts if 'Status' in p.source]

    character.tracked = FIELDS
    [section] = [p for p in build(Memory(id=c.id, start={'gold': 9})).parts if p.kind == 'memory']
    assert 'Mira:\n- HP: 20\n- Gold: 9\n- Cursed: no\n- Form: wolf\n- Spells: (not known yet)\n' in section.content


async def test_the_memory_takes_the_last_status_line(tmp_path, fake_model, memory_reads_everything):
    """End to end: the AI asked for the status line, the memory told of the fields, and the values of the last status
    line it reads kept, whatever its answer said (noted)."""
    conversations, conversation = make_chat(tmp_path, context=50_000)
    characters = CharacterStore(tmp_path)
    character = characters.get(conversation.character.id)
    character.tracked = [hp(), GOLD, SPELLS]
    characters.save(character)
    fake_model.replies = [Reply(text='*The river bites.*\n\n[HP: 14 · Gold: 5]'),
                          Reply(text='*She bandages the cut.*\n\n[HP: 16 · Gold: 2]')]
    fake_model.memory_answers = [
        json.dumps({'state': {'hp': None, 'gold': None, 'spells': 'Light'}}),
        json.dumps({'state': {'hp': 18, 'gold': None, 'spells': None}}),
    ]
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        await send(user, 'I cross the river.')
        sent = fake_model.calls[-1]
        day, status = sent[-1].content.split('\n\n')  # (the final parts: one message)
        assert day.startswith('It is day 1') and status.startswith('End your reply with a status line, alone on its '
                                                                   'last line: [HP: … · Gold: …]')
        memory = next(m.content for m in sent if m.content.startswith('Where things stood'))
        assert 'Mira:\n- HP: 20\n- Gold: 5\n- Spells: (not known yet)' in memory
        await memory_settled(conversations, conversation.id, 1)
        request = fake_model.memory_calls[0][0].content
        assert '- hp (a whole number from 0 to 20): Mira\'s hit points. Its exact value is in the status line' in request
        assert conversations.memories.get(conversation.id).now(starts(character.tracked)).state == \
            {'hp': 20, 'gold': 5, 'spells': 'Light'}

        await send(user, 'Ouch.')
        await memory_settled(conversations, conversation.id, 2)
        step = conversations.memories.get(conversation.id).steps[1]
        assert step.changes.state == {'hp': 14}  # (the status line's, not the answer's; Gold unchanged)
        assert step.notes == ['state: HP is 14 in the last status line (the answer said 18)']

        await user.open(f'/conversations/{conversation.id}/memories')
        assert the(user, 'memory-field-hp').text == '14' and the(user, 'memory-field-gold').text == '5'
        assert the(user, 'memory-start-hp').props['placeholder'] == 'As the card says: 20'
        the(user, 'memory-start-hp').set_value(25)  # (the chat's own: within the limits)
        await until(lambda: conversations.memories.get(conversation.id).start == {'hp': 20})
        the(user, 'memory-start-hp').set_value(None)
        await until(lambda: conversations.memories.get(conversation.id).start == {})


# --- the character's editor -----------------------------------------------------------------------

async def test_the_editor(tmp_path):
    store = CharacterStore(tmp_path)
    character = new_character('Seraphina')
    store.save(character)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/characters/{character.id}/edit')
        await user.should_see('Tracked about {{user}}')
        await user.should_see(marker='tracked-none')

        user.find(marker='tracked-defaults').click()  # (the defaults, to change: {{user}} as you'd write it)
        await user.should_see(marker='tracked-2')
        saved = store.load(character.id).tracked
        assert [f.name for f in saved] == ['Clothing', 'Condition', 'Carrying']
        assert saved[0].instruction.startswith('the clothes {{user}} currently wears')

        with user.scope(marker='tracked-1'):
            user.find(marker='tracked-delete').click()
        await user.should_see(marker='confirm-dialog')
        with user.scope(marker='confirm-dialog'):
            user.find(kind=ui.button, content='Delete').click()
        await until(lambda: [f.name for f in store.load(character.id).tracked] == ['Clothing', 'Carrying'])

        user.find(marker='tracked-add').click()
        await user.should_see(marker='tracked-2')
        with user.scope(marker='tracked-2'):
            user.find(marker='tracked-name').elements.pop().set_value('HP')
            user.find(marker='tracked-type').elements.pop().set_value('number')
        await user.should_see(marker='tracked-maximum')
        with user.scope(marker='tracked-2'):
            user.find(marker='tracked-minimum').elements.pop().set_value(0)
            user.find(marker='tracked-maximum').elements.pop().set_value(20)
            user.find(marker='tracked-start').elements.pop().set_value(30)
            user.find(marker='tracked-instruction').elements.pop().set_value('{{user}}\'s hit points')
            user.find(marker='tracked-status').elements.pop().set_value(True)
        await until(lambda: store.load(character.id).tracked[2] == StateField(
            name='HP', type='number', instruction='{{user}}\'s hit points', start=20, minimum=0, maximum=20,
            status=True))
        await user.should_see('Replies end with: [HP: …]')

        with user.scope(marker='tracked-1'):  # (a name given twice: said)
            user.find(marker='tracked-name').elements.pop().set_value('clothing')
        await user.should_see(marker='tracked-twice')

        with user.scope(marker='tracked-0'):  # (a choice: its choices, and its start among them)
            user.find(marker='tracked-type').elements.pop().set_value('choice')
        await user.should_see(marker='tracked-choices')
        with user.scope(marker='tracked-0'):
            user.find(marker='tracked-choices').elements.pop().set_value(['Robe', 'Armor'])
            user.find(marker='tracked-start').elements.pop().set_value('Armor')
        await until(lambda: (store.load(character.id).tracked[0].choices, store.load(character.id).tracked[0].start)
                    == (['Robe', 'Armor'], 'Armor'))
