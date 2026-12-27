"""Compaction (compaction.py): a chat's older exchanges sent as short summaries, written in the background by a cheap
model, swapped in a batch at a time, with the cut where it would be were they all summarized already."""
import asyncio
import json

import pytest
from conftest import FakeConnection
from nicegui import ui
from nicegui.testing import user_simulation
from test_memory import make_chat, send
from test_prompts import cast, chat

from rpapp.compaction import DEFAULT_INSTRUCTIONS, HEADER, MAX_TOKENS, MAX_TOKENS_THINKING, Summary, \
    SummaryStore, exchanges, summarize, summary_messages
from rpapp.connections import Message, ModelError, OpenRouterConnection, connection_store, session_for
from rpapp.conversations import ConversationStore
from rpapp.prompts import PromptPart, _compacted, build_prompt
from rpapp.settings import CompactionSettings, ConnectionRef, Settings, SettingsStore
from rpapp.ui.app import build_root
from rpapp.ui.prompt_view import shares_of, show_prompt


# --- exchanges ------------------------------------------------------------------------------------------------

def test_exchanges():
    c = chat('Welcome.', 'Hi.', 'Hello, Mira.', 'Where are we?')
    c.add('assistant', 'In the glade.')
    c.add('assistant', 'The wind rises.')  # (the scene continued: the same exchange)
    found = exchanges(c.messages)
    assert [(e.start, e.end) for e in found] == [(0, 1), (1, 3), (3, 6)]  # (the greeting: one of its own)
    assert found[2].ids == tuple(m.id for m in c.messages[3:6]) and found[2].size == 3
    assert exchanges(chat('Hi.', 'Hello.', greeting=False).messages)[0].start == 0

    again = exchanges(c.messages)
    assert [e.fingerprint for e in again] == [e.fingerprint for e in found]  # (by their text)
    c.messages[1].content = 'Hi there.'
    assert [e.fingerprint for e in exchanges(c.messages)][1] != found[1].fingerprint
    assert exchanges([]) == []


def test_the_summaries_file_goes_with_its_chat(tmp_path):
    store = ConversationStore(tmp_path)
    character, persona = cast()
    character.first_messages = ['Welcome.']
    c = store.start(character, persona)
    c.add('user', 'Hi.')
    reply = c.add('assistant', 'Hello.')
    store.save(c)
    summaries = store.summaries.get(c.id)
    assert summaries.items == {} and summaries.problem == ''  # (none yet)
    summaries.items['abc'] = Summary(text='Seraphina welcomes Mira.', messages=[c.messages[0].id])
    store.summaries.save(summaries)
    saved = json.loads((tmp_path / 'conversations' / 'summaries' / f'{c.id}.json').read_text())
    assert saved['items']['abc']['text'] == 'Seraphina welcomes Mira.'

    fork = store.fork(c.id, reply.id)
    assert store.summaries.get(fork.id).texts() == {'abc': 'Seraphina welcomes Mira.'}
    store.delete(c.id)
    assert not (tmp_path / 'conversations' / 'summaries' / f'{c.id}.json').exists()
    assert store.summaries.get(fork.id).items  # (the fork's own)
    (tmp_path / 'conversations' / 'summaries' / 'broken.json').write_text('{oops')
    assert SummaryStore(tmp_path / 'conversations' / 'summaries').get('broken').items == {}


# --- writing one --------------------------------------------------------------------------------------------

