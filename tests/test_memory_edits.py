"""Your edits to the memory (memory.MemoryEdit, the Memory page): kept in its history among the updates, replayed in
their place, counting right away, to undo; and what happens to them as the chat changes."""
import asyncio

from nicegui import ui
from nicegui.testing import user_simulation
from test_memory import ADD_BRANN, make_chat, memory_settled, send, the

from rpapp.memory import (
    Acquaintance,
    Event,
    Memory,
    MemoryChanges,
    MemoryEdit,
    MemoryStep,
    MetChange,
    NewEvent,
    Person,
    Plotline,
    apply_edit,
    edit_applies,
)
from rpapp.ui.app import build_root


def steps() -> list[MemoryStep]:
    first = MemoryChanges(events=[NewEvent(day=1, title='The ambush', text='Wolves on the road.')],
                          people=[Person(id=1, name='Brann', keys=['Brann', 'the ferryman'], text='A ferryman.')],
                          met=[MetChange(name='Brann', who='The ferryman.')],
                          opened=[Plotline(id=1, title='The map', status='Lost.', involves=['Brann'])],
                          state={'clothing': 'A coat'})
    second = MemoryChanges(events=[NewEvent(day=2, title='The river', text='They cross it.')])
    return [MemoryStep(first='m1', last='m2', count=2, changes=first),
            MemoryStep(first='m3', last='m4', count=2, changes=second)]


def test_each_kind_of_edit():
    memory = Memory(id='c', steps=steps())
    state = memory.now()
    assert [e.id for e in state.events] == [1, 2] and state.last_event_id == 2

    def edited(edit: MemoryEdit):
        return apply_edit(state, edit)
    assert edited(MemoryEdit(kind='state', target='clothing', item={'value': 'A cloak'})).state == {'clothing': 'A cloak'}
    assert edited(MemoryEdit(kind='state', target='clothing')).state == {}  # (not known)
    assert edited(MemoryEdit(kind='met', target='brann', item={'name': 'Bran', 'who': 'A friend.'})).met == \
        [Acquaintance(name='Bran', who='A friend.')]
    assert edited(MemoryEdit(kind='met', target='Brann')).met == []
    assert edited(MemoryEdit(kind='met', target='Ilse', item={'name': 'Ilse', 'who': ''}, new=True)).met[1].name == \
        'Ilse'
    moved = edited(MemoryEdit(kind='plotline', target='1', item={'title': 'The map', 'status': 'Found.',
                                                                 'involves': []}))
    assert moved.plotlines == [Plotline(id=1, title='The map', status='Found.')]
    added = edited(MemoryEdit(kind='plotline', target='2', item={'title': 'The heir'}, new=True))
    assert [p.id for p in added.plotlines] == [1, 2] and added.last_plotline_id == 2
    ended = edited(MemoryEdit(kind='ending', target='1', item={'ending': 'It burned.', 'day': 2}, new_id=3))
    assert ended.plotlines == [] and ended.events[-1] == Event(id=3, day=2, title='The map: how it ended',
                                                                text='It burned.')
    assert ended.last_event_id == 3
    person = edited(MemoryEdit(kind='person', target='1', item={'name': 'Brann', 'keys': ['Brann'], 'text': 'Old.'}))
    assert person.people == [Person(id=1, name='Brann', keys=['Brann'], text='Old.')]
    assert edited(MemoryEdit(kind='person', target='1')).people == []
    event = edited(MemoryEdit(kind='event', target='4', item={'day': 0, 'when': 'Years ago', 'title': 'A war'},
                              new=True))
    assert event.events[-1] == Event(id=4, day=0, when='Years ago', title='A war') and event.last_event_id == 4
    assert [e.id for e in edited(MemoryEdit(kind='event', target='1')).events] == [2]
    # What isn't there doesn't change (an update undone, say)
    gone = MemoryEdit(kind='event', target='9', item={'day': 1, 'title': 'X'})
    assert not edit_applies(state, gone) and edited(gone) == state


