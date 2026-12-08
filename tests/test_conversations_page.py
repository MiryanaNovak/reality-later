"""The Conversations page: grouped by character or by persona (kept for the device), and its search."""
import asyncio

from nicegui import ui
from test_conversations import (in_order, open_groups, picture_in, png, setup,  # noqa: F401  (the fixture)
                                started)

from rpapp.characters import new_character
from rpapp.personas import new_persona
from rpapp.ui.list_view import NO_BUBBLE


def one(user, marker):
    """The element with this marker, shown or not."""
    [element] = [e for e in user.client.layout.descendants() if marker in e._markers]
    return element


async def typed(search, text: str) -> None:
    search.set_value(text)
    await asyncio.sleep(0.05)  # (the list is redrawn in the background)


def cast(conversations, characters, personas):
    """Seraphina (with a picture) and Kestrel; Mira and Wren. Seraphina's chats are the most recent ones."""
    seraphina, kestrel = new_character('Seraphina'), new_character('Kestrel')
    seraphina.image = characters.images.add(png())
    mira, wren = new_persona('Mira'), new_persona('Wren')
    for profile, store in ((seraphina, characters), (kestrel, characters), (mira, personas), (wren, personas)):
        store.save(profile)
    chats = {
        'k-mira': started(conversations, kestrel, mira, hours=1),
        's-wren': started(conversations, seraphina, wren, hours=2),
        's-mira': started(conversations, seraphina, mira, hours=3),
    }
    return (seraphina, kestrel), (mira, wren), chats


async def test_by_character_or_by_persona(setup, monkeypatch):  # noqa: F811
    user, conversations, characters, personas = setup
    (seraphina, kestrel), (mira, wren), chats = cast(conversations, characters, personas)
    import rpapp.ui.opened as opened
    scripts = []
    monkeypatch.setattr(opened.ui, 'run_javascript', lambda code, **_: scripts.append(code))

    await user.open('/conversations')
    await user.should_see(marker='conversations-by')
    assert one(user, 'conversations-by').value == 'character'  # (as before, by default)
    assert in_order(user, ui.expansion, 'group-') == [f'group-{seraphina.id}', f'group-{kestrel.id}']
    open_groups(user, seraphina.id)
    with user.scope(marker=f'row-{chats["s-wren"].id}'):
        await user.should_see('As Wren.')
        await user.should_see('WR')  # (Wren's initials: no picture)

    one(user, 'conversations-by').set_value('persona')
    await user.should_see(marker=f'group-{wren.id}')
    assert in_order(user, ui.expansion, 'group-') == [f'group-{mira.id}', f'group-{wren.id}']  # (latest first)
    with user.scope(marker=f'group-{mira.id}'):
        await user.should_see('Mira')
        await user.should_see('2 conversations')
    open_groups(user, mira.id, wren.id)
    assert in_order(user, ui.item, 'row-') == [f'row-{chats["s-mira"].id}', f'row-{chats["k-mira"].id}',
                                               f'row-{chats["s-wren"].id}']
    with user.scope(marker=f'row-{chats["s-mira"].id}'):
        await user.should_see('With Seraphina.')
    image = picture_in(user, f'row-{chats["s-mira"].id}')
    assert image.props['src'] == f'/media/characters/{seraphina.image}'  # (the character's picture)
    with user.scope(marker=f'row-{chats["k-mira"].id}'):
        await user.should_see('With Kestrel.')
        await user.should_see('KE')

    assert any('document.cookie = "rp_conversations_by=persona; path=/;' in code for code in scripts)  # (the device)

    user.find(marker=f'row-{chats["s-wren"].id}').click()  # (kept on this tab: to a chat and back)
    await user.should_see(marker='chat-input')
    user.find(marker='bar-back').click()
    await user.should_see(marker=f'group-{wren.id}')
    assert one(user, 'conversations-by').value == 'persona'


async def test_the_device_keeps_it(setup):  # noqa: F811
    user, conversations, characters, personas = setup
    (seraphina, _), (mira, wren), chats = cast(conversations, characters, personas)
    user.http_client.cookies.set('rp_conversations_by', 'persona')
    await user.open('/conversations')
    await user.should_see(marker=f'group-{mira.id}')
    assert one(user, 'conversations-by').value == 'persona'
    user.http_client.cookies.set('rp_conversations_by', 'nonsense')
    await user.open('/conversations')
    await user.should_see(marker=f'group-{seraphina.id}')  # (anything else: by character)