async def test_summarize(fake_model):
    lines = ['Mira: Where is Brann?', 'Narrator: *Seraphina points at the river.* "At the ferry."']
    messages = summary_messages(lines, ['Mira wakes up in the glade.'], instructions='', char='Seraphina',
                                user='Mira')
    assert messages[0].content == DEFAULT_INSTRUCTIONS.replace('{{user}}', 'Mira')  # (nothing added after them)
    assert messages[0].content.startswith('You summarize roleplay chats.\n\nEach message starts with its sender: '
                                          'Mira or Narrator.')
    assert messages[1].content == (
        'What happened just before, already summarized (for context: don\'t repeat it):\n'
        '- Mira wakes up in the glade.\n\n'
        'The exchange to summarize:\n\n'
        'Mira: Where is Brann?\n\nNarrator: *Seraphina points at the river.* "At the ferry."')
    mine = summary_messages(lines, [], instructions='Summarize {{char}}\'s scene.', char='Seraphina', user='Mira')
    assert mine[0].content == 'Summarize Seraphina\'s scene.'  # (yours, as they are: {{char}} still the name)
    assert mine[1].content.startswith('The exchange to summarize:')  # (nothing before: the first one)

    connection = FakeConnection(name='Fake')
    connection.params.stop = ['Mira:']
    fake_model.summaries = ['Summary: Mira asks for Brann; Seraphina points to the ferry.', '  ']
    assert await summarize(lines, [], connection=connection, instructions='', char='Seraphina', user='Mira') == \
        'Mira asks for Brann; Seraphina points to the ferry.'  # ("Summary:" left out)
    assert connection.params.stop == ['Mira:']  # (a copy without them was used)
    with pytest.raises(ValueError, match='empty answer'):
        await summarize(lines, [], connection=connection, instructions='', char='Seraphina', user='Mira')

    # Thinking left in the answer, though asked not to (a whole block, or its end: its start in the template)
    fake_model.summaries = ['<think>\nWho asks? Mira.\n</think>\n\nMira asks for Brann.',
                            'Brann: the ferry.\n</think>\nSeraphina points to the ferry.']
    assert await summarize(lines, [], connection=connection, instructions='', char='Seraphina', user='Mira') == \
        'Mira asks for Brann.'
    assert await summarize(lines, [], connection=connection, instructions='', char='Seraphina', user='Mira') == \
        'Seraphina points to the ferry.'


async def test_summarize_with_a_prefill(fake_model):
    """Settings › Compaction › Prefill: the start of the answer, for the model to go on from (empty or spaces: none).
    The summary is what it adds, or the prefill and that with keep_prefill; after a </think>, what follows it."""
    lines = ['Mira: Where is Brann?', 'Seraphina: *She points at the river.* "At the ferry."']
    connection = FakeConnection(name='Fake')

    async def summary(prefill: str, keep: bool = False, answer: str = ' asks for Brann; Seraphina points.') -> str:
        fake_model.summaries = [answer]
        return await summarize(lines, [], connection=connection, instructions='', char='Seraphina', user='Mira',
                               prefill=prefill, keep_prefill=keep)

    assert await summary('  \n ', answer='Mira asks.') == 'Mira asks.'  # (only spaces: none)
    assert fake_model.summary_calls[-1][-1].role == 'user' and fake_model.summary_continued[-1] is False

    assert await summary('{{user}}  ') == 'asks for Brann; Seraphina points.'  # (only what it added)
    assert fake_model.summary_calls[-1][-1] == Message(role='assistant', content='Mira')  # (filled, trimmed)
    assert fake_model.summary_continued[-1] == 'prefill'  # (asked to go on from it)
    assert fake_model.summary_params[-1].max_tokens == MAX_TOKENS
    assert await summary('{{user}}', keep=True) == 'Mira asks for Brann; Seraphina points.'

    # A prefill that opens the model's thinking: the summary is what follows it, kept or not
    thought = 'Brann: the ferry. Keep it short.\n</think>\n\nMira asks for Brann; Seraphina points to the ferry.'
    for keep in (False, True):
        assert await summary('<think>\nWho: Mira, Seraphina.', keep=keep, answer=thought) == \
            'Mira asks for Brann; Seraphina points to the ferry.'

    with pytest.raises(ValueError, match='empty answer'):  # (the prefill alone isn't a summary)
        await summary('Mira asks', keep=True, answer='   ')

    # A prefill that opens the thinking, cut short before it ends: no summary (not the thinking as one), and room
    with pytest.raises(ValueError, match='empty answer'):
        await summary('<think>\nWho: Mira, Seraphina.', keep=True, answer='\nMira asks; Seraphina points; Mira')
    assert fake_model.summary_params[-1].max_tokens == MAX_TOKENS_THINKING


