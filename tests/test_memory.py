"""The memory (memory.py): what to read, the request and its schema, the answer checked and applied as steps, and
the memory written in the background, shown in the chat and on the Memory page."""
import asyncio
import json
from datetime import datetime, timezone

import pytest
from conftest import FakeConnection
from nicegui import ui
from nicegui.testing import user_simulation
from test_chat import choose

from rpapp import memory as memory_module
from rpapp.characters import CharacterStore, new_character
from rpapp.connections import Reply, Usage, connection_store
from rpapp.conversations import ChatMessage, ConversationStore
from rpapp.lorebooks import new_lore_book
from rpapp.memory import (
    DEFAULT_FIELDS,
    Acquaintance,
    Event,
    Memory,
    MemoryCallError,
    MemoryChanges,
    MemoryState,
    MemoryStep,
    MetChange,
    NewEvent,
    Person,
    Plotline,
    Recalled,
    StateField,
    changes_from,
    memory_request,
    prompt_section,
    read_answer,
    recall,
    replay,
    shown_value,
    to_read,
)
from rpapp.personas import PersonaStore, new_persona
from rpapp.settings import ConnectionRef, Settings, SettingsStore
from rpapp.ui.app import build_root

NOTHING = {'events': [], 'people': [], 'met': [], 'plotlines': {'open': [], 'update': [], 'close': []},
           'state': {'clothing': None, 'condition': None}}


def answer(**parts) -> dict:
    return {**json.loads(json.dumps(NOTHING)), **parts}


NOTHING_JSON = json.dumps(NOTHING)


# --- what to read ------------------------------------------------------------------------------

def messages(*sizes: int) -> list[ChatMessage]:
    return [ChatMessage(id=f'm{i}', role='user' if i % 2 else 'assistant', content='x' * size)
            for i, size in enumerate(sizes)]


def ids(batches) -> list[list[str]]:
    return [[m.id for m in batch] for batch in batches]


def test_what_to_read(monkeypatch):
    monkeypatch.setattr(memory_module, 'BATCH_MIN', 30)
    monkeypatch.setattr(memory_module, 'BATCH_MAX', 40)
    chat = messages(10, 10, 15, 20, 5, 10, 25)
    size = len  # (a message costs its length here)

    def read(memory=None, wanted=3, limit=6, until=7, ends=None):
        return ids(to_read(chat, memory or Memory(id='c'), wanted=wanted, limit=limit, until=until, ends=ends,
                           cost=lambda m: size(m.content)))

    # Nothing until the prompt is about to drop messages it hasn't read (those before `wanted`)
    assert read(wanted=0) == []
    # Those, and more after them, which leave early, up to a whole batch (BATCH_MIN)
    assert read(wanted=1) == [['m0', 'm1', 'm2']]                  # (10, then 35: a batch)
    assert read(wanted=4) == [['m0', 'm1'], ['m2', 'm3']]           # (55: two batches, about even, 40 at most)
    assert read(wanted=1, limit=2) == [['m0', 'm1']]               # (not past the limit: the newest half stays)
    assert read(wanted=1, until=1) == [['m0']]                     # (nor the AI's last reply, while it can change)
    assert read(wanted=1, ends={2, 4, 7}) == [['m0', 'm1'], ['m2', 'm3']]  # (to where an exchange ends: compaction)
    read_some = Memory(id='c', steps=[MemoryStep(first='m0', last='m2')])
    assert read(read_some, wanted=3) == [] and read(read_some, wanted=4) == [['m3', 'm4', 'm5']]
    assert ids(to_read(messages(100, 5), Memory(id='c'), wanted=2, limit=2, until=2,
                       cost=lambda m: size(m.content))) == [['m0'], ['m1']]  # (one too long: a batch of its own)


def test_the_starting_state_and_none():
    """Your persona's state when the chat starts (yours: the Memory page): the memory goes on from it. An empty value
    is none (a condition that has ended), not unknown."""
    assert [f.key for f in DEFAULT_FIELDS] == ['clothing', 'condition', 'carrying']
    memory = Memory(id='c', start={'clothing': 'A grey coat', 'carrying': 'A knife'})
    assert memory.now().state == {'clothing': 'A grey coat', 'carrying': 'A knife'}
    memory.steps = [MemoryStep(first='m0', last='m1', changes=MemoryChanges(state={'carrying': ''}))]
    assert memory.now().state == {'clothing': 'A grey coat', 'carrying': ''} and memory.after(0) == replay([],
                                                                                                         memory.start)
    assert (shown_value(''), shown_value(None), shown_value(True)) == ('none', '(not known yet)', 'yes')
    assert memory.until(['m0', 'm1'], new_id='f').start == memory.start  # (a fork's too)
    memory.forget({'m1'})
    assert memory.steps == [] and memory.start


def test_what_a_reply_recalls_and_how_it_is_put():
    from rpapp.lore import Closeness
    state = MemoryState(
        state={'clothing': 'A wet cloak', 'condition': ''},
        met=[Acquaintance(name='Brann', who='the ferryman'), Acquaintance(name='Oona')],
        plotlines=[Plotline(id=1, title='The debt', status='Mira owes Oona.', involves=['Mira', 'Oona'])],
        people=[Person(id=1, name='Brann', keys=['Brann', 'the ferryman'], text='A gruff ferryman.'),
                Person(id=2, name='Oona', keys=['Oona'], text='A herbalist.')],
        events=[Event(id=k, day=day, title=f'Event {k}', text=f'What happened ({k}).', when=when)
                for k, day, when in [(1, 0, 'Two weeks before Day 1'), (2, 1, ''), (3, 2, ''), (4, 2, ''),
                                     (5, 3, ''), (6, 1, '')]])

    # Without vector search: the people the last messages name, and the last events, by day
    recalled = recall(state, ['The ferryman waved.'])
    assert [p.name for p in recalled.people] == ['Brann'] and not recalled.by_meaning
    assert [e.id for e in recalled.events] == [6, 3, 4, 5]  # (the last 4: day 1, day 2, day 2, day 3)
    # With it: those close enough in meaning too (by day)
    near = Closeness({('event', 1): [0.1, 0.9], ('event', 4): [0.6, 0.3], ('event', 5): [0.2, 0.4],
                      ('person', 2): [0.8, 0.1]}, threshold=0.5, limit=6)
    recalled = recall(state, ['The ferryman waved.'], near, depth=2)
    assert [p.name for p in recalled.people] == ['Brann', 'Oona'] and recalled.by_meaning
    assert [e.id for e in recalled.events] == [1, 4]  # (before day 1 first)
    assert recall(state, [], near, depth=1).people == []  # (the last message only: Oona isn't close to it)

    section = prompt_section('', state, recalled, fields=DEFAULT_FIELDS, user='Mira', char='Seraphina')
    assert section.startswith('Where things stood before the messages below, as the story\'s memory keeps it.')
    assert 'Mira:\n- Clothing: A wet cloak\n- Condition: none\n- Carrying: (not known yet)' in section
    assert 'Characters Mira has met:\n- Brann: the ferryman\n- Oona\n' in section
    assert 'Open plotlines:\n- The debt: Mira owes Oona. (involves Mira, Oona)' in section
    assert '- Brann (also: the ferryman): A gruff ferryman.\n- Oona: A herbalist.' in section
    assert section.endswith('Past events that may matter now:\n- Two weeks before Day 1, Event 1: What happened '
                            '(1).\n- Day 2, Event 4: What happened (4).')
    # Every heading, even empty: an empty list says something too
    empty = prompt_section('', MemoryState(), Recalled(), fields=DEFAULT_FIELDS, user='Mira')
    assert 'Characters Mira has met:\nNo one yet.' in empty and 'Open plotlines:\nNone.' in empty
    assert 'What\'s known of people in the scene:\nNo one the memory knows of.' in empty
    assert empty.endswith('Past events that may matter now:\nNone.')
    # The prompt's own text: its placeholders filled, the app's parts in their place
    mine = prompt_section('{{user}} on day {{day}}, with {{char}}:\n{{ STATE }}\nMet: {{met}}', state, recalled,
                          fields=DEFAULT_FIELDS[:1], user='Mira', char='Seraphina', day=4)
    assert mine == 'Mira on day 4, with Seraphina:\n- Clothing: A wet cloak\nMet: - Brann: the ferryman\n- Oona'


