"""Seeing the summaries (ui/story_page.py): where each exchange's summary stands in the prompt (compaction.story),
See summary in a message's ⋯ menu, and the Story so far page; editing one (kept, marked as yours), writing one
again."""

import asyncio

from nicegui import ui
from nicegui.testing import user_simulation
from test_chat import choose
from test_compaction import long_chat, turn_on
from test_memory import make_chat

from rpapp.compaction import Summaries, Summary, exchanges, story
from rpapp.ui.app import build_root


# --- where each one stands -------------------------------------------------------------------------------

def test_where_each_summary_stands():
    c = long_chat(9)  # 19 messages: the greeting, then 9 exchanges; the last 4 messages in full
    found = exchanges(c.messages)
    summaries = Summaries(id=c.id)
    for e in found[:7]:
        summaries.items[e.fingerprint] = Summary(text=f'S{e.start}', messages=list(e.ids))
    summaries.items['old'] = Summary(text='Before the edit.', messages=list(found[7].ids))  # (its text changed)
    # The next prompt: the chat from message 4, in short up to message 11; summaries wanted from message 2 (that
    # one is written, but sent only once those after it, up to message 4, are: here, they are, so it waits... for
    # the next prompt)
    items = story(c.messages, summaries, enabled=True, keep_full=4, left_out=3, full_from=11, wanted_from=1)
    assert [i.status for i in items] == ['left_out', 'waiting', 'sent', 'sent', 'sent', 'sent', 'batch', 'to_write',
                                         'recent', 'recent']
    assert items[2].summary.text == 'S3' and items[7].summary is None
    assert items[7].outdated.text == 'Before the edit.'
    assert [i.status for i in story(c.messages, summaries, enabled=False, keep_full=4)] == ['off'] * 10


# --- in the app ---------------------------------------------------------------------------------------------

def a_chat(tmp_path, *, pairs=3):
    """Seraphina and Mira: the greeting and `pairs` exchanges, compaction on (the last 2 messages in full, a batch
    of 1), and the summaries of the older exchanges written."""
    conversations, conversation = make_chat(tmp_path, context=4_000)
    for i in range(pairs):
        conversation.add('user', f'Mira asks question {i + 1}.')
        conversation.add('assistant', f'Seraphina answers {i + 1}.')
    conversations.save(conversation)
    turn_on(tmp_path, keep_full=2, batch=1)
    found = exchanges(conversation.messages)
    summaries = conversations.summaries.get(conversation.id)
    for e in found[:-1]:  # (all but the last: among the last 2 messages)
        summaries.items[e.fingerprint] = Summary(text=f'Summary of {e.start + 1}.', messages=list(e.ids))
    conversations.summaries.save(summaries)
    return conversations, conversation, found


async def test_see_summary_edit_and_write_again(tmp_path, fake_model):
    conversations, conversation, found = a_chat(tmp_path)
    fake_model.summaries = ['Mira asks; Seraphina answers, again.']
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        second = conversation.messages[2]  # (Seraphina's first answer: in the exchange of messages 2–3)
        with user.scope(marker=f'message-{second.id}'):
            choose(user, 'menu-summary')
        await user.should_see(marker='summary-dialog')
        with user.scope(marker='summary-dialog'):
            await user.should_see('Messages 2–3')
            await user.should_see('Summary of 2.')
            await user.should_see('In the prompt, in place of its messages.')
            await user.should_see('Its 2 messages')

            user.find(marker='summary-edit').click()
            await user.should_see(marker='summary-editor')
            user.find(marker='summary-editor').elements.pop().set_value('Mira asks Eri; Seraphina answers.')
            user.find(marker='summary-save').click()
            await user.should_see('Mira asks Eri; Seraphina answers.')
            await user.should_see('Edited by you')
        mine = conversations.summaries.get(conversation.id).items[found[1].fingerprint]
        assert (mine.text, mine.edited) == ('Mira asks Eri; Seraphina answers.', True)

        with user.scope(marker='summary-dialog'):
            user.find(marker='summary-write').click()
        await user.should_see(marker='confirm-dialog')  # (yours would be replaced)
        with user.scope(marker='confirm-dialog'):
            user.find(kind=ui.button, content='Write again').click()
        with user.scope(marker='summary-dialog'):
            await user.should_see('Mira asks; Seraphina answers, again.')
            await user.should_not_see('Edited by you')
        again = conversations.summaries.get(conversation.id).items[found[1].fingerprint]
        assert (again.text, again.edited) == ('Mira asks; Seraphina answers, again.', False)
        [call] = fake_model.summary_calls
        assert call[1].content.endswith('Mira (day 1): Mira asks question 1.\n\nNarrator (day 1): Seraphina answers 1.')
        assert '- On day 1: Summary of 1.' in call[1].content  # (with the one before, for context: its label too)

        # The last messages always go in full.
        last = conversation.messages[-1]
        user.find(marker='summary-close').click()
        await user.should_not_see(marker='summary-dialog')
        with user.scope(marker=f'message-{last.id}'):
            choose(user, 'menu-summary')
        with user.scope(marker='summary-dialog'):
            await user.should_see('Among the last 2 messages, which always go in full.')