async def test_how_it_was_asked_for(fake_model):
    """on_request: how each summary was asked for and what came back (Story so far shows it): the messages sent,
    where the prefill went, the connection, the room; the thinking (starting with the prefill, for a model that
    thinks first), the answer as it came, the summary kept; or why there's none."""
    from rpapp.compaction import SummaryRequest
    from rpapp.connections import Reply, Usage
    lines = ['Mira: Where is Brann?', 'Seraphina: *She points at the river.* "At the ferry."']
    kept: list[SummaryRequest] = []

    async def summary(connection, answer, **kw) -> str:
        fake_model.summaries = [answer]
        return await summarize(lines, ['Mira wakes in the glade.'], connection=connection, instructions='',
                               char='Seraphina', user='Mira', on_request=kept.append, **kw)

    plain = FakeConnection(name='Fake', model='fake/one')
    usage = Usage(prompt_tokens=420, completion_tokens=31)
    assert await summary(plain, Reply(text='Summary: Mira asks; Seraphina points.', model='fake/one-0905',
                                      finish_reason='stop', usage=usage)) == 'Mira asks; Seraphina points.'
    [request] = kept
    assert request.messages == fake_model.summary_calls[-1] and request.prefill_in == ''
    assert (request.connection, request.model, request.temperature, request.max_tokens) == (
        'Fake', 'fake/one-0905', 0.3, MAX_TOKENS)
    assert (request.answer, request.summary, request.problem) == (
        'Summary: Mira asks; Seraphina points.', 'Mira asks; Seraphina points.', '')
    assert request.usage == usage and request.finish_reason == 'stop' and request.reasoning == ''
    assert request.seconds >= 0 and request.made_at is not None

    thinking = FakeConnection(name='Thinks', thinks=True)
    await summary(thinking, Reply(text='Mira asks for Brann.', reasoning=' Brann: the ferry.'), prefill='Who: {{user}}.')
    assert kept[-1].prefill_in == 'thinking' and kept[-1].reasoning == 'Who: Mira. Brann: the ferry.'
    assert kept[-1].messages[-1] == Message(role='assistant', content='Who: Mira.')
    await summary(plain, Reply(text=' asks.'), prefill='{{user}}')
    assert kept[-1].prefill_in == 'answer' and kept[-1].summary == 'asks.'

    with pytest.raises(ValueError):  # (none written: why, with what came)
        await summary(thinking, Reply(text='', reasoning='Long thoughts', finish_reason='length'))
    assert kept[-1].problem == 'the model spent all its room thinking, and wrote no summary'
    assert kept[-1].reasoning == 'Long thoughts' and kept[-1].summary == ''
    fake_model.summary_error = 'Rate limited.'
    with pytest.raises(ModelError):
        await summary(plain, 'unused')
    assert kept[-1].problem == 'Rate limited.' and kept[-1].answer == '' and len(kept) == 5


async def test_summarize_with_a_model_that_thinks(fake_model):
    """A connection whose model thinks first (a local model's "Let it think": thinks_first()): the prefill is the
    start of its thinking (the connection sends it so), never kept in the summary; room to think."""
    lines = ['Mira: Where is Brann?', 'Seraphina: *She points at the river.* "At the ferry."']
    connection = FakeConnection(name='Fake', thinks=True)
    for keep in (False, True):
        fake_model.summaries = ['Mira asks for Brann; Seraphina points to the ferry.']
        assert await summarize(lines, [], connection=connection, instructions='', char='Seraphina', user='Mira',
                               prefill='Who: {{user}}, {{char}}.', keep_prefill=keep) == \
            'Mira asks for Brann; Seraphina points to the ferry.'
        assert fake_model.summary_calls[-1][-1] == Message(role='assistant', content='Who: Mira, Seraphina.')
        assert fake_model.summary_continued[-1] == 'prefill'
        assert fake_model.summary_params[-1].max_tokens == MAX_TOKENS_THINKING


# --- in the prompt ------------------------------------------------------------------------------------------

def compaction(keep_full=4, batch=2) -> Settings:
    settings = Settings()
    settings.compaction = CompactionSettings(enabled=True, keep_full=keep_full, batch=batch)
    return settings


