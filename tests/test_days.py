"""The day count (days.py): day lines in the AI's messages, the days of each message, the prompt's day instruction
and {{day}}, lore by "Day N", and the dividers in the chat."""
import pytest
from nicegui import ui
from nicegui.testing import user_simulation
from test_chat import mira, save_cast, send, seraphina, settled, the
from test_lore import book, run
from test_prompt_view import dialog

from rpapp.connections import Reply
from rpapp.conversations import Conversation, ConversationStore, ProfileRef
from rpapp.days import current_day, day_lines, days_of, dividers, split_at_days
from rpapp.lore import activate
from rpapp.presets import DAY_INSTRUCTION, new_preset, preset_store
from rpapp.prompts import build_prompt
from rpapp.settings import LoreSettings, Settings, SettingsStore
from rpapp.ui.app import build_root


@pytest.mark.parametrize('line, day', [
    ('Day 4 — Rooftop, Western Arcadia — Early Evening', 4),
    ('Day 4', 4), ('day 4', 4), ('DAY 4.', 4), ('Day 4:', 4), ('Day 4, evening', 4), ('Day 4 | Tavern', 4),
    ('Day 4 - dusk', 4), ('Day 4 – dusk', 4), ('Day 4 · dusk', 4),
    ('**Day 5**', 5), ('*Day 5*', 5), ('## Day 5', 5), ('> Day 5', 5), ('`Day 5`', 5), ('— Day 5 —', 5),
    ('[Day 6 | The market]', 6), ('(Day 6)', 6), ('- Day 6', 6), ('  Day 6  ', 6), ('Day 06', 6),
    ('[Day 7, 08:15 AM, March 3rd, 1890][Weather: light rain]', 7),  # (the default header's)
])
def test_day_lines(line, day):
    assert day_lines(line) == ((0, day),)


@pytest.mark.parametrize('line', [
    'Day 7 will be the full moon',  # words after the number: prose
    "Day 7's end", 'Today is Day 7', 'The day 7', 'Day seven', 'Day', 'Day 0', 'Day 123456', 'Day7', 'Midday 7',
])
def test_not_day_lines(line):
    assert day_lines(line) == ()


def test_where_in_the_text():
    text = '*She yawns.*\n\nDay 2 — Morning\n\nShe wakes.\r\nDay 3\r\nAgain.'
    assert day_lines(text) == ((14, 2), (43, 3))
    assert text[14:19] == 'Day 2' and text[43:48] == 'Day 3'


def chat_of(*messages: tuple[str, str]) -> Conversation:
    c = Conversation(title='t', character=ProfileRef(id='c', title='Seraphina'), persona=ProfileRef(id='p', title='Mira'))
    for role, text in messages:
        c.add(role, text)
    return c


def test_the_days_of_each_message():
    c = chat_of(
        ('assistant', 'The glade is quiet.'),                      # no day line: day 1
        ('user', 'Day 9\nI sleep until day 9.'),                    # yours: plain text
        ('assistant', 'Day 2 — Morning\n\nBirds.\n\nDay 4\n\nRain.'),  # starts on day 2, moves to 4 inside
        ('user', 'And then?'),                                     # on the day before it: 4
        ('assistant', 'Day 3\n\nNothing.'),                         # earlier: ignored
        ('assistant', 'Day 4\nSame day.\n\nDay 6 — Night'),          # the same day: nothing; then 6 inside
        ('assistant', 'Later.'),                                    # no day line: stays on 6
    )
    days = days_of(c.messages)
    assert [(d.start, d.end) for d in days] == [(1, 1), (1, 1), (2, 4), (4, 4), (4, 4), (4, 6), (6, 6)]
    assert days[2].inside == ((len('Day 2 — Morning\n\nBirds.\n\n'), 4),) and days[5].inside[0][1] == 6
    assert current_day(c.messages) == 6 and current_day([]) == 1


def test_dividers():
    c = chat_of(('assistant', 'Hello.'), ('user', 'Hi.'), ('assistant', 'Day 3 — Dawn\nUp.\n\nDay 5\nOn.'),
                ('user', 'Day 8'), ('assistant', 'Day 5 again.'))
    g, u1, a1, u2, a2 = (m.id for m in c.messages)
    shown = dividers(c.messages)
    assert shown[g] == (1, ())                   # above the first message: the day it starts on
    assert shown[u1] == (None, ())
    assert shown[a1] == (3, ((len('Day 3 — Dawn\nUp.\n\n'), 5),))  # a new day above it, and one inside
    assert shown[u2] == (None, ()) and shown[a2] == (None, ())  # (yours never; "Day 5 again." is prose)
    first = chat_of(('assistant', 'Day 2\nA first message on day 2.')).messages
    assert dividers(first) == {first[0].id: (2, ())}