def test_the_memory_in_the_prompt():
    """With the memory on, every prompt has its section, from the first reply: before the chat, as of where the chat
    starts in it (the updates whose messages have left), as much of what it brings back as its room holds."""
    from test_prompts import cast, chat

    from rpapp.connections import OpenRouterConnection
    from rpapp.presets import new_preset
    from rpapp.prompts import build_prompt
    character, persona = cast()
    conn = OpenRouterConnection(name='Tiny', model='m', context_window=4_000)
    conn.params.max_tokens = 200
    c = chat(*[f'Message {i}. ' + 'blah ' * 40 for i in range(40)], greeting=False)
    ids = [m.id for m in c.messages]
    memory = Memory(id=c.id, start={'clothing': 'A grey coat'})

    def build(memorized, settings=None, preset=None, memory=memory):
        return build_prompt(c, character=character, persona=persona, settings=settings or Settings(), connection=conn,
                            memorized=memorized, memory=memory, preset=preset)

    first = build(0)  # (nothing read yet: there all the same, with your state at the start)
    [part] = [p for p in first.parts if p.kind == 'memory']
    kinds = [p.kind for p in first.parts]
    assert kinds.index('scenario') < kinds.index('memory') < kinds.index('message')  # (just before the chat)
    assert '- Clothing: A grey coat' in part.content and 'No one yet.' in part.content
    assert (first.report.memory_sent, first.report.memory_steps, first.report.memory_tokens) == (True, 0, part.tokens)
    off = build(None, memory=None)  # (the memory off)
    assert 'memory' not in [p.kind for p in off.parts] and not off.report.memory_sent

    # As of where the chat starts: an update whose messages are still in the prompt isn't in it yet
    memory.steps = [
        MemoryStep(first=ids[0], last=ids[9], count=10, changes=MemoryChanges(met=[MetChange(name='Brann')])),
        MemoryStep(first=ids[30], last=ids[35], count=6, changes=MemoryChanges(met=[MetChange(name='Oona')]))]
    later = build(36)  # (the chat starts at the 20th: the newest half stays)
    [part] = [p for p in later.parts if p.kind == 'memory']
    assert '- Brann' in part.content and 'Oona' not in part.content
    assert (later.report.memory_steps, later.report.memory_updates) == (1, 2)

    # As many events as its room holds: the oldest leave first (by meaning: the farthest)
    memory.steps[0].changes.events = [NewEvent(day=1, title=f'Event {k}', text='Long. ' * 60) for k in range(4)]
    small = Settings()
    small.memory.budget_percent = 10  # (340 tokens)
    tight = build(36, settings=small)
    [part] = [p for p in tight.parts if p.kind == 'memory']
    assert tight.report.memory_dropped and tight.report.memory_events == 4 - tight.report.memory_dropped
    assert 'Event 3' in part.content and 'Event 0' not in part.content and part.tokens <= 340

    # The prompt's Memory text, as sent (its comments out)
    preset = new_preset('Mine')
    preset.memory_section = 'Before this chat, {{user}} had met: {{met}} // a note for me'
    [part] = [p for p in build(36, preset=preset).parts if p.kind == 'memory']
    assert part.content == 'Before this chat, Mira had met: - Brann'


def test_the_cut_with_the_memory():
    """With the memory on, a message is in the prompt or in the memory: those it hasn't read stay in while they fit,
    those it has leave (never from the newest half of the room); what it should read, a little ahead of the cut."""
    from test_prompts import cast, chat

    from rpapp.connections import OpenRouterConnection
    from rpapp.prompts import build_prompt
    character, persona = cast()
    conn = OpenRouterConnection(name='Tiny', model='m', context_window=4_000)
    conn.params.max_tokens = 200
    c = chat(*[f'Message {i}. ' + 'blah ' * 40 for i in range(40)], greeting=False)  # (about 64 tokens each)

    def report(memorized, context=4_000):
        conn.context_window = context
        return build_prompt(c, character=character, persona=persona, settings=Settings(), connection=conn,
                            memorized=memorized).report

    off = report(None)
    assert (off.messages_left_out, off.memory_on, off.memory_wanted) == (0, False, 0)  # (as before: it all fits)
    r = report(0)
    assert (r.messages_left_out, r.memory_wanted, r.memory_limit, r.memory_kept, r.memory_gap) == (0, 13, 19, 0, 0)
    assert r.memory_on  # (close to the cut: it should read the first 13; a batch may go up to the 19th)
    assert report(16).messages_left_out == 16  # (what it has read leaves, early)
    assert report(30).messages_left_out == report(40).messages_left_out == 19  # (not the newest half)

    # A smaller room: those it hasn't read kept in past the cut, as far as they fit (the room kept for the memory)
    behind = report(10, context=2_500)
    assert (behind.messages_left_out, behind.memory_kept, behind.memory_gap) == (11, 4, 1)  # (one doesn't fit)
    backlog = report(0, context=2_500)  # (a chat that had left messages out before)
    assert (backlog.messages_left_out, backlog.memory_gap, backlog.memory_wanted) == (11, 11, 23)
    assert report(23, context=2_500).messages_left_out == 23 and report(23, context=2_500).memory_gap == 0


def test_the_cut_with_the_memory_and_compaction():
    """With compaction, the summaries leave once the memory has read their exchanges (never a message sent in full);
    an exchange it has read part of stays."""
    from test_compaction import all_summarized, compaction, long_chat
    from test_prompts import cast

    from rpapp.connections import OpenRouterConnection
    from rpapp.prompts import build_prompt
    character, persona = cast()
    conn = OpenRouterConnection(name='Tiny', model='m', context_window=1_500)
    conn.params.max_tokens = 200
    c = long_chat(20, words=12)  # (the greeting and 20 exchanges)
    summaries = all_summarized(c, text='Summary {} ' + 'then ' * 10)

    def report(memorized):
        return build_prompt(c, character=character, persona=persona, settings=compaction(keep_full=4, batch=2),
                            connection=conn, memorized=memorized, summaries=summaries).report

    r = report(0)
    assert (r.messages_left_out, r.summaries_sent, r.memory_wanted, r.memory_limit) == (0, 18, 0, 35)
    assert (report(3).messages_left_out, report(3).summaries_sent) == (3, 16)  # (exchanges 2–3 and 4–5: out)
    assert report(6).messages_left_out == 5   # (it read part of the exchange of messages 6–7: in)
    assert (report(41).messages_left_out, report(41).summaries_sent) == (35, 0)  # (the last ones in full: in)


# --- the answer ---------------------------------------------------------------------------------

def known() -> MemoryState:
    return MemoryState(
        state={'clothing': 'A grey cloak', 'condition': 'A cut on the arm'},
        met=[Acquaintance(name='the hooded stranger', who='Follows Mira.')],
        plotlines=[Plotline(id=1, title='The moon curse', status='Mira seeks a cure.', involves=['Mira']),
                   Plotline(id=3, title='The debt', status='Mira owes Oona.')],
        people=[Person(id=2, name='Oona', keys=['Oona', 'the herbalist'], text='A herbalist.')],
        last_plotline_id=3, last_person_id=2)


def test_the_answer_checked_and_applied():
    before = known()
    changes, notes = changes_from(answer(
        events=[{'day': 2, 'title': 'Brann at the ford', 'text': 'Brann ferries Mira across.'},
                {'day': 9, 'title': 'Odd day', 'text': 'A day after these messages.'},
                {'day': 'two weeks before Day 1', 'title': 'The fire', 'text': 'Mira\'s village burns.'},
                {'day': 'Day 1', 'title': 'The oath', 'text': 'Mira swore on day 1, she says.'},
                {'day': 'on the third night', 'title': 'Unknown', 'text': 'When?'}],
        people=[{'id': None, 'name': 'Brann', 'text': 'A ferryman.', 'keys': ['the ferryman', 'Brann']},
                {'id': 2, 'name': 'Oona', 'text': 'A herbalist who owes Brann.', 'keys': []},
                {'id': 7, 'name': 'Ghost', 'text': '?', 'keys': []}],
        met=[{'name': 'Kael', 'was': 'the hooded stranger', 'who': 'A ranger who follows Mira.'},
             {'name': 'Brann', 'was': None, 'who': 'The ferryman.'}],
        plotlines={'open': [{'title': 'The road south', 'status': 'Mira heads south.', 'involves': ['Mira']}],
                   'update': [{'id': 1, 'status': 'Oona knows a cure.', 'involves': ['Mira', 'Oona']},
                              {'id': 5, 'status': '?', 'involves': []}],
                   'close': [{'id': 3, 'ending': 'Mira paid Oona back.'}]},
        state={'clothing': None, 'condition': '', 'mood': 'happy'}), before, days=[1, 2])
    assert notes == [
        'events: "Odd day" has no day up to these messages\' (9): day 2',
        'people: there is no entry 7 (Ghost): left out',
        'plotlines: there is no open plotline 5 to update',
        'state: there is no field "mood": left out',
    ]
    after = memory_module.apply_changes(before, changes)
    assert before == known()  # (as it was)
    assert [(p.id, p.name, p.keys, p.text) for p in after.people] == [
        (2, 'Oona', ['Oona'], 'A herbalist who owes Brann.'),            # updated whole (its name: a key)
        (3, 'Brann', ['Brann', 'the ferryman'], 'A ferryman.')]           # new: the next id never used
    assert [(m.name, m.who) for m in after.met] == [('Kael', 'A ranger who follows Mira.'), ('Brann', 'The ferryman.')]
    assert [(p.id, p.title, p.status, p.involves) for p in after.plotlines] == [
        (1, 'The moon curse', 'Oona knows a cure.', ['Mira', 'Oona']),     # (who's involved now: all of them)
        (4, 'The road south', 'Mira heads south.', ['Mira'])]             # (never 3 again)
    assert [(e.id, e.day, e.when, e.title) for e in after.events] == [
        (1, 2, '', 'Brann at the ford'), (2, 2, '', 'Odd day'),
        (3, 0, 'Two weeks before Day 1', 'The fire'),  # (before day 1: how long)
        (4, 1, '', 'The oath'),                        # (a day before these messages': theirs)
        (5, 0, 'On the third night', 'Unknown'),
        (6, 2, '', 'The debt: how it ended')]          # (a plotline that ends: an event)
    assert [e.said_when for e in after.events[1:4]] == ['Day 2', 'Two weeks before Day 1', 'Day 1']
    assert after.state == {'clothing': 'A grey cloak', 'condition': ''}  # ("": nothing anymore; null: unchanged)
    assert changes.summary(before) == ('5 events, 1 new person, 1 person updated, 1 character met, 1 plotline opened, '
                                       '1 plotline moved on, 1 plotline ended, Condition changed')
    assert MemoryChanges().summary(before) == ''
    # An update that names no one: who's involved stays as it was
    kept, _ = changes_from(answer(plotlines={'open': [], 'close': [],
                                             'update': [{'id': 1, 'status': 'Still cursed.', 'involves': []}]}),
                           before, days=[3])
    assert memory_module.apply_changes(before, kept).plotlines[0].involves == ['Mira']
    assert [memory_module.event_day(d) for d in [3, '12', 'by day 4', 0, True, 'three days after Day 1', '']] == [
        (3, ''), (12, ''), (4, ''), (None, ''), (None, ''), (None, ''), (None, '')]