async def test_story_so_far(tmp_path, fake_model):
    conversations, conversation, found = a_chat(tmp_path)
    summaries = conversations.summaries.get(conversation.id)
    del summaries.items[found[2].fingerprint]  # (messages 4–5: not written yet)
    summaries.problem = 'Rate limited.'
    conversations.summaries.save(summaries)
    fake_model.summaries = ['Mira asks the second question; Seraphina answers it.']
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}/story')  # (not the chat: it'd write it at once)
        await user.should_see('Story so far')
        await user.should_see('The last summary couldn\'t be written: Rate limited.')
        cards = [m for e in user.client.layout.descendants() for m in e._markers if m.startswith('summary-')
                 and m[8:].isdigit()]
        assert cards == ['summary-1', 'summary-2', 'summary-4']
        with user.scope(marker='summary-1'):
            await user.should_see('Summary of 1.')
            await user.should_see('In the prompt, in place of its messages.')
            await user.should_see('Seraphina: *Seraphina kneels beside Mira.*')  # (the start of its first message)
        with user.scope(marker='summary-4'):
            await user.should_see('Not written yet. The last try failed: Rate limited.')
            user.find(marker='summary-write').click()  # (Write now)
        await user.should_see('Mira asks the second question; Seraphina answers it.')
        await user.should_not_see(marker='story-problem')  # (written: the problem's gone)
        await user.should_see('Then the last 2 messages, in full (Settings › Compaction).')

        # Written in the background meanwhile: the page shows it.
        summaries = conversations.summaries.get(conversation.id)
        summaries.items[found[0].fingerprint] = Summary(text='Seraphina tends to Mira, worried.',
                                                        messages=list(found[0].ids))
        conversations.summaries.save(summaries)
        await user.should_see('Seraphina tends to Mira, worried.', retries=50)

        # From the chat's menu, and a message's.
        await user.open(f'/conversations/{conversation.id}')
        user.find(marker='bar-menu').click()
        await user.should_see('Story so far')


async def test_written_again_drawn_once(tmp_path, fake_model, monkeypatch):
    """Write again draws the page again once: the page's timer, which draws it again for summaries written in the
    background, has seen that change. (Each time it's drawn, the browser keeps your place: theme.HEAD.)"""
    from rpapp.ui import story_page
    conversations, conversation, found = a_chat(tmp_path)
    fake_model.summaries = ['Seraphina answers again, written again.']
    drawn = []
    body = story_page.StoryPage._body
    monkeypatch.setattr(story_page.StoryPage, '_body', lambda self, redraw: (drawn.append(1), body(self, redraw)))
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}/story')
        await user.should_see('Summary of 1.')
        assert len(drawn) == 1
        with user.scope(marker='summary-2'):
            user.find(marker='summary-write').click()
        await user.should_see('Seraphina answers again, written again.')
        assert len(drawn) == 2
        timer = next(e for e in user.client.layout.descendants()  # (the page's, not the update notice's)
                     if isinstance(e, ui.timer) and e.callback.__qualname__.startswith('StoryPage.'))
        timer.callback()  # (its turn: nothing new)
        await asyncio.sleep(0.2)  # (a redraw would be done: NiceGUI's refresh runs as the loop's next task)
        assert len(drawn) == 2

        summaries = conversations.summaries.get(conversation.id)  # (one written in the background: drawn)
        summaries.items[found[0].fingerprint] = Summary(text='Seraphina tends to Mira.', messages=list(found[0].ids))
        conversations.summaries.save(summaries)
        timer.callback()
        await user.should_see('Seraphina tends to Mira.')
        assert len(drawn) == 3