def long_chat(pairs: int, words: int = 1):
    """The greeting, then `pairs` of Mira's messages and Seraphina's replies."""
    filler = ' and so on' * (words - 1)
    texts = ['Welcome.'] + [f'{"Mira" if i % 2 else "Seraphina"} says {i}{filler}.' for i in range(1, 2 * pairs + 1)]
    return chat(*texts)


def all_summarized(c, text='S{}'):
    return {e.fingerprint: text.format(k) for k, e in enumerate(exchanges(c.messages))}


def test_older_exchanges_go_in_short():
    character, persona = cast()
    c = long_chat(9)  # 19 messages: the greeting and 9 exchanges
    summaries = all_summarized(c)
    prompt = build_prompt(c, character=character, persona=persona, settings=compaction(), summaries=summaries)
    assert [p.kind for p in prompt.parts] == ['scenario'] + ['summary'] * 9 + ['message'] * 4 + ['final']  # (the day)
    assert [p.source for p in prompt.parts[1:5]] == ['Summaries: their heading', 'Summary of message 1',
                                                     'Summary of messages 2–3', 'Summary of messages 4–5']
    assert prompt.parts[9].source == 'Summary of messages 14–15'
    assert prompt.parts[10].content == c.messages[15].content  # (the last 4 in full, from one of Mira's)
    r = prompt.report
    assert (r.compaction, r.summarized_messages, r.summaries_sent, r.summaries_missing, r.messages_left_out) == \
        (True, 15, 8, 0, 0)
    [system, *chat_messages] = prompt.messages()
    assert system.content.endswith(f'{HEADER}\n\nS0\n\nS1\n\nS2\n\nS3\n\nS4\n\nS5\n\nS6\n\nS7')
    assert [m.role for m in chat_messages] == ['user', 'assistant', 'user', 'assistant', 'system']  # (the day)

    # A batch of 3: the 8 older exchanges go 6 in short, 2 in full until the next batch is complete.
    prompt = build_prompt(c, character=character, persona=persona, settings=compaction(batch=3), summaries=summaries)
    assert (prompt.report.summaries_sent, prompt.report.summarized_messages) == (6, 11)
    assert prompt.parts[8].content == c.messages[11].content

    # Compaction off, or no summaries to give: the chat as before.
    for settings, given in ((Settings(), summaries), (compaction(), None)):
        prompt = build_prompt(c, character=character, persona=persona, settings=settings, summaries=given)
        assert [p.kind for p in prompt.parts] == ['scenario', 'start'] + ['message'] * 19 + ['final']
        assert not prompt.report.compaction


def test_one_not_written_yet():
    character, persona = cast()
    c = long_chat(9)
    summaries = all_summarized(c)
    del summaries[exchanges(c.messages)[3].fingerprint]
    prompt = build_prompt(c, character=character, persona=persona, settings=compaction(), summaries=summaries)
    r = prompt.report
    assert (r.summaries_sent, r.summarized_messages, r.summaries_missing) == (3, 5, 1)  # (those after it: in full,
    assert [p.kind for p in prompt.parts].count('message') == 14  # so that the summaries come in order)
    assert prompt.parts[5].content == c.messages[5].content

    # The prompt view says so; and why, when they can't be written.
    r.summaries_problem = 'Rate limited.'
    assert [s.key for s in shares_of(prompt)] == ['character', 'summaries', 'messages', 'final']


def plan(costs, room, summaries, settings, c):
    return _compacted(c.messages, costs, room, summaries, settings)