def test_values_of_the_wrong_type():
    fields = [*DEFAULT_FIELDS, StateField(name='Gold', type='number'), StateField(name='Cursed', type='yes/no'),
              StateField(name='Mood', type='choice', choices=['calm', 'angry'])]
    changes, notes = changes_from(answer(state={'gold': '12', 'cursed': True, 'mood': 'sad', 'clothing': 4}),
                                  MemoryState(), days=[1], fields=fields)
    assert changes.state == {'cursed': True}
    assert notes == ['state: Gold can\'t be \'12\': left as it was', 'state: Mood can\'t be \'sad\': left as it was',
                     'state: Clothing can\'t be 4: left as it was']
    assert changes_from({'events': 'none', 'plotlines': [1]}, MemoryState(), days=[1]) == (MemoryChanges(), [])


def test_reading_the_answer():
    data = {'events': []}
    assert read_answer(json.dumps(data)) == data
    assert read_answer(f'Sure:\n```json\n{json.dumps(data)}\n```') == data
    assert read_answer(f'<think>{{"no": 1}} hmm</think>\nHere it is: {json.dumps(data)} Done.') == data
    with pytest.raises(MemoryCallError, match='valid JSON'):
        read_answer('{"events": [')
    with pytest.raises(MemoryCallError, match='no JSON object'):
        read_answer('[1, 2]')


def test_steps_replayed_forgotten_and_forked():
    def step(first, last, name):
        return MemoryStep(first=first, last=last, changes=MemoryChanges(
            people=[Person(id=len(name), name=name)], met=[{'name': name}]))
    memory = Memory(id='c', steps=[step('a', 'b', 'Al'), step('c', 'd', 'Bea'), step('e', 'f', 'Cyrus')])
    assert [p.name for p in memory.now().people] == ['Al', 'Bea', 'Cyrus'] and memory.read_until == 'f'
    assert memory.in_effect(list('abcdefg'), left_out=0) == 0
    assert memory.in_effect(list('abcdefg'), left_out=3) == 2  # (once its first message has left the prompt)
    fork = memory.until(list('abcde'), new_id='fork')
    assert (fork.id, [s.last for s in fork.steps]) == ('fork', ['b', 'd'])  # (only the steps it has all of)
    assert not memory.forget({'g'}) and len(memory.steps) == 3
    assert memory.forget({'d', 'e', 'f', 'g'}) and [s.last for s in memory.steps] == ['b']  # (and those after)
    assert [m.name for m in memory.now().met] == ['Al'] and replay(memory.steps) == memory.now()


# --- the request --------------------------------------------------------------------------------

def test_the_request():
    state = known()
    request, shape = memory_request(
        char='Seraphina', user='Mira', scenario='The guardian of {{user}}.', persona='A healer.', memory=state,
        lines=['Narrator (day 1): Oona waves.', 'Mira (day 2): Hello, herbalist.'], days=[1, 2],
        lore=[('The ford', 'South of the glade.')],
        modules=[('Combat', '// for me\nRecord every wound.'), ('Empty', '   ')])
    system, material = request[0].content, request[1].content
    assert system.startswith('You keep the memory of a long roleplay between Mira and Narrator.')
    assert '\n\n- clothing: the clothes Mira currently wears, as last established.' in system
    assert '\n\n- condition: Mira\'s current injuries' in system
    assert '\n\n- carrying: the items Mira currently has on them or carries' in system
    assert 'has nothing on them.\n\nRecord every wound.\n\nEXTRACTION PROCEDURE' in system and 'for me' not in system  # (a
    # module's: its comments out, after the fields)
    assert 'Maintain at most 8 open plotlines.' in system
    assert system.endswith('EXTRACTION PROCEDURE\n\nApply each category\'s rules independently.\nUse the stated '
                           'defaults for ambiguous cases.\nMinor omissions are preferable to speculation.\nKeep '
                           'reasoning brief and write the JSON only once.\n\n'
                           'Answer with JSON only, in this shape:\n\n'
                           '{"events": [{"day": 2, "text": "...", "title": "..."}],\n'
                           ' "people": [{"id": null, "name": "...", "text": "...", "keys": ["..."]}],\n'
                           ' "met": [{"name": "...", "was": null, "who": "..."}],\n'
                           ' "plotlines": {\n'
                           '     "open": [{"title": "...", "status": "...", "involves": ["..."]}],\n'
                           '     "update": [{"id": 1, "status": "...", "involves": ["..."]}],\n'
                           '     "close": [{"id": 1, "ending": "..."}]\n'
                           ' },\n'
                           ' "state": {"clothing": null, "condition": null, "carrying": null}}')
    assert material.startswith('# Seraphina and the story\nThe guardian of Mira.\n\n# Mira, played by the user\n'
                               'A healer.\n\n# Already in the lore books (the entries these messages bring in)\n'
                               'The ford\nSouth of the glade.\n')
    assert '## Mira\n- Clothing: A grey cloak\n- Condition: A cut on the arm' in material
    assert '- the hooded stranger: Follows Mira.' in material
    assert '[id 1] The moon curse: Mira seeks a cure. (involves Mira)\n[id 3] The debt: Mira owes Oona.' in material
    assert '[id 2] Oona (keys: Oona, the herbalist)\nA herbalist.' in material  # (named: by a key)
    assert material.endswith('# Messages to remember\nNarrator (day 1): Oona waves.\n\nMira (day 2): Hello, herbalist.')

    props = shape['properties']
    assert shape['required'] == ['events', 'people', 'met', 'plotlines', 'state']
    assert shape['additionalProperties'] is False
    assert props['events']['items']['properties']['day'] == {'anyOf': [
        {'type': 'integer', 'minimum': 1, 'maximum': 2},  # (up to the last day of these messages)
        {'type': 'string', 'description': 'Relative time before Day 1, e.g. two weeks before Day 1.'}]}
    assert props['plotlines']['properties']['open']['maxItems'] == 8
    assert props['plotlines']['properties']['update']['items']['required'] == ['id', 'status', 'involves']
    assert props['people']['items']['properties']['id'] == {'type': ['integer', 'null'], 'enum': [2, None]}
    assert props['met']['items']['properties']['was'] == {'type': ['string', 'null'],
                                                          'enum': ['the hooded stranger', None]}
    assert props['plotlines']['properties']['close']['items']['properties']['id'] == {'type': 'integer',
                                                                                      'enum': [1, 3]}
    assert props['state']['properties'] == {'clothing': {'type': ['string', 'null']},
                                            'condition': {'type': ['string', 'null']},
                                            'carrying': {'type': ['string', 'null']}}

    # Nothing yet: no ids to name
    request, shape = memory_request(char='S', user='M', scenario='', persona='', memory=MemoryState(),
                                    lines=['M (day 1): Hi.'], days=[1])
    props = shape['properties']
    assert props['people']['items']['properties']['id'] == {'type': 'null'}
    assert props['plotlines']['properties']['update']['maxItems'] == 0
    assert '# People\n(none yet)' in request[1].content and '(no scenario)' in request[1].content
    request, _ = memory_request(char='S', user='M', scenario='', persona='', memory=known(),
                                lines=['M (day 1): Hi.'], days=[1])
    assert '# People\n(none of those known so far is named in these messages)' in request[1].content
    assert len(request) == 2  # (no prefill)