def test_split_at_days():
    text = 'Up.\n\nDay 5\nOn.\n\nDay 6\nOff.'
    assert day_lines(text) == ((5, 5), (16, 6))
    assert split_at_days(text, ()) == [(None, text)]
    assert split_at_days(text, ((5, 5), (16, 6))) == [(None, 'Up.\n\n'), (5, 'Day 5\nOn.\n\n'), (6, 'Day 6\nOff.')]


def test_versions_and_edits_carry_their_days():
    c = chat_of(('assistant', 'Hello.'), ('user', 'Sleep?'), ('assistant', 'Day 2\nMorning.'))
    reply = c.messages[-1]
    c.add_version(reply.id, 'Still night.')
    assert current_day(c.messages) == 1
    c.choose_reply(0)
    assert current_day(c.messages) == 2
    c.edit(reply.id, 'Day 3 — Noon\nLate.')
    assert current_day(c.messages) == 3
    c.delete_from(reply.id)
    assert current_day(c.messages) == 1


# --- the prompt ---------------------------------------------------------------------------------

def prompt_of(c: Conversation, **kw):
    return build_prompt(c, character=seraphina(), persona=mira(), settings=Settings(), **kw)


def day_part(prompt):
    return [p for p in prompt.parts if p.source.startswith('Header')]


def test_the_day_instruction():
    c = chat_of(('assistant', 'Day 2\nMorning.'), ('user', 'Hi.'))
    [part] = day_part(prompt_of(c))  # (no prompt chosen: the default all the same)
    assert (part.kind, part.role, part.source) == ('final', 'system', 'Header')
    assert part.content == DAY_INSTRUCTION.replace('{{day}}', '2')
    assert part.content.startswith('HEADER\nMandatory: every in-character response opens with this exact header')
    assert '\n[Day 2, HH:MM AM/PM, Month Day(st/nd/rd/th), Year][Weather: <climate>]\n' in part.content

    preset = new_preset('Story')
    preset.final_instructions = 'One paragraph.'
    preset.day_instruction = '// mine\nToday: day {{day}}. Begin with "Day {{day}}".'
    prompt = prompt_of(c, preset=preset)
    assert [(p.source, p.content) for p in prompt.parts if p.kind == 'final'] == [
        ('Final instructions (Story)', 'One paragraph.'), ('Header (Story)', 'Today: day 2. Begin with "Day 2".')]
    preset.day_instruction = '/* none for now */'  # (nothing left of it: the default)
    assert day_part(prompt_of(c, preset=preset))[0].content == DAY_INSTRUCTION.replace('{{day}}', '2')

    # To continue the scene too; not to extend a reply, which goes on from its middle
    c.add('assistant', 'Day 3\nAnother.')
    assert '[Day 3, HH:MM' in day_part(prompt_of(c, continue_scene=True))[0].content
    assert day_part(prompt_of(c, extend='instruction')) == [] and day_part(prompt_of(c, extend='prefill')) == []


def test_the_day_macro():
    c = chat_of(('assistant', 'Day 4\nDusk.'), ('user', 'Hi.'))
    character = seraphina()
    character.scenario = 'The story is on day {{day}}.'
    preset = new_preset('Story')
    preset.instructions = 'Day {{DAY}} of the siege.'
    world = book(Siege=dict(key=['siege'], content='The walls fall on day {{day}}.'))
    c.add('assistant', 'The siege goes on.')
    prompt = build_prompt(c, character=character, persona=mira(), settings=Settings(), preset=preset, books=[world])
    sent = '\n'.join(p.content for p in prompt.parts)
    assert 'Day 4 of the siege.' in sent and 'The story is on day 4.' in sent and 'The walls fall on day 4.' in sent
    assert '{{' not in sent