def test_more_in_short_when_its_too_long_then_more_left_out():
    c = long_chat(9)  # 10 exchanges: the greeting, then 9 of 2 messages; the last 4 messages kept in full
    found = exchanges(c.messages)
    costs = [100] * len(c.messages)
    short = PromptPart(role='system', content='S0').tokens
    settings = CompactionSettings(enabled=True, keep_full=4, batch=3)
    summaries = all_summarized(c)

    fits = plan(costs, 10_000, summaries, settings, c)
    assert (fits.left_out, fits.full_from, fits.sent) == (0, found[6].start, 6)  # (2 batches of the 8 older ones)

    # 6 summaries and 4 exchanges in full don't fit, the 8 older ones in short do: all 8 go, before their batch.
    tight = plan(costs, 6 * short + 700, summaries, settings, c)
    assert (tight.left_out, tight.full_from, tight.sent, tight.missing) == (0, found[8].start, 8, 0)

    # Summaries not written yet: the older ones in full, so more of the start is left out to fit, for now. The
    # cut where the summaries are wanted is the one it'll have once they're written.
    for k in range(5, 10):
        summaries.pop(found[k].fingerprint)
    short_of = plan(costs, 6 * short + 700, summaries, settings, c)
    assert short_of.wanted_from == 0 and short_of.left_out > 0
    first = next(k for k, e in enumerate(found) if e.start == short_of.left_out)
    sent = short_of.sent * short + sum(costs[found[max(first, 5)].start:])
    assert sent <= 6 * short + 700  # (it fits)
    assert short_of.missing == 1  # (exchange 5: that of the first batches not written yet)


def test_an_existing_chat_when_compaction_is_turned_on():
    """Turned on in a long chat, the summaries of its recent exchanges are written first (where the cut would be
    if all were summaries of a fifth of their exchange): they're used at once, from where they begin. Shorter than
    that, they make the cut move back: the older ones are written next, and then the whole chat goes in short."""
    c = long_chat(29)  # 30 exchanges: the greeting, then 29 of 2 messages
    found = exchanges(c.messages)
    costs = [100] * len(c.messages)
    settings = CompactionSettings(enabled=True, keep_full=4, batch=2)  # (28 older exchanges)
    room = 1000
    first = plan(costs, room, {}, settings, c)
    wanted = next(k for k, e in enumerate(found) if e.start == first.wanted_from)
    assert (first.sent, first.missing) == (0, 28 - wanted)  # (none yet: the chat in full, cut)
    assert first.left_out > first.wanted_from > 0  # (a summary reckoned at 40 tokens: the start still left out)

    summaries = {e.fingerprint: f'S{k}' for k, e in enumerate(found[wanted:28], start=wanted)}  # (written)
    second = plan(costs, room, summaries, settings, c)
    assert second.left_out == found[wanted].start and second.sent == 28 - wanted  # (used at once)
    assert second.wanted_from == 0 and second.missing == wanted  # (5 tokens, not 40: all of it wanted now)

    summaries.update({e.fingerprint: f'S{k}' for k, e in enumerate(found[:wanted])})
    third = plan(costs, room, summaries, settings, c)
    assert (third.left_out, third.sent, third.missing, third.full_from) == (0, 28, 0, found[28].start)


def test_the_start_stays_put_as_the_chat_grows():
    """A reply at a time, the prompt's start changes only when a batch of summaries comes in (the summaries already
    there stay as they were: providers reuse that much), or when the cut moves, which is seldom."""
    character, persona = cast()
    connection = OpenRouterConnection(name='Small', model='a/b', context_window=3_000)
    connection.params.max_tokens = 300
    settings = compaction(keep_full=6, batch=4)
    c = long_chat(120, words=12)
    summaries = all_summarized(c, text='Seraphina and Mira talk about the river, the ferry and the roads ({}).')
    before = None
    cuts, swaps, batches = set(), 0, 0
    for pairs in range(10, 121):
        grown = c.model_copy(update={'messages': c.messages[:1 + 2 * pairs]})
        prompt = build_prompt(grown, character=character, persona=persona, settings=settings, connection=connection,
                              summaries=summaries)
        r = prompt.report
        assert r.tokens <= r.available
        assert r.summaries_missing == 0
        shown = [p.source for p in prompt.parts if p.kind == 'summary']
        if before is not None and r.messages_left_out == before[0]:
            if shown != before[1]:
                swaps += 1
                assert shown[:len(before[1])] == before[1]  # (the start: as it was)
                assert 0 < len(shown) - len(before[1]) <= 4  # (a batch; or, just before the cut moves, as many
                batches += len(shown) - len(before[1]) == 4  # as needed to fit)
        cuts.add(r.messages_left_out)
        before = (r.messages_left_out, shown)
    assert len(cuts) <= 6  # (the cut moves by a fifth of the room: 110 replies, a handful of moves)
    assert batches >= 12 and swaps < 60  # (mostly every 4 replies, while the cut stays)