def test_your_instructions_and_prefill():
    """Settings › Memory: your instructions, as sent (comments out, conditions taken, placeholders filled), with the
    parts the app writes in their places, or at the end; the prefill, the model's message, last."""
    from rpapp.conditions import ConditionError, Facts
    glm = Facts('z-ai/glm-5.3', reasoning=True, connection_kind='openrouter')

    def ask(instructions='', prefill='', modules=(), facts=glm):
        return memory_request(char='Seraphina', user='Mira', scenario='', persona='', memory=MemoryState(),
                              lines=['Mira (day 2): Hello.'], days=[1, 2], modules=modules, pronouns=None, facts=facts,
                              instructions=instructions, prefill=prefill)[0]

    mine = ('Remember {{user}}\'s story with {{char}}, up to day {{day}}. // a note for me\n'
            '@if model.family == "glm"\nKeep it short.\n@else\nTake your time.\n@endif\n'
            'Fields:\n{{fields}}\n{{ MODULES }}\nThe shape:\n{{shape}}\nThe end.')
    system = ask(mine, modules=[('Combat', 'Record every wound.')])[0].content
    assert system.startswith('Remember Mira\'s story with Seraphina, up to day 2.\nKeep it short.\nFields:\n'
                             '- clothing: the clothes Mira currently wears')
    assert 'a note for me' not in system and 'Take your time' not in system
    assert '\nRecord every wound.\n' in system
    system = ask(mine, modules=[('Combat', 'Until day {{day}}, record every wound {{char}} gets.')])[0].content
    assert '\nUntil day 2, record every wound Seraphina gets.\n' in system  # (a module's: filled in as yours)
    assert system.endswith('"state": {"clothing": null, "condition": null, "carrying": null}}\nThe end.')  # (there)
    assert 'Answer with JSON only' not in system

    # Without {{modules}} or {{shape}}: they go at the end. Without {{fields}}: no fields
    system = ask('Remember what matters.', modules=[('Combat', 'Record every wound.')])[0].content
    assert system.startswith('Remember what matters.\n\nRecord every wound.\n\nAnswer with JSON only, in this '
                             'shape:\n\n{"events": [{"day": 2,')
    assert '- clothing' not in system
    assert ask('// only a comment')[0].content == ask()[0].content  # (the default ones)
    assert ask()[0].content.startswith('You keep the memory of a long roleplay between Mira and Narrator.')

    # The prefill: the last message, the model's, as sent
    request = ask(prefill='<think>\n{{user}}, day {{day}}: // mine\n  ')
    assert request[-1].role == 'assistant' and request[-1].content == '<think>\nMira, day 2:'
    assert len(ask(prefill='  \n')) == len(ask(prefill='// only a note')) == 2  # (none)
    with pytest.raises(ConditionError, match='Memory prefill'):
        ask(prefill='@if model.family == "glm"\nNo end.')
    with pytest.raises(ConditionError, match='Memory instructions'):
        ask('@else\nNo start.')


# --- in the app --------------------------------------------------------------------------------

# A context with room for 3 messages, half the rest kept for the memory: 390 tokens, before the day count's
# instruction (days.py) took 79 of them; as much room left for the chat with it
TINY = 567


def make_chat(tmp_path, *, context=600, scenario=''):
    """Seraphina and Mira, the fake model as chat connection with a small context, and a started chat."""
    characters, personas, conversations = CharacterStore(tmp_path), PersonaStore(tmp_path), ConversationStore(tmp_path)
    (tmp_path / 'presets').mkdir()  # no prompt, not even the starter one: the context here is tiny
    character, persona = new_character('Seraphina'), new_persona('Mira')
    character.first_messages = ['*Seraphina kneels beside {{user}}.*']
    character.scenario = scenario
    character.summary = 'Just for the list.'  # only for the user: never sent, to the memory either
    character.description = 'Nor this.'
    characters.save(character)
    personas.save(persona)
    conn = FakeConnection(name='Fake', model='fake/model', context_window=context)
    conn.params.max_tokens = 100
    connection_store(tmp_path).save(conn)
    settings = SettingsStore(tmp_path)
    s = settings.load()
    s.chat.connection = ConnectionRef(id=conn.id, name='Fake')
    s.memory.budget_percent = 50
    settings.save(s)
    return conversations, conversations.start(character, persona)


ADD_BRANN = json.dumps(answer(
    events=[{'day': 1, 'title': 'Brann ferries Mira', 'text': 'Brann, a gruff ferryman, takes Mira across the river.'}],
    people=[{'id': None, 'name': 'Brann', 'text': 'A gruff ferryman who owes Mira a favour.', 'keys': ['the ferryman']}],
    met=[{'name': 'Brann', 'was': None, 'who': 'The ferryman who owes Mira a favour.'}],
    plotlines={'open': [{'title': 'Brann\'s favour', 'status': 'Brann owes Mira one.', 'involves': ['Brann']}],
               'update': [], 'close': []},
    state={'clothing': 'A wet travelling cloak', 'condition': None}))


def the(user, marker):
    return user.find(marker=marker).elements.pop()


async def send(user, text: str) -> None:
    user.find(marker='chat-input').type(text)
    user.find(marker='send').click()
    await settled(user)


async def settled(user) -> None:
    for _ in range(150):
        await asyncio.sleep(0.03)
        if the(user, 'chat-input').enabled:
            return
    raise AssertionError('still busy')


async def memory_settled(conversations, conversation_id, steps: int) -> None:
    for _ in range(150):
        await asyncio.sleep(0.03)
        if len(conversations.memories.get(conversation_id).steps) >= steps:
            await asyncio.sleep(0.05)
            return
    raise AssertionError(f'the memory has fewer than {steps} steps')


LONG = 'We talked for a long time about the river, the ferry and the old roads. ' * 4  # about 85 tokens


def marker_state(user) -> tuple[str, str, bool, bool]:
    """The dashed line: (id of the message just above it, its text, linked to the bubble, pulsing)."""
    marker = next(e for e in user.client.layout.descendants() if 'memory-marker' in e._markers)  # even hidden
    if not marker.visible:
        return '', '', False, False
    children = marker.parent_slot.children
    above = children[children.index(marker) - 1]
    message_id = next(m for m in above._markers if m.startswith('message-')).removeprefix('message-')
    label = next(e for e in marker.descendants() if isinstance(e, ui.label)).text
    column = marker.parent_slot.parent.parent_slot.parent  # the chat page's column
    return message_id, label, 'memory-threaded' in column.classes, 'memory-pulsing' in column.classes


@pytest.fixture
def small_batches(monkeypatch):
    monkeypatch.setattr(memory_module, 'BATCH_MIN', 100)
    monkeypatch.setattr(memory_module, 'BATCH_MAX', 200)


async def test_your_state_at_the_start_and_the_first_reply(tmp_path, fake_model):
    """The Memory page: your persona's state when the chat starts, yours to set; replies have it from the first one,
    with the rest of where things stood (every heading, even empty)."""
    conversations, conversation = make_chat(tmp_path, context=50_000)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}/memories')
        await user.should_see(marker='memory-empty')
        with user.scope(marker='memory-start'):
            await user.should_see('When the chat starts')
        the(user, 'memory-start-clothing').set_value('A grey travelling coat ')
        the(user, 'memory-start-carrying').set_value('A knife')
        the(user, 'memory-start-carrying').set_value('')  # (emptied: not known)
        assert conversations.memories.get(conversation.id).start == {'clothing': 'A grey travelling coat'}

        await user.open(f'/conversations/{conversation.id}')
        await send(user, 'Hello.')
        memory = next(m.content for m in fake_model.calls[-1] if m.content.startswith('Where things stood'))
        assert 'Mira:\n- Clothing: A grey travelling coat\n- Condition: (not known yet)' in memory
        assert 'Characters Mira has met:\nNo one yet.' in memory
        mine = conversations.load(conversation.id).messages[1]
        report = conversations.prompts.get(conversation.id, mine.id).report
        assert report.memory_sent and report.memory_steps == 0 and report.memory_tokens

        await user.open(f'/conversations/{conversation.id}/memories')  # (it stays)
        assert the(user, 'memory-start-clothing').value == 'A grey travelling coat'