def test_lore_by_the_day():
    world = book(Full=dict(key=['Day 5'], content='The moon is full.'),
                 Blind=dict(key=['Day 5'], content='Never scans the chat.', scanDepth=0))
    chat = [('Mira', 'Hello.')]

    def used(day):
        result = activate([world], chat=chat, settings=LoreSettings(), budget=10_000, char='S', user='M', day=day)
        return [(a.entry.title, a.reason) for a in result.used]

    assert used(5) == [('Full', 'keyword "Day 5" in the day count')]  # (the whole day long)
    assert used(4) == [] and used(None) == []
    assert run(world, 'It was day 5 then.')[0] == ['Full']  # (in the chat, as before)


async def test_the_prompt_view_without_a_prompt_chosen():
    prompt = prompt_of(chat_of(('user', 'Hi.')))  # (no prompt chosen: only the day count's instruction)
    async with user_simulation(dialog(prompt)) as user:
        await user.open('/')
        user.find(marker='show').click()
        await user.should_see('No prompt is chosen in Settings › Chat: no instructions were sent, but the '
                              'header\'s.')


# --- the chat ------------------------------------------------------------------------------------

def days_shown(user) -> list[tuple[str, bool]]:
    """The dividers, in page order: (their text, inside a message)."""
    shown = []
    for e in user.client.layout.descendants():
        if 'day-divider' in e._markers:
            [label] = [d for d in e.descendants() if isinstance(d, ui.label)]
            shown.append((label.text, 'inside' in e.classes))
    return shown


@pytest.fixture
async def chat_page(tmp_path, fake_model):
    character, persona = save_cast(tmp_path, '*{{char}} kneels beside {{user}}.*')
    conversations = ConversationStore(tmp_path)
    conversation = conversations.start(character, persona)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        yield user, conversations, conversation


async def test_dividers_in_the_chat(chat_page, fake_model):
    user, store, conversation = chat_page
    assert days_shown(user) == [('Day 1', False)]  # (above the first message)

    fake_model.replies = [Reply(text='Day 2 — The glade — Morning\n\n*Birds sing.*\n\nDay 3\n\n*Another dawn.*')]
    await send(user, 'Day 9\n\nI sleep.')  # (yours: plain text)
    assert days_shown(user) == [('Day 1', False), ('Day 2', False), ('Day 3', True)]
    assert fake_model.calls[-1][-1].content.endswith(DAY_INSTRUCTION.replace('{{day}}', '1'))  # (the day: 1 still)
    await user.should_see('Another dawn.')

    fake_model.replies = [Reply(text='Day 2\n\n*She waves.*')]  # (an earlier day: nothing)
    await send(user, 'Hi.')
    assert days_shown(user) == [('Day 1', False), ('Day 2', False), ('Day 3', True)]
    assert '[Day 3, HH:MM' in fake_model.calls[-1][-1].content

    # An edit moves the days, its own and those after it
    first_reply = store.load(conversation.id).messages[2]
    with user.scope(marker=f'message-{first_reply.id}'):
        user.find(marker='actions').click()
        user.find(marker='menu-edit').click()
    the(user, 'edit-input').set_value('Day 2 — The glade — Morning\n\n*Birds sing.*')
    user.find(marker='edit-save').click()
    await settled(user)
    assert days_shown(user) == [('Day 1', False), ('Day 2', False)]  # (the last reply's "Day 2": the same day)
    assert store.load(conversation.id).messages[2].content.endswith('*Birds sing.*')


async def test_another_version_has_its_own_days(chat_page, fake_model):
    user, _, _ = chat_page
    fake_model.replies = [Reply(text='Day 2\n\n*Morning.*'), Reply(text='*Still night.*')]
    await send(user, 'Sleep?')
    assert days_shown(user) == [('Day 1', False), ('Day 2', False)]
    user.find(marker='reply-next').click()  # (another version)
    await settled(user)
    assert days_shown(user) == [('Day 1', False)]
    user.find(marker='reply-previous').click()
    assert days_shown(user) == [('Day 1', False), ('Day 2', False)]


async def test_the_prompts_page_has_it(tmp_path):
    settings = SettingsStore(tmp_path)
    async with user_simulation(build_root(tmp_path)) as user:  # (makes the starter prompt)
        store = preset_store(tmp_path)
        [preset] = store.list()
        await user.open(f'/prompts/{preset.id}')
        await user.should_see('Header')
        field = the(user, 'day-instruction')
        assert field.value == '' and field.props['placeholder'] == DAY_INSTRUCTION
        field.set_value('Day {{day}}: say so first.')
        assert store.load(preset.id).day_instruction == 'Day {{day}}: say so first.'
    assert settings.load().chat.preset.id == preset.id
