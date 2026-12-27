"""Summaries in pieces (compaction.pieces()): an exchange split at the AI's headers, each piece summarized on its own,
and said in the prompt under the app's label: the day, and the time and the place its header gave."""
from nicegui.testing import user_simulation
from test_compaction import turn_on, written
from test_memory import make_chat, send

from rpapp.compaction import Summaries, Summary, SummaryPart, exchanges, label, pieces
from rpapp.connections import Reply
from rpapp.conversations import ChatMessage
from rpapp.ui.app import build_root

REPLY = '''[Day 10, 2:59 PM, Wednesday, September 24th, 1325][Weather: Clear, cold, bright]
[Location: Academy Precantatio — Council Chamber Corridor]

*Neryssa's ears stayed flat.* "Fresh air. Fine."

*Zephyr vanished around the arch.*

[Day 10, 3:06 PM, Wednesday, September 24th, 1325][Weather: Clear, cold, bright]
[Location: Academy Precantatio — Veiled Gardens, Eastern Path]

*Neryssa walked half a step behind the whole way.*'''


def chat(*texts: tuple[str, str]) -> list[ChatMessage]:
    return [ChatMessage(role=role, content=text) for role, text in texts]


def test_split_at_the_headers():
    """Your message and the reply up to its second header: the first piece, named by the first header; then a
    piece from each header. The headers' lines left out (the label says them)."""
    messages = chat(('assistant', '[Day 10, 9:00 AM][Location: Dorm]\nMorning.'),
                    ('user', 'I\'m fine. I just need some fresh air.'), ('assistant', REPLY))
    first, second = pieces(messages, exchanges(messages)[1], 'Chiw')
    assert first.label == 'On day 10 at 2:59 PM (Academy Precantatio — Council Chamber Corridor):'
    assert first.lines == ('Chiw (day 10): I\'m fine. I just need some fresh air.',
                           ('Narrator (day 10): *Neryssa\'s ears stayed flat.* "Fresh air. Fine."\n\n*Zephyr vanished '
                            'around the arch.*'))
    assert second.label == 'On day 10 at 3:06 PM (Academy Precantatio — Veiled Gardens, Eastern Path):'
    assert second.lines == ('Narrator (day 10): *Neryssa walked half a step behind the whole way.*',)
    [greeting] = pieces(messages, exchanges(messages)[0])  # (a header first: it names its piece)
    assert (greeting.label, greeting.lines) == ('On day 10 at 9:00 AM (Dorm):', ('Narrator (day 10): Morning.',))


def test_what_a_header_gives():
    def only(text: str, before: str = 'Day 3\nBefore.'):
        messages = chat(('assistant', before), ('user', 'Go on.'), ('assistant', text))
        return pieces(messages, exchanges(messages)[1], 'Mira')

    [piece] = only('No header here.')  # (none: the day alone, from the day count)
    assert (piece.label, piece.lines) == ('On day 3:', ('Mira (day 3): Go on.', 'Narrator (day 3): No header here.'))
    [piece] = only('Day 4 — The market\nShe haggles.')  # (neither time nor place: the header stays in the text)
    assert piece.label == 'On day 4:' and piece.lines[1] == 'Narrator (day 4): Day 4 — The market\nShe haggles.'
    [piece] = only('**Day 4, 14:05** — Place: the old mill.\nWheels turn.')
    assert piece.label == 'On day 4 at 14:05 (the old mill):' and piece.lines[1] == 'Narrator (day 4): Wheels turn.'
    [piece] = only('[Day 4 | 9.30 am]\nRain.')
    assert piece.label == 'On day 4 at 9:30 AM:'
    first, second = only('[Day 2, 8:00 PM]\nAn old header.\n[Day 3, 9:15 PM][Location: Inn]\nLate.')
    assert first.label == 'On day 3 at 8:00 PM:'  # (an earlier day doesn't move the count: days.py)
    assert second.label == 'On day 3 at 9:15 PM (Inn):'
    first, second = only('[Day 3, 11:50 PM][Location: Inn]\nMidnight nears.\n[Day 4, 12:10 AM][Location: Inn]\nA '
                         'new day.')
    assert (first.day, second.day, second.lines) == (3, 4, ('Narrator (day 4): A new day.',))
    assert label(5) == 'On day 5:' and label(5, place='Here') == 'On day 5 (Here):'


def test_a_header_after_the_ais_words():
    """A header names what's before it only when that's your message alone. A reply that ends with one: nothing
    after it, nothing of it (and the reply's start keeps its own header). A reply that forgot to open with one: its
    start keeps the day alone, not the time of a header written after it."""
    def split(text: str):
        messages = chat(('assistant', '[Day 10, 2:00 PM][Location: Hall]\nEarlier.'), ('user', 'Go on.'),
                        ('assistant', text))
        return [(p.label, p.lines) for p in pieces(messages, exchanges(messages)[1], 'Mira')]

    trailing = '\n\n[Day 10, 3:06 PM][Location: Gardens]\n'
    assert split('[Day 10, 2:59 PM][Location: Corridor]\nShe nods.' + trailing) == [
        ('On day 10 at 2:59 PM (Corridor):', ('Mira (day 10): Go on.', 'Narrator (day 10): She nods.'))]
    assert split('She nods.' + trailing) == [('On day 10:', ('Mira (day 10): Go on.', 'Narrator (day 10): She nods.'))]
    assert split('She nods.' + trailing + 'They walk.') == [
        ('On day 10:', ('Mira (day 10): Go on.', 'Narrator (day 10): She nods.')),
        ('On day 10 at 3:06 PM (Gardens):', ('Narrator (day 10): They walk.',))]
    messages = chat(('assistant', '[Day 10, 3:06 PM]'), ('user', 'Hi.'), ('assistant', 'Hello.'))  # (the greeting:
    assert pieces(messages, exchanges(messages)[0])[0].label == 'On day 10 at 3:06 PM:'  # only a header, one piece)