async def test_the_memory_reads_as_messages_leave_the_prompt(tmp_path, fake_model, small_batches):
    """In the background, after a reply: the messages the prompt is about to drop, a batch at a time; they stay in
    the prompt until it has read them, then leave."""
    conversations, conversation = make_chat(tmp_path, context=TINY)  # (room for a few short messages)
    fake_model.memory_answers = [ADD_BRANN]
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        await send(user, 'Hello.')  # (all in the prompt, nowhere near full)
        assert fake_model.memory_calls == [] and marker_state(user) == ('', '', False, False)

        fake_model.memory_gate = asyncio.Event()
        fake_model.replies = [Reply(text='Day 2 — The ford\n\n*Brann poles the ferry across.*')]
        await send(user, LONG + 'Brann helped me cross.')  # (now the prompt has to drop the first ones)
        await user.should_see('Updating the memory from 4 messages')
        assert the(user, 'chat-input').enabled  # (the chat isn't held up)
        saved = conversations.load(conversation.id)
        mine = saved.messages[3]  # (the greeting, Hello, its reply and the long one: not the last reply)
        assert marker_state(user) == (mine.id, 'Reading up to here…', True, True)
        sent = conversations.prompts.get(conversation.id, mine.id).report  # (the reply's, before it had read them)
        assert (sent.messages_left_out, sent.memory_kept, sent.memory_gap) == (0, 3, 0)  # (kept in: no gap)
        fake_model.memory_gate.set()
        await user.should_see('Memory updated from 4 messages: 1 event, 1 new person, 1 character met, '
                              '1 plotline opened, Clothing changed.')
        assert marker_state(user) == (mine.id, 'Remembered up to here', True, False)

        [call] = fake_model.memory_calls
        lines = call[1].content.split('# Messages to remember\n')[1]
        assert lines.startswith('Narrator (day 1): *Seraphina kneels beside Mira.*\n\nMira (day 1): Hello.\n\n')
        assert lines.endswith(f'Mira (day 1): {LONG}Brann helped me cross.')
        [params] = fake_model.memory_params
        assert params.response_format['type'] == 'json_schema' and params.max_tokens == 32_000
        assert params.response_format['json_schema']['schema']['properties']['state']['required'] == \
            ['clothing', 'condition', 'carrying']
        memory = conversations.memories.get(conversation.id)
        [step] = memory.steps
        assert (step.first, step.last, step.count) == (saved.messages[0].id, mine.id, 4)
        assert [p.name for p in memory.now().people] == ['Brann']

        # Read: they leave the prompt
        await send(user, 'Where is Brann now?')
        saved = conversations.load(conversation.id)
        after = conversations.prompts.get(conversation.id, saved.messages[-2].id).report
        assert (after.messages_left_out, after.memory_kept, after.memory_gap) == (4, 0, 0)
        assert 'Hello.' not in [m.content for m in fake_model.calls[-1]]

        # Going on: the next batch sees the memory as this one left it (Brann: named, so shown)
        await send(user, LONG)
        await memory_settled(conversations, conversation.id, 2)
        second = fake_model.memory_calls[1][1].content
        assert '[id 1] Brann (keys: Brann, the ferryman)' in second and '- Brann: The ferryman' in second
        assert '- Clothing: A wet travelling cloak' in second
        assert 'Narrator (day 2): Day 2 — The ford' in second  # (the day each message starts on)
        await user.should_see('Memory checked from 4 messages: nothing new to keep.')

        user.find(marker='memory-review').click()  # See: the Memory page
        await user.should_see(marker='memory-intro')
        await user.should_see('A wet travelling cloak')
        await user.should_see('Brann\'s favour')
        await user.should_see('Also: the ferryman')
        await user.should_see('Brann ferries Mira')
        await user.should_see('Messages 1–4')
        await user.should_not_see(marker='memory-read-ahead')  # (all of them in effect: they've left)


async def test_a_reply_waits_for_the_memory_rather_than_lose_messages(tmp_path, fake_model, small_batches):
    """A reply whose prompt can't hold the messages the running update is reading waits for it, and says so."""
    conversations, conversation = make_chat(tmp_path, context=TINY)
    fake_model.memory_gate = asyncio.Event()  # (the update takes its time)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        await send(user, 'Hello.')
        await send(user, LONG + 'Brann helped me cross.')  # (the update starts: it reads the first 4)
        assert len(fake_model.memory_calls) == 1 and conversations.memories.get(conversation.id).steps == []
        for _ in range(6):  # (kept in while there's room; then the next reply waits)
            replies = len(fake_model.calls)
            user.find(marker='chat-input').type(LONG)
            user.find(marker='send').click()
            waiting = False
            for _ in range(60):
                await asyncio.sleep(0.03)
                if the(user, 'chat-input').enabled:
                    break
                label = next((e for e in the(user, 'replying').descendants() if isinstance(e, ui.html)), None)
                if label is not None and label.content.startswith('Finishing the memory'):
                    waiting = True
                    break
            if waiting:
                break
        else:
            raise AssertionError('no "Finishing the memory…"')
        await asyncio.sleep(0.2)
        assert len(fake_model.calls) == replies  # (not sent yet)
        fake_model.memory_gate.set()
        await settled(user)
        saved = conversations.load(conversation.id)
        sent = conversations.prompts.get(conversation.id, saved.messages[-2].id).report
        assert sent.messages_left_out >= 4 and sent.memory_gap == 0  # (read meanwhile: in the memory)
        assert conversations.memories.get(conversation.id).steps[0].count == 4


def test_with_compaction_it_reads_what_leaves_in_short(tmp_path, fake_model):
    """With compaction on, the memory reads the exchanges whose summaries the prompt will drop soon, to where an
    exchange ends."""
    from rpapp.characters import CharacterStore
    from rpapp.compaction import Summary, exchanges
    from rpapp.lorebooks import lore_book_store
    from rpapp.personas import PersonaStore
    from rpapp.replies import Replies
    from rpapp.settings import CompactionSettings
    conversations, conversation = make_chat(tmp_path, context=2_000)
    settings = SettingsStore(tmp_path)
    s = settings.load()
    s.compaction = CompactionSettings(enabled=True, keep_full=4, batch=2)
    settings.save(s)
    c = conversations.load(conversation.id)
    for i in range(1, 41):
        c.add('user' if i % 2 else 'assistant', f'{"Mira" if i % 2 else "Seraphina"} says {i}' + ' and so on' * 20)
    conversations.save(c)
    summaries = conversations.summaries.get(c.id)
    for k, e in enumerate(exchanges(c.messages)):  # (all written)
        summaries.items[e.fingerprint] = Summary(text=f'Summary {k}' + ' then' * 15,
                                                 messages=[m.id for m in c.messages[e.start:e.end]])
    conversations.summaries.save(summaries)
    replies = Replies(conversations, characters=CharacterStore(tmp_path), personas=PersonaStore(tmp_path),
                      lore_books=lore_book_store(tmp_path), settings=settings, connections=connection_store(tmp_path))
    report = replies._prompt(c, settings.load()).report
    assert report.memory_kept and not report.memory_gap  # (none read yet: kept in, in short, as far as they fit)
    batches = replies.to_remember(c)
    read = [m for batch in batches for m in batch]
    ends = {e.end for e in exchanges(c.messages)}
    assert read[0] == c.messages[0] and len(read) >= report.memory_wanted and len(read) in ends
    assert all(len(batch) <= 40 for batch in batches)


async def test_what_it_reads_and_undo_by_deleting(tmp_path, fake_model, memory_reads_everything):
    conversations, conversation = make_chat(tmp_path, context=50_000, scenario='The guardian of the glade.')
    fake_model.memory_answers = [ADD_BRANN]
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        await send(user, 'Brann helped me cross the river.')
        await user.should_see('Memory updated from 2 messages')
        # It read everything but the last reply, which can still change: the line is above that reply.
        [call] = fake_model.memory_calls
        assert call[1].content.endswith('Mira (day 1): Brann helped me cross the river.')
        assert '# Seraphina and the story\nThe guardian of the glade.' in call[1].content  # what the AI knows
        assert 'Just for the list' not in call[1].content and 'Nor this' not in call[1].content  # only for you
        mine = conversations.load(conversation.id).messages[1]
        assert marker_state(user)[:2] == (mine.id, 'Remembered up to here')

        # Deleting the messages it read undoes it.
        with user.scope(marker=f'message-{mine.id}'):
            choose(user, 'menu-delete')
        await user.should_see(marker='confirm-dialog')
        with user.scope(marker='confirm-dialog'):
            user.find(kind=ui.button, content='Delete').click()
        await user.should_not_see(marker=f'message-{mine.id}')
        assert conversations.memories.get(conversation.id).steps == []
        assert marker_state(user) == ('', '', False, False)  # the line went with them

        # Editing a message changes nothing.
        await send(user, 'Again.')
        await memory_settled(conversations, conversation.id, 1)
        before = conversations.memories.get(conversation.id).model_dump()
        c = conversations.load(conversation.id)
        c.edit(c.messages[0].id, 'Edited.')
        conversations.save(c)
        assert conversations.memories.get(conversation.id).model_dump() == before


