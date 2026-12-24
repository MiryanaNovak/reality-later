"""Forking a chat at one of the AI's replies (⋯ › Fork from here): a new chat, a copy of it up to and including
that reply, with its memory as far as it had read those messages (conversations.py, memory.py)."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from nicegui.testing import user_simulation
from test_chat import choose, send, the
from test_memory import ADD_BRANN, LONG, TINY, make_chat

from rpapp.conversations import ChatMessage
from rpapp.memory import MemoryChanges, MemoryStep, Person
from rpapp.prompts import Prompt
from rpapp.replies import ReplyRecord
from rpapp.ui.app import build_root
from rpapp.ui.chat_page import BUSY_TEXT


def chat(*ids: str) -> list[ChatMessage]:
    """Messages: 'g' the greeting, 'u…' yours, 'a…' the AI's."""
    return [ChatMessage(id=i, role='user' if i.startswith('u') else 'assistant', content=i, greeting=i == 'g')
            for i in ids]


def names(memory) -> list[str]:
    return [p.name for p in memory.now().people]


def step(first: str, last: str, name: str) -> MemoryStep:
    return MemoryStep(first=first, last=last, changes=MemoryChanges(people=[Person(id=len(name), name=name)]))


# --- the copy of the chat ---------------------------------------------------------------------

def test_fork_in_the_store(tmp_path):
    conversations, c = make_chat(tmp_path)
    greeting = c.messages[0]
    u1, a1 = c.add('user', 'Hello.'), c.add('assistant', 'Rest now.')
    a1.alternatives, a1.alternative = ['Sleep.', 'Rest now.'], 1
    u2, a2 = c.add('user', 'Again.'), c.add('assistant', 'Still here.')
    conversations.save(c)
    for message in (u1, u2):
        conversations.prompts.save(c.id, message.id, Prompt(parts=[], connection=f'for {message.content}'))
    for message in (a1, a2):
        conversations.replies.save(c.id, message.id, ReplyRecord(versions=[None]))
    memory = conversations.memories.get(c.id)
    memory.steps = [step(greeting.id, u1.id, 'Brann'), step(a1.id, u2.id, 'Oona')]
    conversations.memories.save(memory)

    fork = conversations.fork(c.id, a1.id)
    saved = conversations.load(fork.id)
    assert saved.title == f'{c.title} (fork)' and saved.id != c.id
    assert [m.id for m in saved.messages] == [greeting.id, u1.id, a1.id]  # (the same ids)
    assert saved.messages[2].alternatives == ['Sleep.', 'Rest now.'] and saved.messages[2].alternative == 1
    assert (saved.character, saved.persona, saved.connection, saved.prompt) == \
        (c.character, c.persona, c.connection, c.prompt)
    assert saved.created_at > c.created_at
    assert conversations.prompts.get(fork.id, u1.id).connection == 'for Hello.'
    assert conversations.prompts.get(fork.id, u2.id) is None
    assert conversations.replies.get(fork.id, a1.id) is not None and conversations.replies.get(fork.id, a2.id) is None
    assert names(conversations.memories.get(fork.id)) == ['Brann']  # (the steps that read only messages it has)
    assert names(conversations.memories.get(c.id)) == ['Brann', 'Oona']
    assert len(conversations.load(c.id).messages) == 5  # (the original as it was)

    assert conversations.fork(c.id, a2.id).title == f'{c.title} (fork 2)'
    assert conversations.fork(fork.id, a1.id).title == f'{c.title} (fork 3)'  # (a fork's fork: no "(fork) (fork)")
    for message in (u1, greeting):
        with pytest.raises(ValueError):
            conversations.fork(c.id, message.id)
    with pytest.raises(KeyError):
        conversations.fork(c.id, 'nope')
    long_title = conversations.rename(c.id, 'x' * 200).title
    assert conversations.fork(c.id, a1.id).title == 'x' * 193 + ' (fork)'
    assert long_title == 'x' * 200

    plain, other = make_chat(tmp_path / 'plain')
    other.add('user', 'Hi.')
    reply = other.add('assistant', 'Hello.')
    plain.save(other)
    fork = plain.fork(other.id, reply.id)
    assert not plain.memories.exists(fork.id)  # (no memory: none made for the fork either)


# --- in the chat ------------------------------------------------------------------------------

def menu_items(user, message_id: str) -> set[str]:
    """Open a message's ⋯ menu (made as it opens): what's in it."""
    box = next(e for e in user.client.layout.descendants() if f'message-{message_id}' in e._markers)
    with user.scope(marker=f'message-{message_id}'):
        user.find(marker='actions').click()
    return {m for e in box.descendants() for m in e._markers if m.startswith('menu-')}


async def test_fork_from_the_chat(tmp_path, fake_model, monkeypatch):
    from rpapp import memory
    monkeypatch.setattr(memory, 'BATCH_MIN', 100)  # (small batches)
    conversations, conversation = make_chat(tmp_path, context=TINY)  # (half the room: kept for the memory)
    fake_model.memory_answers = [ADD_BRANN]
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        await send(user, 'Hello.')
        await send(user, LONG + 'Brann helped me cross.')
        await user.should_see('Memory updated from 4 messages')  # (the prompt had to drop the first ones: read)
        await send(user, 'Where is Brann now?')
        messages = conversations.load(conversation.id).messages
        greeting, hello, r1, _, r2, _, r3 = messages

        assert 'menu-fork' not in menu_items(user, greeting.id)
        assert 'menu-fork' not in menu_items(user, hello.id)
        assert 'menu-fork' in menu_items(user, r1.id)
        with user.scope(marker=f'message-{r2.id}'):
            choose(user, 'menu-fork')
        await user.should_see(f'Forked as "{conversation.title} (fork)"')
        [fork] = [c for c in conversations.list() if c.id != conversation.id]
        assert [m.id for m in fork.messages] == [m.id for m in messages[:5]]
        await user.should_not_see(marker=f'message-{r3.id}')  # (the fork is open)
        await user.should_see(marker=f'message-{r2.id}')
        assert names(conversations.memories.get(fork.id)) == ['Brann']  # (it had read up to the 4th message)
        await send(user, 'Where did Brann go?')  # the fork goes on with it
        assert names(conversations.memories.get(fork.id)) == ['Brann']
        assert len(conversations.load(conversation.id).messages) == 7  # (the original as it was)


async def test_not_while_a_reply_is_on_its_way(tmp_path, fake_model):
    conversations, conversation = make_chat(tmp_path, context=50_000)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        await send(user, 'Hello.')
        reply = conversations.load(conversation.id).messages[-1]
        fake_model.gate = asyncio.Event()
        await send(user, 'Again.', wait=False)
        assert not the(user, 'chat-input').enabled  # (replying)
        with user.scope(marker=f'message-{reply.id}'):
            choose(user, 'menu-fork')
        await user.should_see(BUSY_TEXT)
        assert len(conversations.list()) == 1
        fake_model.gate.set()