async def test_the_group_to_open(setup):  # noqa: F811
    """From a chat, back: its character's group, or its persona's, as they're grouped, open; the page opens
    where that conversation is (theme.py, from the tree's data-place-item and data-place-group: its row where
    it was on the screen as you opened it), as it opens: the tree's own element, not redrawn with the list (after
    a delete), or grouped otherwise. Nothing highlighted."""
    user, conversations, characters, personas = setup
    (seraphina, kestrel), (mira, wren), chats = cast(conversations, characters, personas)
    chat = chats['k-mira']

    def page():
        [element] = [e for e in user.client.layout.descendants() if 'data-place-item' in e.props]
        return element

    await user.open(f'/conversations/{chat.id}')
    await user.should_see(marker='chat-input')
    user.find(marker='bar-back').click()
    await user.should_see(marker=f'group-{kestrel.id}')
    assert one(user, f'group-{kestrel.id}').value is True and 'tree-focus' not in one(user, f'group-{kestrel.id}').classes
    assert one(user, f'group-{seraphina.id}').value is False
    assert one(user, f'row-{chat.id}').props['data-key'] == chat.id  # (what theme.py looks for)
    placing = page()
    assert (placing.props['data-place-group'], placing.props['data-place-item']) == (kestrel.id, chat.id)

    open_groups(user, seraphina.id)  # deleting another one: the page redrawn, where you are
    with user.scope(marker=f'row-{chats["s-mira"].id}'):
        user.find(marker='actions').click()  # (its ⋮: the menu, built as it opens)
        user.find(marker='menu-delete').click()
    await user.should_see(marker='confirm-dialog')
    with user.scope(marker='confirm-dialog'):
        user.find(kind=ui.button, content='Delete').click()
    await user.should_not_see(marker=f'row-{chats["s-mira"].id}')
    assert page() is placing

    one(user, 'conversations-by').set_value('persona')
    await user.should_see(marker=f'group-{mira.id}')
    assert one(user, f'group-{mira.id}').value is True and 'tree-focus' not in one(user, f'group-{mira.id}').classes
    assert one(user, f'group-{wren.id}').value is False
    assert page() is placing

    user.http_client.cookies.set('rp_conversations_by', 'persona')
    await user.open(f'/conversations?character={kestrel.id}')  # (a character's link, grouped by persona)
    await user.should_see(marker=f'group-{mira.id}')
    assert one(user, f'group-{mira.id}').value is False


async def test_missing_profiles_by_persona(setup):  # noqa: F811
    user, conversations, characters, personas = setup
    (seraphina, _), (mira, wren), chats = cast(conversations, characters, personas)
    characters.delete(seraphina.id)
    personas.delete(wren.id)
    user.http_client.cookies.set('rp_conversations_by', 'persona')
    await user.open(f'/conversations?persona={wren.id}')
    with user.scope(marker=f'group-{wren.id}'):
        await user.should_see('Wren')
        await user.should_see('This persona was deleted')
        await user.should_see('Character "Seraphina" is missing')