async def test_when_it_fails(tmp_path, fake_model, memory_reads_everything):
    conversations, conversation = make_chat(tmp_path, context=50_000)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        fake_model.memory_answers = [Reply(text='{"events": [{"day": 1, "ti', finish_reason='length')]
        await send(user, 'Hello.')
        await user.should_see('The memory wasn\'t updated: The answer was cut off at the max length (32,000 tokens, '
                              'thinking included): raise it in Settings › Memory.')
        await user.should_see(marker='memory-retry')
        assert conversations.memories.get(conversation.id).steps == []

        fake_model.memory_answers = ['Not JSON at all.']
        user.find(marker='memory-retry').click()
        await user.should_see('The memory wasn\'t updated: The answer had no JSON object in it.')

        # A server that refuses the answer's shape is asked again without it
        fake_model.memory_error, fake_model.memory_error_status = 'response_format isn\'t supported', 400
        calls = len(fake_model.memory_calls)
        user.find(marker='memory-retry').click()
        await user.should_see('The memory wasn\'t updated: response_format isn\'t supported')  # (failed twice)
        assert len(fake_model.memory_calls) == calls + 2
        assert fake_model.memory_params[-2].response_format and fake_model.memory_params[-1].response_format is None
        refused = conversations.memory_requests_of(conversation.id)[0]
        assert refused.shape_refused == 'response_format isn\'t supported'  # (said in its details)
        user.find(marker='memory-details').click()
        with user.scope(marker='memory-request-dialog'):
            await user.should_see('The server wouldn\'t hold the answer to its shape')
            user.find(marker='memory-request-close').click()
        fake_model.memory_error, fake_model.memory_error_status = 'Rate limited.', 429
        calls = len(fake_model.memory_calls)
        user.find(marker='memory-retry').click()
        await user.should_see('The memory wasn\'t updated: Rate limited.')
        assert len(fake_model.memory_calls) == calls + 1  # (not asked again: the shape wasn't the problem)


async def test_stopping_it(tmp_path, fake_model, memory_reads_everything):
    conversations, conversation = make_chat(tmp_path, context=50_000)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        fake_model.memory_gate = asyncio.Event()
        await send(user, 'Hello.')
        await user.should_see(marker='memory-writing')
        for _ in range(100):  # (sent: waiting for the answer)
            if fake_model.memory_calls:
                break
            await asyncio.sleep(0.02)
        user.find(marker='memory-stop').click()
        await user.should_see('You stopped the memory.')
        await user.should_see(marker='memory-paused')  # (until you retry)
        assert conversations.memories.get(conversation.id).steps == []
        [request] = conversations.memory_requests_of(conversation.id)  # (kept: what was sent)
        assert request.problem == 'You stopped it before the answer came.' and not request.answered
        await user.should_see(marker='memory-details')
        assert conversations.memories.get(conversation.id).paused.stopped


async def test_its_notice_goes_as_the_chat_goes_on(tmp_path, fake_model, memory_reads_everything):
    """"Memory updated": read once the chat goes on, whichever way (a message sent, the scene continued, the last
    reply extended or written again), and it goes. A paused memory's stays (it waits for Retry)."""
    conversations, conversation = make_chat(tmp_path, context=50_000)

    async def noticed(steps: int) -> None:
        await memory_settled(conversations, conversation.id, steps)
        await user.should_see(marker='memory-status')

    async def going_on(click, *, gone: bool = True) -> None:
        click()  # (gone right away: before the reply, and the memory's next notice)
        if gone:
            await user.should_not_see(marker='memory-status', retries=1)
        await settled(user)

    def menu(choice: str):
        def click() -> None:
            user.find(marker='chat-input').type('')
            user.find(marker='send').click()
            user.find(marker=choice).click()
        return click

    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        await send(user, 'Hello.')
        await noticed(1)
        await going_on(menu('continue-scene'))  # (the scene continued)
        await noticed(2)  # (then, read: the reply before)
        await going_on(menu('extend-reply'))
        await send(user, 'And then?')
        await noticed(3)
        await going_on(lambda: user.find(marker='reply-next').click())  # (the last reply, written again)

        fake_model.memory_error = 'Down.'  # (paused: its notice stays)
        await send(user, 'Still there?')
        await user.should_see(marker='memory-paused')
        await going_on(menu('continue-scene'), gone=False)
        await user.should_see(marker='memory-paused')


async def test_a_failure_pauses_it_until_you_retry(tmp_path, fake_model, memory_reads_everything):
    """An update that fails pauses the memory: the chat keeps saying why (as it goes on, and when it's opened again),
    and no update starts by itself (opening the chat, after a reply) until you press Retry."""
    conversations, conversation = make_chat(tmp_path, context=50_000)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        fake_model.memory_error = 'It thought too long.'
        await send(user, 'Hello.')
        await user.should_see('The memory wasn\'t updated: It thought too long.')
        await user.should_see(marker='memory-paused')
        paused = conversations.memories.get(conversation.id).paused  # (in its file: it outlives the app)
        assert (paused.stopped, paused.error) == (False, 'It thought too long.')
        assert paused.request == conversations.memory_requests_of(conversation.id)[0].id
        calls = len(fake_model.memory_calls)

        fake_model.memory_error = ''  # (fixed elsewhere: Settings, say)
        await user.open('/settings')
        await user.open(f'/conversations/{conversation.id}')  # (opened again: not started)
        await user.should_see('The memory wasn\'t updated: It thought too long.')
        await user.should_see(marker='memory-details')
        await send(user, 'Still there?')  # (nor after a reply: said still)
        await asyncio.sleep(0.2)
        assert len(fake_model.memory_calls) == calls and conversations.memories.get(conversation.id).steps == []
        await user.should_see(marker='memory-paused')

        await user.open(f'/conversations/{conversation.id}/memories')
        with user.scope(marker='memory-paused'):
            await user.should_see('The memory is paused: its last update failed, and no update starts by itself until '
                                  'you press Retry, at the bottom of the chat.')
            await user.should_see('It thought too long.')

        await user.open(f'/conversations/{conversation.id}')
        user.find(marker='memory-retry').click()
        await user.should_see('Memory checked from 4 messages: nothing new to keep.')
        assert conversations.memories.get(conversation.id).paused is None
        await user.should_not_see(marker='memory-paused')


async def test_what_pauses_it(tmp_path, fake_model, memory_reads_everything, monkeypatch):
    """A failure, or you stopping it, pauses it; not the app stopping it as it shuts down, nor an update that failed
    because the chat or the memory changed meanwhile (it goes on after the next reply, as usual)."""
    from rpapp.connections import connection_store
    from rpapp.lorebooks import lore_book_store
    from rpapp.presets import preset_store
    from rpapp.replies import Replies
    conversations, conversation = make_chat(tmp_path, context=50_000)
    replies = Replies(conversations, characters=CharacterStore(tmp_path), personas=PersonaStore(tmp_path),
                      lore_books=lore_book_store(tmp_path), settings=SettingsStore(tmp_path),
                      connections=connection_store(tmp_path), presets=preset_store(tmp_path))
    cid = conversation.id

    def more() -> None:  # (an exchange: something new to read)
        c = conversations.load(cid)
        c.add('user', 'Hello.')
        c.add('assistant', 'Hi.')
        conversations.save(c)

    async def ended(job):
        for _ in range(200):
            if job.finished:
                return job
            await asyncio.sleep(0.01)
        raise AssertionError('still running')

    async def asked(count: int) -> None:
        for _ in range(200):
            if len(fake_model.memory_calls) >= count:
                return
            await asyncio.sleep(0.01)
        raise AssertionError('not asked')

    more()
    fake_model.memory_error = 'Down.'
    await ended(replies.start_memory(cid))
    assert replies.paused(cid).error == 'Down.' and replies.start_memory(cid) is None
    fake_model.memory_error = ''
    await ended(replies.start_memory(cid, retry=True))
    assert replies.paused(cid) is None and len(conversations.memories.get(cid).steps) == 1

    more()  # You stop it: paused
    fake_model.memory_gate = asyncio.Event()
    job = replies.start_memory(cid)
    await asked(len(fake_model.memory_calls) + 1)
    replies.stop_memory(cid)
    await ended(job)
    assert replies.paused(cid).stopped and replies.start_memory(cid) is None

    fake_model.memory_gate = asyncio.Event()  # The app shutting down: not
    job = replies.start_memory(cid, retry=True)
    await asked(len(fake_model.memory_calls) + 1)
    replies.stop_all()
    await ended(job)
    assert job.stopped and replies.paused(cid) is None
    fake_model.memory_gate = None

    async def changed(self, job):
        raise memory_module.MemoryConflict('The chat changed: some of the messages to read were deleted.')
    monkeypatch.setattr(Replies, '_remember', changed)  # The chat changed meanwhile: not
    job = await ended(replies.start_memory(cid))
    assert job.conflict and job.error and replies.paused(cid) is None
    assert replies.start_memory(cid) is not None  # (goes on by itself)