def test_in_the_prompt_and_from_before():
    """Each part under its label; one written before parts, under the label of its exchange's first piece."""
    messages = chat(('assistant', '[Day 1, 7:00 AM][Location: Camp]\nDawn.'), ('user', 'Hi.'), ('assistant', REPLY))
    greeting, exchange = exchanges(messages)
    parts = [SummaryPart(day=10, time='2:59 PM', place='Corridor', text='Neryssa agrees.'),
             SummaryPart(day=10, time='3:06 PM', text='They reach the gardens.')]
    summary = Summary.of(parts)
    assert summary.text == 'Neryssa agrees.\n\nThey reach the gardens.'
    assert summary.shown() == 'On day 10 at 2:59 PM (Corridor):\nNeryssa agrees.\n\nOn day 10 at 3:06 PM:\nThey ' \
                              'reach the gardens.'
    summaries = Summaries(id='c', items={greeting.fingerprint: Summary(text='Camp wakes.'),
                                         exchange.fingerprint: summary})
    texts = summaries.texts(messages)
    assert texts[greeting.fingerprint] == 'On day 1 at 7:00 AM (Camp):\nCamp wakes.'
    assert texts[exchange.fingerprint] == summary.shown()
    assert summaries.texts()[greeting.fingerprint] == 'Camp wakes.'  # (without the chat: no label for it)


async def test_written_in_pieces(tmp_path, fake_model):
    """End to end: a request for each piece (the summaries before it, under their labels, for context); the prompt
    has each part under its label; the Story page shows them, each to edit (its label stays)."""
    conversations, conversation = make_chat(tmp_path, context=6_000)
    turn_on(tmp_path, keep_full=2, batch=1)
    fake_model.replies = [Reply(text=REPLY), Reply(text='[Day 10, 3:20 PM][Location: Veiled Gardens]\nQuiet.')]
    fake_model.summaries = ['Seraphina tends to Mira.', 'Mira asks for air; Neryssa agrees.',
                            'They reach the gardens.']
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/conversations/{conversation.id}')
        await send(user, 'I need some fresh air.')
        await send(user, 'Thanks.')
        summaries = await written(conversations, conversation.id, 2)
        messages = conversations.load(conversation.id).messages
        exchange = exchanges(messages)[1]
        summary = summaries.items[exchange.fingerprint]
        assert [(p.day, p.time, p.place, p.text) for p in summary.parts] == [
            (10, '2:59 PM', 'Academy Precantatio — Council Chamber Corridor', 'Mira asks for air; Neryssa agrees.'),
            (10, '3:06 PM', 'Academy Precantatio — Veiled Gardens, Eastern Path', 'They reach the gardens.')]
        first, second = fake_model.summary_calls[1:3]
        assert first[1].content.endswith('The exchange to summarize:\n\nMira (day 1): I need some fresh air.\n\n'
                                         'Narrator (day 10): *Neryssa\'s ears stayed flat.* "Fresh air. Fine."\n\n'
                                         '*Zephyr vanished around the arch.*')
        assert '- On day 10 at 2:59 PM (Academy Precantatio — Council Chamber Corridor): Mira asks for air; Neryssa ' \
               'agrees.' in second[1].content  # (the part before it, for context)
        assert '[Day 10' not in first[1].content + second[1].content  # (the headers: in the labels)

        await send(user, 'Let\'s sit.')
        sent = fake_model.calls[-1]
        story = next(m.content for m in sent if 'The story so far' in m.content)
        assert 'On day 10 at 2:59 PM (Academy Precantatio — Council Chamber Corridor):\nMira asks for air; Neryssa ' \
               'agrees.\n\nOn day 10 at 3:06 PM (Academy Precantatio — Veiled Gardens, Eastern Path):\nThey reach ' \
               'the gardens.' in story

        await user.open(f'/conversations/{conversation.id}/story')
        await user.should_see('On day 10 at 3:06 PM (Academy Precantatio — Veiled Gardens, Eastern Path):')
        with user.scope(marker='summary-2'), user.scope(marker='summary-part-1'):
            user.find(marker='summary-edit').click()
        await user.should_see(marker='summary-editor')
        user.find(marker='summary-editor').type(' Neryssa sits on a bench.')
        user.find(marker='summary-save').click()
        await user.should_not_see(marker='summary-editor')
        edited = conversations.summaries.get(conversation.id).items[exchange.fingerprint]
        assert edited.edited and [p.text for p in edited.parts] == [
            'Mira asks for air; Neryssa agrees.', 'They reach the gardens. Neryssa sits on a bench.']
        assert edited.parts[1].label == summary.parts[1].label
        keys = conversations.summary_requests.ids(conversation.id)
        assert f'{exchange.fingerprint}-0' in keys and f'{exchange.fingerprint}-1' in keys  # (each its request)