async def test_search(setup):  # noqa: F811
    user, conversations, characters, personas = setup
    (seraphina, kestrel), (mira, wren), chats = cast(conversations, characters, personas)
    await user.open('/conversations')
    assert not one(user, 'conversation-search').visible  # (from 8 conversations on, as on the Characters page)

    for hours in range(4, 9):
        started(conversations, kestrel, wren, hours=hours)
    conversations.rename(chats['s-mira'].id, 'The storm at the ford')
    await user.open('/conversations')
    search = one(user, 'conversation-search')
    assert search.visible
    one(user, f'group-{kestrel.id}').set_value(True)  # (opened by hand: kept once the search is emptied)

    await typed(search, 'storm')  # (its title)
    await user.should_see('The storm at the ford')
    assert in_order(user, ui.item, 'row-') == [f'row-{chats["s-mira"].id}']
    assert in_order(user, ui.expansion, 'group-') == [f'group-{seraphina.id}']
    assert one(user, f'group-{seraphina.id}').value is True  # (open, to see it)
    with user.scope(marker=f'group-{seraphina.id}'):
        await user.should_see('1 of 2 conversations')

    await typed(search, 'MIRA')  # (its persona, whatever the case)
    await user.should_see(marker=f'group-{kestrel.id}')
    assert in_order(user, ui.item, 'row-') == [f'row-{chats["k-mira"].id}', f'row-{chats["s-mira"].id}']

    one(user, 'conversations-by').set_value('persona')  # (the search stays, by persona)
    await user.should_see(marker=f'group-{mira.id}')
    assert in_order(user, ui.expansion, 'group-') == [f'group-{mira.id}']
    with user.scope(marker=f'group-{mira.id}'):
        await user.should_see('2 conversations, last updated')  # (all of the group's: as it is)

    await typed(search, 'kestrel')  # (its character)
    await user.should_see(marker=f'group-{wren.id}')
    with user.scope(marker=f'group-{wren.id}'):
        await user.should_see('5 of 6 conversations')

    await typed(search, 'nobody')
    await user.should_see('Nothing matches “nobody”')

    one(user, 'conversations-by').set_value('character')
    await typed(search, '')  # (emptied: the groups as they were)
    await user.should_see(marker=f'group-{seraphina.id}')
    assert one(user, f'group-{kestrel.id}').value is True and one(user, f'group-{seraphina.id}').value is False


def pictures(user, marker) -> list:
    """The pictures that are links (thumb-link) inside the element with this marker, in page order."""
    return [e for e in one(user, marker).descendants() if 'thumb-link' in e._markers]


async def test_pictures_open_their_pages(setup, monkeypatch):  # noqa: F811
    """A picture opens its owner's page, and only that: its group doesn't fold open (its own click stops at it,
    in the browser: list_view.thumb_link). Their back arrow comes back here as it was: the groups open, still
    open (kept for the tab, and the device: opened.py); the others, still folded."""
    import rpapp.ui.opened as opened
    scripts = []
    monkeypatch.setattr(opened.ui, 'run_javascript', lambda code, **_: scripts.append(code))
    user, conversations, characters, personas = setup
    (seraphina, kestrel), (mira, wren), chats = cast(conversations, characters, personas)
    await user.open('/conversations')
    await user.should_see(marker=f'group-{kestrel.id}')
    picture = [e for e in one(user, f'group-{kestrel.id}').descendants() if 'group-picture' in e._markers][0]
    assert ('click.stop', NO_BUBBLE) in {(lis.type, lis.js_handler) for lis in picture._event_listeners.values()}

    with user.scope(marker=f'group-{kestrel.id}'):
        user.find(marker='group-picture').click()  # (a group's: the character's)
    await user.should_see(marker='character-identity')
    assert one(user, 'character-title').text == 'Kestrel'
    user.find(marker='bar-back').click()  # (back: here, as it was)
    await user.should_see(marker=f'group-{kestrel.id}')
    assert one(user, f'group-{kestrel.id}').value is False and one(user, f'group-{seraphina.id}').value is False

    one(user, f'group-{seraphina.id}').set_value(True)  # (opened: kept, going to a page and back)
    assert any(f'rp_conversation_groups={seraphina.id}' in code for code in scripts)  # (and for the device)
    with user.scope(marker=f'row-{chats["s-wren"].id}'):
        user.find(marker='thumb-link').click()  # (a conversation's: its persona's)
    await user.should_see('Persona. Changes save automatically.')
    assert one(user, 'page-title').text == 'Wren'
    user.find(marker='bar-back').click()
    await user.should_see(marker=f'group-{seraphina.id}')
    assert one(user, f'group-{seraphina.id}').value is True and one(user, f'group-{kestrel.id}').value is False

    one(user, 'conversations-by').set_value('persona')  # (grouped by persona: the other way round)
    await user.should_see(marker=f'group-{mira.id}')
    with user.scope(marker=f'group-{mira.id}'):
        user.find(marker='group-picture').click()
    await user.should_see('Persona. Changes save automatically.')
    assert one(user, 'page-title').text == 'Mira'
    user.find(marker='bar-back').click()
    await user.should_see(marker=f'group-{mira.id}')
    assert one(user, f'group-{mira.id}').value is False

    open_groups(user, mira.id)
    with user.scope(marker=f'row-{chats["k-mira"].id}'):
        user.find(marker='thumb-link').click()
    await user.should_see(marker='character-identity')
    user.find(marker='edit-character').click()  # (through their editor: still back here)
    await user.should_see(marker='part-summary')
    user.find(marker='bar-back').click()
    await user.should_see(marker='character-identity')
    user.find(marker='bar-back').click()
    await user.should_see(marker=f'group-{mira.id}')
    assert one(user, f'group-{mira.id}').value is True  # (open, as left)