async def test_memory_requests_know_what_the_lore_books_say(tmp_path, fake_model, memory_reads_everything):
    """The entries the messages bring in, as a reply would get them: the character's books and the persona's,
    those always in, all the messages scanned whatever the scan depth. Not the others, nor those switched off."""
    from rpapp.lorebooks import lore_book_store
    from rpapp.profiles import LoreBookRef
    conversations, conversation = make_chat(tmp_path, context=50_000)
    books = lore_book_store(tmp_path)
    world = new_lore_book('Eldwood')
    world.add_entry(comment='The ford', key=['river'], content='The ford crosses the river south of the glade.')
    world.add_entry(comment='Kneeling', key=['kneels'], content='{{char}} kneels only to the wounded.')
    world.add_entry(comment='The glade', key=[], content='The glade is sacred.', constant=True)
    world.add_entry(comment='Dragons', key=['dragon'], content='No dragon has been seen for a century.')
    world.add_entry(comment='Old river', key=['river'], content='Switched off.', disable=True)
    family = new_lore_book('Mira\'s family')
    family.add_entry(comment='Brann', key=['Brann'], content='Brann is {{user}}\'s cousin, a ferryman.')
    books.save(world)
    books.save(family)
    characters, personas = CharacterStore(tmp_path), PersonaStore(tmp_path)
    seraphina, mira = characters.get(conversation.character.id), personas.get(conversation.persona.id)
    seraphina.lorebooks = [LoreBookRef(id=world.id, name=world.name)]
    mira.lorebooks = [LoreBookRef(id=family.id, name=family.name)]
    characters.save(seraphina)
    personas.save(mira)
    settings = SettingsStore(tmp_path)
    s = settings.load()
    s.lore.scan_depth = 1  # (a reply would only look in the last message: the memory, in all it reads)
    settings.save(s)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        await send(user, 'Brann helped me cross the river.')
        await memory_settled(conversations, conversation.id, 1)
    [call] = fake_model.memory_calls
    known = call[1].content.split('# Already in the lore books (the entries these messages bring in)\n')[1] \
        .split('# Where things stood')[0]
    assert 'The glade\nThe glade is sacred.' in known                          # always in
    assert 'The ford\nThe ford crosses the river south of the glade.' in known  # a keyword in the last message
    assert 'Kneeling\nSeraphina kneels only to the wounded.' in known           # in the first one (the greeting)
    assert 'Brann\nBrann is Mira\'s cousin, a ferryman.' in known              # the persona's book
    assert 'dragon' not in known and 'Switched off' not in known
    assert 'characters\' descriptions, lore books or existing memories' in call[0].content


async def test_the_memory_page(tmp_path, fake_model):
    conversations, conversation = make_chat(tmp_path, context=50_000)
    c = conversations.load(conversation.id)
    for text in ('Hello.', 'Hi.', 'Again.'):
        c.add('user' if c.messages[-1].role == 'assistant' else 'assistant', text)
    conversations.save(c)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}/memories')
        await user.should_see(marker='memory-empty')

        before = MemoryState()
        first, _ = changes_from(json.loads(ADD_BRANN), before, days=[1])
        second, notes = changes_from(answer(events=[{'day': 1, 'title': 'Oona arrives', 'text': 'She brings herbs.'}],
                                            people=[{'id': 9, 'name': 'Nobody', 'text': '', 'keys': []}]),
                                     memory_module.apply_changes(before, first), days=[1])
        memory = conversations.memories.get(c.id)
        memory.steps = [MemoryStep(first=c.messages[0].id, last=c.messages[1].id, count=2, changes=first),
                        MemoryStep(first=c.messages[2].id, last=c.messages[3].id, count=2, changes=second, notes=notes)]
        conversations.memories.save(memory)
        await user.open(f'/conversations/{conversation.id}/memories')
        await user.should_see('4 messages read so far, up to day 1')
        with user.scope(marker='memory-state'):
            await user.should_see('Mira')
            await user.should_see('A wet travelling cloak')
            await user.should_see('(not known yet)')
        with user.scope(marker='memory-met'):
            await user.should_see('The ferryman who owes Mira a favour.')
        with user.scope(marker='memory-plotlines'):
            await user.should_see('Brann\'s favour')
            await user.should_see('With Brann')
        with user.scope(marker='memory-people'):
            await user.should_see('A gruff ferryman who owes Mira a favour.')
        with user.scope(marker='memory-events'):
            await user.should_see('Day 1')
            await user.should_see('Oona arrives')
        with user.scope(marker='memory-step-1'):
            await user.should_see('Messages 3–4')
            await user.should_see('1 event')
            await user.should_see('people: there is no entry 9 (Nobody): left out')
            await user.should_see('Read ahead')  # (its messages are all in the prompt still)
        await user.should_see('The last 2 are still in the prompt: in effect once their messages leave it.')
        assert the(user, 'memory-field-carrying').text == '(not known yet)'
        the(user, 'memory-start-carrying').set_value('A knife')  # (the start: the state now follows)
        await asyncio.sleep(0.1)
        assert the(user, 'memory-field-carrying').text == 'A knife'


async def test_its_requests_are_kept(tmp_path, fake_model, memory_reads_everything):
    """Each request, answered or not: what was sent, the thinking and the answer as they came, and what came of it.
    To see from the chat when an update fails, and on the Memory page; to download."""
    conversations, conversation = make_chat(tmp_path, context=50_000)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')

        # Cut off while it thought: the error says how much of it was thinking; Details shows it all
        thinking = 'Brann? A ferryman, met at the river. ' * 40
        fake_model.memory_answers = [Reply(text='', reasoning=thinking, finish_reason='length', model='fake/model-v2',
                                           provider='Fakes Inc', usage=Usage(prompt_tokens=900, completion_tokens=32_000,
                                                                             reasoning_tokens=31_990))]
        await send(user, 'Brann helped me cross the river.')
        await user.should_see('The memory wasn\'t updated: The answer was cut off at the max length (32,000 tokens, '
                              '31,990 of them thinking): raise it in Settings › Memory.')
        [failed] = conversations.memory_requests_of(conversation.id)
        messages = conversations.load(conversation.id).messages
        assert failed.reading == [messages[0].id, messages[1].id]
        assert failed.messages == fake_model.memory_calls[0] and [m.role for m in failed.messages] == ['system', 'user']
        assert failed.shape == fake_model.memory_params[0].response_format['json_schema']['schema']
        assert (failed.reasoning, failed.answer, failed.answered, failed.finish_reason) == (thinking, '', True, 'length')
        assert failed.problem.startswith('The answer was cut off') and failed.outcome == ''
        assert (failed.connection, failed.model, failed.answered_by, failed.max_tokens) == \
            ('Fake', 'fake/model', 'fake/model-v2', 32_000)
        user.find(marker='memory-details').click()
        await user.should_see(marker='memory-request-dialog')
        with user.scope(marker='memory-request-dialog'):
            await user.should_see('Memory request')
            await user.should_see('· Messages 1–2')
            await user.should_see('Not used: The answer was cut off')
            await user.should_not_see('The answer was cut off: it reached the max length.')  # (said already)
            await user.should_not_see('It ended with')
            await user.should_see('Fake · fake/model-v2 (Fakes Inc)')
            await user.should_see('900 tokens read, 32,000 written (31,990 thinking) · max length 32,000 tokens')
            await user.should_see('Nothing: it wrote no answer.')
            await user.should_see(marker='memory-request-thinking')  # (opened: there's no answer to see)
            user.find(marker='memory-request-download').click()
        downloaded = json.loads((await user.download.next()).content)
        assert downloaded['reasoning'] == thinking and downloaded['messages'][1]['content'] == failed.messages[1].content
        with user.scope(marker='memory-request-dialog'):
            user.find(marker='memory-request-close').click()
        await user.should_not_see(marker='memory-request-dialog')

        # A server that won't answer: kept too, said so
        fake_model.memory_error, fake_model.memory_error_status = 'Rate limited.', 429
        user.find(marker='memory-retry').click()
        await user.should_see('The memory wasn\'t updated: Rate limited.')
        newest = conversations.memory_requests_of(conversation.id)[0]
        assert (newest.problem, newest.answered, newest.usage) == ('Rate limited.', False, None)
        user.find(marker='memory-details').click()
        with user.scope(marker='memory-request-dialog'):
            await user.should_see('Nothing: no answer came.')
            await user.should_see(marker='memory-request-no-thinking')
            user.find(marker='memory-request-close').click()

        # One that worked: its update links to it
        fake_model.memory_error = ''
        fake_model.memory_answers = [Reply(text=ADD_BRANN, reasoning='Short notes.', finish_reason='stop')]
        user.find(marker='memory-retry').click()
        await user.should_see('Memory updated from 2 messages')
        await user.should_not_see(marker='memory-details')  # (only when it fails)
        [step] = conversations.memories.get(conversation.id).steps
        worked = conversations.memory_requests_of(conversation.id)[0]
        assert step.request == worked.id and worked.problem == '' and worked.answer == ADD_BRANN
        assert worked.outcome == '1 event, 1 new person, 1 character met, 1 plotline opened, Clothing changed'

        await user.open(f'/conversations/{conversation.id}/memories')
        await user.should_see(marker='memory-requests')
        with user.scope(marker='memory-request-0'):
            await user.should_see('Messages 1–2')
            await user.should_see('Memory updated: 1 event, 1 new person')
        with user.scope(marker='memory-request-1'):
            await user.should_see('Not used: Rate limited.')
        with user.scope(marker='memory-request-2'):
            await user.should_see('Not used: The answer was cut off')
        user.find(marker='memory-step-request-0').click()
        with user.scope(marker='memory-request-dialog'):
            await user.should_see('Memory updated: 1 event, 1 new person')
            await user.should_see('Short notes.')
            await user.should_see(ADD_BRANN[:40])  # (opened: the answer)
            await user.should_see('What it was sent')