async def test_prompt_and_thinking(tmp_path, fake_model):
    """Each summary's last request (compaction.SummaryRequest), from its card: the prompt sent (the instructions,
    the exchange with the summaries before it), the model's thinking, its answer as it came; each to copy. A try
    that failed: why. Gone with its exchange; copied with a fork; deleted with the chat."""
    from rpapp.connections import Reply
    conversations, conversation, found = a_chat(tmp_path)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}/story')
        await user.should_see('Summary of 1.')
        assert not any('summary-request' in e._markers for e in user.client.layout.descendants())  # (none kept)

        fake_model.summaries = [Reply(text='Summary: Mira asks again; Seraphina answers.',
                                      reasoning='Mira asks; Seraphina answers. Short.', finish_reason='stop')]
        with user.scope(marker='summary-2'):
            user.find(marker='summary-write').click()
        await user.should_see('Mira asks again; Seraphina answers.')
        with user.scope(marker='summary-2'):
            user.find(marker='summary-request').click()
        await user.should_see(marker='request-dialog')
        with user.scope(marker='request-dialog'):
            await user.should_see(marker='request-system')
            await user.should_see('Each message starts with its sender: Mira or Narrator.')
            await user.should_see(marker='request-user')
            await user.should_see('What happened just before, already summarized')  # (the summary before it)
            await user.should_see('Mira (day 1): Mira asks question 1.')
            await user.should_see('Mira asks; Seraphina answers. Short.')  # (its thinking)
            await user.should_see('Summary: Mira asks again; Seraphina answers.')  # (its answer, as it came)
            await user.should_see(marker='request-thinking-copy')
            await user.should_see('Fake')  # (the connection)
            user.find(marker='request-close').click()

        fake_model.summary_error = 'Rate limited.'  # (a try that failed: why, from the card still)
        with user.scope(marker='summary-1'):
            user.find(marker='summary-write').click()
        await user.should_see('Not written: Rate limited.')
        with user.scope(marker='summary-1'):
            user.find(marker='summary-request').click()
        with user.scope(marker='request-dialog'):
            await user.should_see('No summary: Rate limited.')
            await user.should_see(marker='request-no-thinking')
            await user.should_see(marker='request-no-answer')

    requests = conversations.summary_requests
    assert requests.ids(conversation.id) == sorted([found[0].fingerprint + '-0', found[1].fingerprint + '-0'])
    fork = conversations.fork(conversation.id, conversation.messages[-1].id)
    assert requests.ids(fork.id) == requests.ids(conversation.id)
    conversations.delete(fork.id)
    assert requests.ids(fork.id) == [] and not (requests.folder / fork.id).exists()


def test_redraws_keep_the_place():
    """A part of a page drawn again stays where you're reading (theme.HEAD's script, on every page): while an update
    takes elements out, the page keeps its height and the browser's scroll anchoring is off, then both are let go."""
    from rpapp.ui.theme import HEAD
    script = HEAD[HEAD.index('<script>') + len('<script>'):HEAD.index('</script>')]
    start = script.index('stays where you are')
    keep = script[start:script.index('})();', start)]
    for piece in ("socket.onAny(", "event === 'update'", "includes(null)", "root.scrollHeight", "minHeight",
                  "overflowAnchor = 'none'", "clearTimeout(timer)", "setTimeout(letGo, 500)"):
        assert piece in keep, piece
    # A page that opens at a place (tree_view.py): put there as it's drawn (a MutationObserver, as NiceGUI adds
    # the page), at the row noted as it was opened; NiceGUI's scroll to the top of a new page undone
    for piece in ("closest('[data-key]')", "sessionStorage.setItem('rp-row'", "page.dataset.placeItem",
                  "'data-group'", "noted.key === item ? noted.top", "new MutationObserver(",
                  "'[data-place-item], [data-place-group]'", "page.rpPlaced", "letGo();",
                  "if (window.scrollY === 0) window.scrollTo(0, y);"):
        assert piece in keep, piece


async def test_without_compaction(tmp_path, fake_model):
    conversations, conversation = make_chat(tmp_path, context=4_000)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        user.find(marker='bar-menu').click()
        await user.should_not_see('Story so far')
        greeting = conversation.messages[0]
        with user.scope(marker=f'message-{greeting.id}'):
            user.find(marker='actions').click()
        await user.should_see(marker='menu-copy')
        await user.should_not_see(marker='menu-summary')  # (off, and no summaries)

        await user.open(f'/conversations/{conversation.id}/story')
        await user.should_see('Compaction is off: the messages go in full.')
        await user.should_see('No summaries in this chat.')
