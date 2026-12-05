"""The Characters and Personas pages' cards, built to stay quick with a few hundred of them, on phones too
(list_view.py): each picture a plain <img>, loaded as it comes near the screen; each ⋮ menu built only as it's
opened; the cards off screen left undrawn by the browser (theme.py); a closed folder's cards built only as it
first opens (folders_page.py)."""
from nicegui import ui
from nicegui.testing import user_simulation
from test_personas import png

from rpapp.characters import CharacterStore, new_character
from rpapp.folders import FolderStore
from rpapp.personas import PersonaStore, new_persona
from rpapp.ui.app import build_root
from rpapp.ui.theme import HEAD


def descendants(user, marker: str) -> list[ui.element]:
    [card] = [e for e in user.client.layout.descendants() if marker in e._markers]
    return list(card.descendants())


async def test_plain_pictures(tmp_path):
    characters = CharacterStore(tmp_path)
    sera, hale = new_character('Seraphina "Sera"'), new_character('Hale')
    sera.image = characters.images.add(png())
    hale.image = characters.images.add(png(color=(10, 90, 200)))
    for character in (sera, hale):
        characters.save(character)
    characters.images.delete(hale.image)  # (its file gone, by hand)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open('/characters')
        await user.should_see('Seraphina "Sera"')
        [picture] = [e for e in descendants(user, f'row-{sera.id}') if e.tag == 'img']
        assert 'grid-card-picture' in picture.classes
        assert picture.props == {'src': f'/media/characters/{sera.image}', 'alt': 'Seraphina "Sera"',
                                 'loading': 'lazy', 'decoding': 'async'}
        assert not any(isinstance(e, ui.image) for e in user.client.layout.descendants())  # (Quasar's: none)
        with user.scope(marker=f'row-{hale.id}'):
            await user.should_see('H')  # its initials, rather than a broken picture
        assert not any(e.tag == 'img' for e in descendants(user, f'row-{hale.id}'))

        response = await user.http_client.get(picture.props['src'])
        assert response.status_code == 200 and 'immutable' in response.headers['cache-control']


async def test_menus_built_as_they_open(tmp_path):
    personas = PersonaStore(tmp_path)
    ash, nell = new_persona('Ash'), new_persona('Nell')
    for persona in (ash, nell):
        personas.save(persona)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open('/personas')
        await user.should_see('Nell')
        assert not any(isinstance(e, (ui.menu, ui.menu_item)) for e in user.client.layout.descendants())

        with user.scope(marker=f'row-{ash.id}'):
            user.find(marker='actions').click()
            await user.should_see(marker='menu-add-to-folder')
            [menu] = [e for e in descendants(user, f'row-{ash.id}') if isinstance(e, ui.menu)]
            assert menu.value is True and 'no-parent-event' in menu.props
        assert not any(isinstance(e, ui.menu) for e in descendants(user, f'row-{nell.id}'))  # (only Ash's)

        with user.scope(marker=f'row-{ash.id}'):
            user.find(marker='actions').click()  # ⋮ again: closed
            assert menu.value is False
            user.find(marker='actions').click()  # and again: open, the same menu
            assert menu.value is True
            assert [e for e in descendants(user, f'row-{ash.id}') if isinstance(e, ui.menu)] == [menu]
            assert len([e for e in menu.descendants() if isinstance(e, ui.menu_item)]) == 4  # (built anew: not twice)

        with user.scope(marker=f'row-{ash.id}'):
            user.find(marker='menu-delete').click()  # (its items work as before)
        await user.should_see(marker='confirm-dialog')
        with user.scope(marker='confirm-dialog'):
            user.find(kind=ui.button, content='Delete').click()
        await user.should_not_see(marker=f'row-{ash.id}')
        assert not personas.exists(ash.id)

        # In a folder: its cards' menus too
        folders = FolderStore(tmp_path, 'personas', exists=personas.exists)
        noir = folders.create('Noir')
        folders.put(nell.id, noir.id)
        await user.open('/personas')
        user.find(marker=f'folder-{noir.id}').elements.pop().set_value(True)
        with user.scope(marker=f'row-{nell.id}'):
            await user.should_not_see(marker='menu-move-to-folder')
            user.find(marker='actions').click()
            await user.should_see(marker='menu-move-to-folder')


async def test_the_home_page_cards_too(tmp_path):
    """The home page's recent characters are the same cards."""
    characters = CharacterStore(tmp_path)
    sera = new_character('Seraphina')
    sera.image = characters.images.add(png())
    characters.save(sera)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open('/')
        await user.should_see(marker='recent-characters')
        assert any(e.tag == 'img' and e.props.get('loading') == 'lazy' for e in descendants(user, f'row-{sera.id}'))
        assert not any(isinstance(e, ui.menu) for e in descendants(user, f'row-{sera.id}'))


def test_cards_off_screen_left_undrawn():
    assert '.item-grid > .grid-card {{ content-visibility: auto;'.replace('{{', '{') in HEAD
    assert 'body.privacy-blur .grid-card-picture' in HEAD  # (blurred as the pictures they replace)


def cards(user) -> set[str]:
    return {m for e in user.client.layout.descendants() for m in e._markers if m.startswith('row-')}


async def test_closed_folders_built_as_they_open(tmp_path):
    characters = CharacterStore(tmp_path)
    sera, hale, wren = new_character('Seraphina'), new_character('Hale'), new_character('Wren')
    for character in (sera, hale, wren):
        characters.save(character)
    folders = FolderStore(tmp_path, 'characters', exists=characters.exists)
    fantasy, noir, empty = folders.create('Fantasy'), folders.create('Noir'), folders.create('Empty')
    folders.put(sera.id, fantasy.id)
    folders.put(hale.id, noir.id)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open('/characters')
        await user.should_see(marker=f'row-{wren.id}')  # (in no folder: there)
        assert cards(user) == {f'row-{wren.id}'}  # the closed folders' cards: not built
        with user.scope(marker=f'folder-{fantasy.id}'):
            await user.should_see('1 character')  # (their headers say what they hold)

        [expansion] = user.find(marker=f'folder-{fantasy.id}').elements
        expansion.set_value(True)  # opened: built
        assert cards(user) == {f'row-{wren.id}', f'row-{sera.id}'}
        expansion.set_value(False)
        expansion.set_value(True)  # closed and opened again: the same, not built twice
        assert len([e for e in expansion.descendants() if f'row-{sera.id}' in e._markers]) == 1

        user.find(marker=f'folder-{empty.id}').elements.pop().set_value(True)
        await user.should_see('This folder is empty: put characters in it from their ⋮ menu.')

        [search] = [e for e in user.client.layout.descendants() if 'character-search' in e._markers]  # (hidden)
        search.set_value('hale')  # the search goes through them all, closed or not
        await user.should_see(marker=f'row-{hale.id}')
        await user.should_see('In Noir')
        search.set_value('')  # drawn again: the folder left open, built at once; the closed one, not
        await user.should_see(marker=f'row-{sera.id}')
        assert cards(user) == {f'row-{wren.id}', f'row-{sera.id}'}