async def test_a_prefill(tmp_path, fake_model, monkeypatch, memory_reads_everything):
    """The prefill (Settings › Memory), sent as the prompt's: the start of the model's answer, read from it on (or
    without it: held to its shape, a model may start over); or of its thinking, for a model that thinks first. The
    shape enforced or not as Settings › Memory says, a prefill or not."""
    conversations, conversation = make_chat(tmp_path, context=50_000)
    settings = SettingsStore(tmp_path)
    s = settings.load()
    s.memory.prefill = '{"notes": "'
    settings.save(s)
    rest = ADD_BRANN.removeprefix('{')  # (the answer, without its start: the prefill has it)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        fake_model.memory_answers = [Reply(text=f'Brann ferries Mira.", {rest}')]
        await send(user, 'Brann helped me cross the river.')
        await user.should_see('Memory updated from 2 messages: 1 event, 1 new person')
        assert fake_model.memory_calls[-1][-1].role == 'assistant'
        assert fake_model.memory_calls[-1][-1].content == '{"notes": "'
        assert fake_model.memory_continued[-1] == 'prefill' and fake_model.memory_params[-1].response_format
        request = conversations.memory_requests_of(conversation.id)[0]
        assert request.prefill_in == 'answer' and request.answer.startswith('Brann ferries Mira.')
        assert request.shape_enforced
        await user.open(f'/conversations/{conversation.id}/memories')
        user.find(marker='memory-step-request-0').click()
        with user.scope(marker='memory-request-dialog'):
            await user.should_see('Prefill: the start of its answer')
            await user.should_not_see(marker='memory-request-not-enforced')

        # Held to its shape, the model started over: what it wrote, read alone
        await user.open(f'/conversations/{conversation.id}')
        fake_model.memory_answers = [Reply(text=NOTHING_JSON)]
        await send(user, 'Brann waved.')
        await user.should_see('Memory checked from 2 messages: nothing new to keep.')

        # A prefill that opens its thinking: the answer is what follows it; never ended, there's none
        await user.open(f'/conversations/{conversation.id}')
        s.memory.prefill = '<think>\nShort notes:'
        settings.save(s)
        fake_model.memory_answers = [Reply(text=' Oona, the herbalist. {"draft": 1}', finish_reason='length')]
        await send(user, 'Then Oona came.')
        await user.should_see('The memory wasn\'t updated: The answer was cut off at the max length')
        fake_model.memory_answers = [Reply(text=' Oona, the herbalist. {"draft": 1}', finish_reason='stop')]
        user.find(marker='memory-retry').click()  # (not its draft: braces in its thinking)
        await user.should_see('The memory wasn\'t updated: The answer is only thinking: it never ended it')
        fake_model.memory_answers = [Reply(text=f' Oona. {{"draft": 1}}</think>\n{NOTHING_JSON}')]
        user.find(marker='memory-retry').click()
        await user.should_see('Memory checked from 2 messages: nothing new to keep.')
        fake_model.memory_answers = [Reply(text=NOTHING_JSON)]
        await send(user, 'Oona left.')  # (held to its shape, the JSON only: read alone)
        await user.should_see('Memory checked from 2 messages: nothing new to keep.')

        # A model that thinks first (a local model that's let think): the start of its thinking, the shape held
        monkeypatch.setattr(FakeConnection, 'thinks_first', lambda self: True)
        fake_model.memory_answers = [Reply(text=NOTHING_JSON, reasoning=' Nothing new.')]
        await send(user, 'We rested.')
        await user.should_see('Memory checked from 2 messages: nothing new to keep.')
        assert fake_model.memory_continued[-1] == 'prefill' and fake_model.memory_params[-1].response_format
        request = conversations.memory_requests_of(conversation.id)[0]
        assert (request.prefill_in, request.reasoning) == ('thinking', '<think>\nShort notes: Nothing new.')

        # Not held to its shape (Settings › Memory): only checked, and said so
        s.memory.enforce_shape = False
        settings.save(s)
        fake_model.memory_answers = [Reply(text=NOTHING_JSON)]
        await send(user, 'We left at dawn.')
        await user.should_see('Memory checked from 2 messages: nothing new to keep.')
        assert fake_model.memory_params[-1].response_format is None
        request = conversations.memory_requests_of(conversation.id)[0]
        assert not request.shape_enforced and not request.shape_refused
        await user.open(f'/conversations/{conversation.id}/memories')
        user.find(marker='memory-request-details-0').click()
        with user.scope(marker='memory-request-dialog'):
            await user.should_see('The answer wasn\'t held to its shape (Settings › Memory): it was checked instead.')


async def test_the_requests_kept_and_deleted(tmp_path, fake_model, monkeypatch):
    """The last KEEP_REQUESTS of a chat; deleting messages deletes those that read them; a fork has those of its
    memory; the Memory page shows them before there's any memory."""
    monkeypatch.setattr(memory_module, 'KEEP_REQUESTS', 3)
    conversations, conversation = make_chat(tmp_path, context=50_000)
    c = conversations.load(conversation.id)
    for text in ('One.', 'Two.', 'Three.', 'Four.'):
        c.add('user' if c.messages[-1].role == 'assistant' else 'assistant', text)
    conversations.save(c)
    ids = [m.id for m in c.messages]  # greeting, One, Two, Three, Four
    for number, reading in enumerate([ids[:1], ids[1:3], ids[3:4], ids[4:]], start=1):
        request = memory_module.MemoryRequest(made_at=datetime(2026, 12, 1, 10, number, tzinfo=timezone.utc),
                                              reading=reading, problem='Rate limited.' if number == 4 else '')
        conversations.keep_memory_request(c.id, request)
    kept = conversations.memory_requests_of(c.id)
    assert [r.reading for r in kept] == [ids[4:], ids[3:4], ids[1:3]]  # (the newest first: the oldest went)

    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}/memories')
        await user.should_see(marker='memory-empty')
        with user.scope(marker='memory-request-0'):
            await user.should_see('Message 5')
            await user.should_see('Not used: Rate limited.')
        with user.scope(marker='memory-request-2'):
            await user.should_see('Messages 2–3')
            await user.should_see('Memory checked: nothing new to keep.')

    memory = conversations.memories.get(c.id)
    memory.steps = [MemoryStep(first=ids[1], last=ids[2], request=kept[2].id),
                    MemoryStep(first=ids[3], last=ids[3], request=kept[1].id)]
    conversations.memories.save(memory)
    fork = conversations.fork(c.id, ids[2])  # (it has the first step's messages only)
    assert [r.id for r in conversations.memory_requests_of(fork.id)] == [kept[2].id]

    c.messages = [m for m in c.messages if m.id != ids[3]]
    conversations.save(c)
    conversations.delete_message_files(c.id, [ids[3]])
    assert [r.id for r in conversations.memory_requests_of(c.id)] == [kept[0].id, kept[2].id]
    conversations.delete(c.id)
    assert not (conversations.memory_requests.folder / c.id).exists()
    assert [r.id for r in conversations.memory_requests_of(fork.id)] == [kept[2].id]


async def test_deleting_the_conversation_deletes_its_memory(tmp_path, fake_model):
    conversations, conversation = make_chat(tmp_path)
    memory = conversations.memories.get(conversation.id)
    memory.steps = [MemoryStep(first='a', last='b')]
    conversations.memories.save(memory)
    path = conversations.memories.folder / f'{conversation.id}.json'
    old = conversations.folder / 'memories' / f'{conversation.id}.json'  # (the memory before it: left as it was)
    old.parent.mkdir()
    old.write_text('{"book": {}}', encoding='utf-8')
    assert path.exists() and path.parent.name == 'memory'
    conversations.delete(conversation.id)
    assert not path.exists() and not old.exists()