# --- written in the background ------------------------------------------------------------------------------

def turn_on(tmp_path, **changes):
    settings = SettingsStore(tmp_path)
    s = settings.load()
    s.compaction = CompactionSettings(enabled=True, **changes)
    settings.save(s)
    return settings


async def written(conversations, conversation_id, count):
    for _ in range(200):
        await asyncio.sleep(0.02)
        if len(conversations.summaries.get(conversation_id).items) >= count:
            return conversations.summaries.get(conversation_id)
    raise AssertionError(f'{len(conversations.summaries.get(conversation_id).items)} summaries, not {count}')


async def test_summaries_after_each_reply(tmp_path, fake_model):
    conversations, conversation = make_chat(tmp_path, context=4_000)
    turn_on(tmp_path, keep_full=2, batch=1)
    fake_model.summaries = ['Seraphina tends to Mira.', 'Mira says hello; Seraphina smiles.']
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        await send(user, 'Hello.')  # (now the greeting is older than the last 2 messages)
        summaries = await written(conversations, conversation.id, 1)
        [call] = fake_model.summary_calls
        assert call[0].content.startswith('You summarize roleplay chats.\n\nEach message starts with its sender: '
                                          'Mira or Narrator.')
        assert call[1].content == 'The exchange to summarize:\n\nNarrator (day 1): *Seraphina kneels beside Mira.*'
        assert session_for(conversation.id, 'summary') in fake_model.sessions  # (its calls: their own session)
        [(key, summary)] = summaries.items.items()
        assert summary.text == 'Seraphina tends to Mira.'
        request = conversations.summary_requests.get(conversation.id, f'{key}-0')  # (how it was asked: its piece's)
        assert request.messages == call and request.summary == 'Seraphina tends to Mira.'
        assert summary.messages == [conversations.load(conversation.id).messages[0].id]

        await send(user, 'How long did I sleep?')
        summaries = await written(conversations, conversation.id, 2)
        second = fake_model.summary_calls[1]
        assert second[1].content.startswith('What happened just before, already summarized (for context: don\'t '
                                            'repeat it):\n- On day 1: Seraphina tends to Mira.\n\n')  # (the one
        # before, under its label)
        assert second[1].content.endswith('Mira (day 1): Hello.\n\nNarrator (day 1): *Seraphina smiles.* Rest now.')
        messages = conversations.load(conversation.id).messages
        prompt = conversations.prompts.get(conversation.id, messages[-2].id)  # (that reply's)
        assert [p.content for p in prompt.parts if p.kind == 'summary'] == [HEADER, 'On day 1:\nSeraphina tends to '
                                                                                   'Mira.']
        assert prompt.report.summarized_messages == 1
        sent = fake_model.calls[-1]
        assert sent[0].content.endswith(f'{HEADER}\n\nOn day 1:\nSeraphina tends to Mira.')
        assert sent[1].content == 'Hello.'  # (the chat, from the first message not summarized)

        # The greeting edited: its summary isn't good any more, another one is written (when the chat opens).
        stored = conversations.load(conversation.id)
        stored.messages[0].content = '*Seraphina kneels beside Mira, worried.*'
        conversations.save(stored)
        await user.open(f'/conversations/{conversation.id}')
        for _ in range(100):
            await asyncio.sleep(0.02)
            if len(fake_model.summary_calls) == 3 and key not in conversations.summaries.get(conversation.id).items:
                break
        summaries = conversations.summaries.get(conversation.id)
        assert key not in summaries.items and len(summaries.items) == 2  # (the old one: gone)
        assert conversations.summary_requests.ids(conversation.id) == sorted(f'{k}-0' for k in summaries.items)  # (its
        # request too: by its piece)
        assert 'worried' in fake_model.summary_calls[2][1].content