async def test_the_device_keeps_the_groups_open(setup):  # noqa: F811
    user, conversations, characters, personas = setup
    (seraphina, kestrel), _, _ = cast(conversations, characters, personas)
    user.http_client.cookies.set('rp_conversation_groups', kestrel.id)
    await user.open('/conversations')
    await user.should_see(marker=f'group-{kestrel.id}')
    assert one(user, f'group-{kestrel.id}').value is True and one(user, f'group-{seraphina.id}').value is False


async def test_only_here(setup):  # noqa: F811
    """A character's own page lists their conversations the same way, its pictures not linked; and ?back= only
    takes the Conversations page."""
    user, conversations, characters, personas = setup
    (seraphina, _), (mira, _), chats = cast(conversations, characters, personas)
    await user.open(f'/characters/{seraphina.id}')
    await user.should_see(marker=f'row-{chats["s-mira"].id}')
    assert pictures(user, f'row-{chats["s-mira"].id}') == []
    for back in ('https://example.com', '//example.com', '/settings', '/conversations?character=x/../..'):
        await user.open(f'/personas/{mira.id}?back={back}')
        await user.should_see('Persona. Changes save automatically.')
        user.find(marker='bar-back').click()
        await user.should_see(marker=f'row-{mira.id}')  # (the personas, as without it)


async def test_closed_groups_built_as_they_open(setup):  # noqa: F811
    """A closed group's rows are built only as it first opens; each row's ⋮ menu only as it opens (tree_view.py)."""
    user, conversations, characters, personas = setup
    (seraphina, kestrel), _, chats = cast(conversations, characters, personas)

    def rows() -> set[str]:
        return {m for e in user.client.layout.descendants() for m in e._markers if m.startswith('row-')}

    await user.open('/conversations')
    await user.should_see(marker=f'group-{kestrel.id}')
    assert rows() == set()
    with user.scope(marker=f'group-{seraphina.id}'):
        await user.should_see('2 conversations')  # (the header says what it holds)
    open_groups(user, seraphina.id)
    assert rows() == {f'row-{chats["s-mira"].id}', f'row-{chats["s-wren"].id}'}
    one(user, f'group-{seraphina.id}').set_value(False)
    open_groups(user, seraphina.id)  # closed and opened again: the same rows, not built twice
    assert len([e for e in one(user, f'group-{seraphina.id}').descendants() if isinstance(e, ui.item)
                and f'row-{chats["s-mira"].id}' in e._markers]) == 1

    assert not any(isinstance(e, (ui.menu, ui.menu_item)) for e in user.client.layout.descendants())
    with user.scope(marker=f'row-{chats["s-mira"].id}'):
        user.find(marker='actions').click()
        await user.should_see(marker='menu-rename')
        await user.should_see(marker='menu-delete')

    # Searching opens the groups with what's found: built
    [search] = [e for e in user.client.layout.descendants() if 'conversation-search' in e._markers]
    await typed(search, 'kestrel')
    await user.should_see(marker=f'row-{chats["k-mira"].id}')
    await typed(search, '')  # as they were: Kestrel's closed, not built
    assert one(user, f'group-{kestrel.id}').value is False and f'row-{chats["k-mira"].id}' not in rows()

    # The group asked for (?character=...): open, built
    await user.open(f'/conversations?character={kestrel.id}')
    await user.should_see(marker=f'row-{chats["k-mira"].id}')