def test_replayed_in_their_place():
    """Kept among the updates (after those so far), counting right away, even after one not yet in effect; undone,
    their new ids stay taken."""
    memory = Memory(id='c', steps=steps()[:1])
    memory.edit(MemoryEdit(kind='event', target='1', item={'day': 1, 'title': 'The ambush', 'text': 'Bandits.'}))
    memory.edit(MemoryEdit(kind='event', target='2', item={'day': 1, 'title': 'A song'}, new=True))
    memory.steps.append(steps()[1])  # (its event: the next id, 3)
    assert [e.after for e in memory.edits] == [1, 1]
    now = memory.now()
    assert [(e.id, e.title, e.text) for e in now.events] == [(1, 'The ambush', 'Bandits.'), (2, 'A song', ''),
                                                             (3, 'The river', 'They cross it.')]
    memory.edit(MemoryEdit(kind='event', target='3', item={'day': 2, 'title': 'The ford'}))
    memory.edit(MemoryEdit(kind='person', target='1'))
    # With only the first update in effect: your edits all count, but the one to what the second wrote (not yet)
    prompt = memory.after(1)
    assert [e.title for e in prompt.events] == ['The ambush', 'A song'] and prompt.people == []
    assert [e.title for e in memory.now().events] == ['The ambush', 'A song', 'The ford']
    memory.edits[1].undone = True  # (undone: the event after it keeps its id)
    assert [(e.id, e.title) for e in memory.now().events] == [(1, 'The ambush'), (3, 'The ford')]
    assert memory.now().last_event_id == 3


def test_as_the_chat_changes():
    """Deleting messages undoes the updates that read them: your edits stay, after those left (those whose things
    are gone don't apply). A fork keeps the edits made where it is."""
    memory = Memory(id='c', steps=steps())
    memory.edit(MemoryEdit(kind='event', target='2', item={'day': 2, 'title': 'The ford'}))  # (the second's)
    memory.edit(MemoryEdit(kind='state', target='clothing', item={'value': 'A cloak'}))
    fork = memory.until(['m1', 'm2'], new_id='f')
    assert fork.edits == [] and [e.title for e in fork.now().events] == ['The ambush']
    assert memory.until(['m1', 'm2', 'm3', 'm4'], new_id='g').edits == memory.edits
    assert memory.forget({'m3'})
    assert [e.after for e in memory.edits] == [1, 1]
    state = memory.now()
    assert [e.title for e in state.events] == ['The ambush'] and state.state == {'clothing': 'A cloak'}
    assert not edit_applies(state, memory.edits[0])