async def test_when_they_cant_be_written(tmp_path, fake_model):
    conversations, conversation = make_chat(tmp_path, context=4_000)
    settings = turn_on(tmp_path, keep_full=2, batch=1)
    fake_model.summary_error = 'Rate limited.'
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        await send(user, 'Hello.')
        for _ in range(100):
            await asyncio.sleep(0.02)
            if conversations.summaries.get(conversation.id).problem:
                break
        assert conversations.summaries.get(conversation.id).problem == 'Rate limited.'
        await send(user, 'Still there?')  # (the reply comes all the same, the chat in full)
        messages = conversations.load(conversation.id).messages
        prompt = conversations.prompts.get(conversation.id, messages[-2].id)
        assert prompt.report.summaries_problem == 'Rate limited.' and prompt.report.summaries_sent == 0
        assert prompt.report.summaries_missing == 1

        fake_model.summary_error = ''  # (it works again: the next reply tries again)
        await send(user, 'Good.')
        summaries = await written(conversations, conversation.id, 3)
        assert summaries.problem == ''

        # A summaries' connection that was deleted: said, for the prompt view.
        s = settings.load()
        s.compaction.connection = ConnectionRef(id='gone', name='Cheap')
        settings.save(s)
        await send(user, 'And now?')
        for _ in range(100):
            await asyncio.sleep(0.02)
            if conversations.summaries.get(conversation.id).problem:
                break
        assert conversations.summaries.get(conversation.id).problem == (
            'The summaries\' connection "Cheap" is missing: choose another one in Settings › Compaction.')


async def test_catching_up_in_an_existing_chat(tmp_path, fake_model):
    conversations, conversation = make_chat(tmp_path, context=1_500)
    for i in range(1, 41):  # (written before compaction was turned on: too long to go in full)
        conversation.add('user' if i % 2 else 'assistant', f'Message {i}: ' + 'we walk along the river. ' * 8)
    conversations.save(conversation)
    settings = turn_on(tmp_path, keep_full=4, batch=2)
    s = settings.load()
    s.memory.enabled = False  # (compaction alone: with the memory, those it reads would leave the prompt)
    settings.save(s)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')  # (opened: they're written, in rounds)
        await written(conversations, conversation.id, 19)  # (all those older than the last 4 messages)
        calls = [call[1].content for call in fake_model.summary_calls]
        assert len(calls) == 19 and 'Message 39' not in ''.join(calls)
        await send(user, 'Shall we rest?')
        messages = conversations.load(conversation.id).messages
        r = conversations.prompts.get(conversation.id, messages[-2].id).report
        # (all of it, in short but the last 3 exchanges: the memory's room is the chat's, with the memory off)
        assert (r.messages_left_out, r.summaries_sent, r.summaries_missing) == (0, 18, 0)


async def test_their_own_connection(tmp_path, fake_model):
    conversations, conversation = make_chat(tmp_path, context=4_000)
    cheap = FakeConnection(name='Cheap', model='cheap/model')
    connection_store(tmp_path).save(cheap)
    turn_on(tmp_path, keep_full=2, batch=1, connection=ConnectionRef(id=cheap.id, name='Cheap'),
            instructions='Sum up {{char}} and {{user}}.')
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        await send(user, 'Hello.')
        await written(conversations, conversation.id, 1)
        assert fake_model.summary_calls[0][0].content == 'Sum up Seraphina and Mira.'
        assert fake_model.summary_calls[0][-1].role == 'user'  # (no prefill set)

    turn_on(tmp_path, keep_full=2, batch=1, connection=ConnectionRef(id=cheap.id, name='Cheap'),
            prefill='In short, {{user}}', keep_prefill=True)
    fake_model.summaries = [' rests.']
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        await send(user, 'Goodnight.')
        await written(conversations, conversation.id, 2)
        assert fake_model.summary_calls[-1][-1] == Message(role='assistant', content='In short, Mira')
        summaries = conversations.summaries.get(conversation.id).items.values()
        assert 'In short, Mira rests.' in {s.text for s in summaries}


# --- the prompt view, and Settings -------------------------------------------------------------------------

async def test_the_prompt_view_shows_them(tmp_path):
    character, persona = cast()
    c = long_chat(9)
    summaries = all_summarized(c)
    del summaries[exchanges(c.messages)[6].fingerprint]
    prompt = build_prompt(c, character=character, persona=persona, settings=compaction(), summaries=summaries)
    prompt.report.summaries_problem = 'Rate limited.'

    def root() -> None:
        ui.button('Show', on_click=lambda: show_prompt(prompt, None, time=str, copy_js=lambda _: '')).mark('show')

    async with user_simulation(root) as user:
        await user.open('/')
        user.find(marker='show').click()
        await user.should_see('11 older messages sent in short, as 6 summaries (Settings › Compaction).')
        await user.should_see('1 older exchange not summarized yet: it goes in short once written, in the '
                              'background.')
        await user.should_see('Summaries couldn\'t be written: Rate limited.')
        await user.should_see(marker='legend-summaries')
        await user.should_see('6 summaries of 11 messages, about')
        user.find(marker='legend-summaries').click()
        with user.scope(marker='section-summaries'):
            await user.should_see('The last 4 messages always go in full')
            await user.should_see('S5')

    # On, with none yet: a section all the same, to say why.
    prompt = build_prompt(chat('Welcome.', 'Hi.'), character=character, persona=persona, settings=compaction(),
                          summaries={})
    async with user_simulation(root) as user:
        await user.open('/')
        user.find(marker='show').click()
        with user.scope(marker='section-summaries'):
            await user.should_see('None yet')


async def test_settings(tmp_path):
    settings = SettingsStore(tmp_path)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open('/settings')
        await user.should_see('Compaction')
        switch = user.find(marker='compaction-enabled').elements.pop()
        assert switch.value is False  # (off until you turn it on)
        switch.set_value(True)
        user.find(marker='compaction-keep-full').elements.pop().set_value(20)
        user.find(marker='compaction-batch').elements.pop().set_value(6)
        instructions = user.find(marker='compaction-instructions').elements.pop()
        assert instructions.value == DEFAULT_INSTRUCTIONS
        instructions.set_value('Short, please.')
        await user.should_see(marker='compaction-reset')
        await user.should_see(marker='compaction-context-hint')
        assert not any('compaction-answer' in e._markers for e in user.client.layout.descendants())  # (none added)
        await user.should_see(marker='compaction-narrator')
        prefill = user.find(marker='compaction-prefill').elements.pop()
        assert prefill.value == '' and not prefill.props.get('placeholder')  # (empty: none, no default shown)
        assert user.find(marker='compaction-keep-prefill').elements.pop().value is False
        prefill.set_value('<think>\n')
        user.find(marker='compaction-keep-prefill').elements.pop().set_value(True)
        settings.flush()
        assert settings.load().compaction == CompactionSettings(enabled=True, keep_full=20, batch=6,
                                                                instructions='Short, please.', prefill='<think>\n',
                                                                keep_prefill=True)
        user.find(marker='compaction-reset').click()
        settings.flush()
        assert settings.load().compaction.instructions == ''


def test_messages_as_summaries_and_the_memory_read_them():
    """With their sender (your persona's name, or Narrator) and the day each starts on: one that moves to another
    day partway, whole, its day line where it was; one that starts with a day line, on that day."""
    from rpapp.conversations import ChatMessage
    from rpapp.compaction import read_as
    messages = [ChatMessage(role='assistant', content='*Seraphina kneels beside Mira.* ![a](pictures/a.png)'),
                ChatMessage(role='user', content='  I keep watch.  '),
                ChatMessage(role='assistant', content='*The fire burns low.*\n\nDay 2 — Dawn\n*Wren wakes you.*'),
                ChatMessage(role='user', content='I get up.'),
                ChatMessage(role='assistant', content='Day 3 — Noon\n*The road.*')]
    assert read_as(messages, range(5), 'Mira') == [
        'Narrator (day 1): *Seraphina kneels beside Mira.*', 'Mira (day 1): I keep watch.',
        'Narrator (day 1): *The fire burns low.*\n\nDay 2 — Dawn\n*Wren wakes you.*', 'Mira (day 2): I get up.',
        'Narrator (day 3): Day 3 — Noon\n*The road.*']
    assert read_as(messages, [3, 4], 'Mira') == read_as(messages, range(5), 'Mira')[3:]