async def test_editing_on_the_memory_page(tmp_path, fake_model):
    conversations, conversation = make_chat(tmp_path, context=50_000)
    greeting = conversation.messages[0].id
    memory = Memory(id=conversation.id, steps=[s.model_copy(update={'first': greeting, 'last': greeting})
                                               for s in steps()])
    conversations.memories.save(memory)

    def now():
        return conversations.memories.get(conversation.id).now()

    async def dialog(opener: str, *, values: dict | None = None, press: str = 'memory-edit-save') -> None:
        user.find(marker=opener).click()
        await user.should_see(marker=press)
        for marker, value in (values or {}).items():
            user.find(marker=marker).elements.pop().set_value(value)
        user.find(marker=press).click()
        await user.should_not_see(marker=press)

    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}/memories')
        await dialog('memory-edit-field-clothing', values={'memory-edit-value': 'A grey cloak'})
        assert now().state['clothing'] == 'A grey cloak'
        assert the(user, 'memory-field-clothing').text == 'A grey cloak'
        await user.should_see('Clothing: A grey cloak')  # (in the updates: your edit)
        await dialog('memory-edit-field-condition', press='memory-edit-unset')
        assert 'condition' not in now().state

        await dialog('memory-edit-person-1', values={'memory-edit-text': 'A ferryman with a limp.',
                                                     'memory-edit-keys': ['the boatman']})
        assert now().people == [Person(id=1, name='Brann', keys=['Brann', 'the boatman'],
                                       text='A ferryman with a limp.')]
        await dialog('memory-edit-met-0', values={'memory-edit-name': 'Bran'})
        assert now().met == [Acquaintance(name='Bran', who='The ferryman.')]
        await dialog('memory-edit-event-1', press='memory-edit-delete')
        assert [e.title for e in now().events] == ['The river']

        await dialog('memory-add-plotline', values={'memory-edit-title': 'The heir', 'memory-edit-status': 'Unknown.'})
        assert [(p.id, p.title) for p in now().plotlines] == [(1, 'The map'), (2, 'The heir')]
        user.find(marker='memory-add-event').click()  # (a title is needed)
        await user.should_see(marker='memory-edit-save')
        user.find(marker='memory-edit-save').click()
        await user.should_see('Give it a title.')
        user.find(kind=ui.button, content='Cancel').click()
        await user.should_not_see(marker='memory-edit-event')
        await dialog('memory-add-event', values={'memory-edit-title': 'A war', 'memory-edit-day': 0,
                                                 'memory-edit-when': 'Years ago'})
        assert now().events[-1] == Event(id=3, day=0, when='Years ago', title='A war')

        await dialog('memory-edit-plotline-1', press='memory-edit-end')  # (then: how it ended)
        await user.should_see(marker='memory-edit-ending-dialog')
        user.find(marker='memory-edit-ending').elements.pop().set_value('It burned.')
        user.find(marker='memory-edit-save').click()
        await user.should_not_see(marker='memory-edit-ending-dialog')
        assert [p.id for p in now().plotlines] == [2]
        assert now().events[-1] == Event(id=4, day=1, title='The map: how it ended', text='It burned.')

        saved = conversations.memories.get(conversation.id)
        assert [e.title for e in saved.edits] == [
            'Clothing: A grey cloak', 'Condition: (not known yet)', 'Brann changed', 'Character met: Brann → Bran changed',
            'Event "The ambush" deleted', 'Plotline "The heir" added', 'Event "A war" added', 'Plotline "The map" ended']
        assert all(e.after == 2 for e in saved.edits)

        user.find(marker='memory-edit-undo-4').click()  # (the deleted event: back)
        await user.should_see(marker='memory-edit-undone')
        assert [e.title for e in now().events][:2] == ['The ambush', 'The river']
        user.find(marker='memory-edit-undo-4').click()  # (redone)
        await user.should_not_see(marker='memory-edit-undone')
        assert 'The ambush' not in [e.title for e in now().events]


async def test_an_edit_while_the_memory_is_written(tmp_path, fake_model, memory_reads_everything):
    """Not while it's being written (it would be written over what you saw); and an edit that came meanwhile all
    the same: what it read is read again after the next reply."""
    conversations, conversation = make_chat(tmp_path, context=50_000)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        fake_model.memory_gate = asyncio.Event()
        fake_model.memory_answers = [ADD_BRANN]
        await send(user, 'Hello.')
        for _ in range(100):
            if fake_model.memory_calls:
                break
            await asyncio.sleep(0.03)
        await user.open(f'/conversations/{conversation.id}/memories')
        await user.should_see(marker='memory-busy')
        user.find(marker='memory-add-person').click()
        await user.should_see(marker='memory-edit-save')
        user.find(marker='memory-edit-name').elements.pop().set_value('Ilse')
        user.find(marker='memory-edit-save').click()
        await user.should_see('The memory is being updated: edit it once that\'s done.')
        assert conversations.memories.get(conversation.id).edits == []

        saved = conversations.memories.get(conversation.id)  # (one all the same: from another tab, say)
        saved.edit(MemoryEdit(kind='state', target='clothing', item={'value': 'A cloak'}))
        conversations.memories.save(saved)
        fake_model.memory_gate.set()
        for _ in range(100):
            if (kept := conversations.memory_requests_of(conversation.id)) and kept[0].problem:
                break
            await asyncio.sleep(0.03)
        [request] = conversations.memory_requests_of(conversation.id)
        assert request.problem.startswith('You edited the memory while it was written')
        memory = conversations.memories.get(conversation.id)
        assert memory.steps == [] and memory.paused is None  # (it goes on after the next reply)

        fake_model.memory_gate = None
        await user.open(f'/conversations/{conversation.id}')
        await send(user, 'Again.')
        await memory_settled(conversations, conversation.id, 1)
        assert conversations.memories.get(conversation.id).now().state == {'clothing': 'A cloak'}
