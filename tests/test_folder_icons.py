"""A folder's icon (rpapp/folders.py, ui/folders_page.py): a folder in the accent color by default, or an emoji (one
offered, or any typed), or a picture of yours (framed: the square shown), or the folder again. A picture no folder
shows any more is deleted."""
import asyncio
import io
import json

import pytest
from nicegui.elements.upload_files import SmallFileUpload
from nicegui.testing import user_simulation
from PIL import Image

from rpapp.characters import CharacterStore, new_character
from rpapp.folders import PICTURE_SIZE, FolderError, FolderStore, first_symbol, folder_emoji
from rpapp.personas import PersonaStore, new_persona
from rpapp.profiles import Frame
from rpapp.ui.app import build_root
from rpapp.ui.folders_page import EMOJI


def picture(width: int = 600, height: int = 400) -> bytes:
    """Red on its left half, blue on its right."""
    image = Image.new('RGB', (width, height), (255, 0, 0))
    image.paste((0, 0, 255), (width // 2, 0, width, height))
    out = io.BytesIO()
    image.save(out, 'PNG')
    return out.getvalue()


def color_at(folders: FolderStore, name: str) -> tuple:
    with Image.open(folders.images.path(name)) as image:
        return tuple(round(c / 255) * 255 for c in image.convert('RGB').getpixel((image.width // 2,
                                                                                  image.height // 2)))


def stored(tmp_path) -> dict:
    return {f['id']: f for f in json.loads((tmp_path / 'persona-folders.json').read_text(encoding='utf-8'))['folders']}


async def until(condition, tries: int = 60) -> None:
    for _ in range(tries):
        if condition():
            return
        await asyncio.sleep(0.05)
    assert condition()


# --- the store ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('text, first', [
    ('🐉', '🐉'), ('🇫🇷 Paris', '🇫🇷'), ('1️⃣2', '1️⃣'), ('👨‍👩‍👧‍👦!', '👨‍👩‍👧‍👦'), ('🧙🏽‍♀️ ', '🧙🏽‍♀️'),
    ('🏴󠁧󠁢󠁳󠁣󠁴󠁿x', '🏴󠁧󠁢󠁳󠁣󠁴󠁿'), ('❤️❤️', '❤️'), ('éa', 'é'), ('', ''),
])
def test_one_symbol(text, first):
    assert first_symbol(text) == first


def test_an_emoji():
    assert folder_emoji(' ⚔️ ') == '⚔️' and folder_emoji('A') == 'A'  # (a letter will do)
    assert all(folder_emoji(emoji) == emoji for emoji in EMOJI)  # (each offered: one)
    for bad, said in (('  ', 'Choose an emoji, or type one.'), ('🐉🐉', 'Just one emoji.'),
                      ('🐉 dragons', 'Just one emoji.'), ('​', 'That isn\'t an emoji.')):
        with pytest.raises(FolderError, match=said.replace('.', r'\.')):
            folder_emoji(bad)


def test_emoji_and_back(tmp_path):
    folders = FolderStore(tmp_path, 'personas')
    fantasy = folders.create('Fantasy')
    assert (fantasy.emoji, fantasy.picture) == ('', '')  # (the folder: by default)
    folders.set_emoji(fantasy.id, '🐉')
    assert stored(tmp_path)[fantasy.id]['emoji'] == '🐉' and folders.get(fantasy.id).emoji == '🐉'
    with pytest.raises(FolderError):
        folders.set_emoji(fantasy.id, 'two words')
    assert folders.get(fantasy.id).emoji == '🐉'
    folders.reset_icon(fantasy.id)
    assert (folders.get(fantasy.id).emoji, folders.get(fantasy.id).picture) == ('', '')
    with pytest.raises(FolderError, match='deleted meanwhile'):
        folders.set_emoji('gone-123456', '🐉')
    assert not (tmp_path / 'persona-folder-pictures').exists()  # (made with the first picture)


def test_a_picture(tmp_path):
    folders = FolderStore(tmp_path, 'personas')
    fantasy, court = folders.create('Fantasy'), folders.create('Court')
    whole = folders.add_picture(picture(1500, 1000))
    folders.set_picture(fantasy.id, whole, Frame(x=0.5, y=0, size=0.5))  # (the right half's left square: blue)
    square = folders.get(fantasy.id).picture
    assert square and folders.images.size(square) == (PICTURE_SIZE, PICTURE_SIZE)  # (smaller: as it is)
    assert color_at(folders, square) == (0, 0, 255)
    assert folders.images.path(whole) is None  # (only the square is kept)
    assert folders.get(fantasy.id).emoji == ''

    folders.set_emoji(fantasy.id, '🐉')  # (the picture no folder shows: gone)
    assert folders.get(fantasy.id).picture == '' and folders.images.path(square) is None

    # The same picture for two folders: kept while one shows it
    for folder in (fantasy, court):
        folders.set_picture(folder.id, folders.add_picture(picture()), Frame(x=0, y=0, size=0.5))
    square = folders.get(court.id).picture
    assert folders.get(fantasy.id).picture == square and color_at(folders, square) == (255, 0, 0)
    folders.reset_icon(fantasy.id)
    assert folders.images.path(square) is not None
    folders.delete(court.id)
    assert folders.images.path(square) is None

    # One chosen, then not used (its framing cancelled)
    unused = folders.add_picture(picture())
    folders.discard(unused)
    assert folders.images.path(unused) is None
    with pytest.raises(ValueError):
        folders.add_picture(b'not a picture')
    assert list((tmp_path / 'persona-folder-pictures').iterdir()) == []


def test_yesterdays_folders(tmp_path):
    """A file from before icons: every folder a folder."""
    (tmp_path / 'persona-folders.json').write_text(json.dumps(
        {'id': 'persona-folders', 'format_version': 1,
         'folders': [{'id': 'fantasy-3f9a2c', 'name': 'Fantasy', 'members': []}]}), encoding='utf-8')
    [fantasy] = FolderStore(tmp_path, 'personas').list()
    assert (fantasy.emoji, fantasy.picture) == ('', '')


# --- the pages --------------------------------------------------------------------------------------------------

@pytest.fixture
async def page(tmp_path):
    personas = PersonaStore(tmp_path)
    ash = new_persona('Ash, ranger')
    personas.save(ash)
    folders = FolderStore(tmp_path, 'personas', exists=personas.exists)
    fantasy = folders.create('Fantasy')
    folders.put(ash.id, fantasy.id)
    async with user_simulation(build_root(tmp_path)) as user:
        yield user, folders, fantasy, ash


def change_icon(user, folder) -> None:
    with user.scope(marker=f'folder-{folder.id}'):
        user.find(marker='menu-folder-icon').click()


async def test_an_emoji_offered_or_typed(page):
    user, folders, fantasy, _ = page
    await user.open('/personas')
    with user.scope(marker=f'folder-{fantasy.id}'):
        await user.should_see(marker='folder-default')
    change_icon(user, fantasy)
    await user.should_see(marker='folder-icon-dialog')
    await user.should_see('Folder icon')
    await user.should_not_see(marker='folder-icon-default')  # (it is the folder already)
    [dragon] = user.find(marker='emoji-🐉').elements
    assert dragon.props['aria-label'] == 'dragon'
    user.find(marker='emoji-🐉').click()
    await user.should_not_see(marker='folder-icon-dialog')
    assert folders.get(fantasy.id).emoji == '🐉'
    with user.scope(marker=f'folder-{fantasy.id}'):
        await user.should_see('🐉')

    change_icon(user, fantasy)
    await user.should_see(marker='folder-icon-dialog')
    assert 'chosen' in user.find(marker='emoji-🐉').elements.pop().classes  # (the one it has)
    user.find(marker='emoji-typed').type('🐉🐉')
    user.find(marker='emoji-use').click()
    await user.should_see(marker='folder-icon-dialog')  # (still open, saying why)
    assert user.find(marker='emoji-typed').elements.pop().error == 'Just one emoji.'
    [field] = user.find(marker='emoji-typed').elements
    field.set_value(' 🦖 ')
    user.find(marker='emoji-use').click()
    await user.should_not_see(marker='folder-icon-dialog')
    assert folders.get(fantasy.id).emoji == '🦖'

    change_icon(user, fantasy)  # (one typed before: there to change)
    await user.should_see(marker='folder-icon-dialog')
    assert user.find(marker='emoji-typed').elements.pop().value == '🦖'
    user.find(marker='folder-icon-cancel').click()
    await user.should_not_see(marker='folder-icon-dialog')
    assert folders.get(fantasy.id).emoji == '🦖'

    change_icon(user, fantasy)  # the folder again
    await user.should_see(marker='folder-icon-dialog')
    user.find(marker='folder-icon-default').click()
    await user.should_not_see(marker='folder-icon-dialog')
    assert folders.get(fantasy.id).emoji == ''
    with user.scope(marker=f'folder-{fantasy.id}'):
        await user.should_see(marker='folder-default')


async def test_a_picture_framed(page):
    user, folders, fantasy, _ = page
    await user.open('/personas')
    change_icon(user, fantasy)
    await user.should_see(marker='folder-icon-dialog')
    upload = user.find(marker='folder-picture-upload').elements.pop()
    await upload.handle_uploads([SmallFileUpload(name='notes.png', content_type='image/png', _data=b'nonsense')])
    await user.should_see('That file isn\'t an image')
    await user.should_see(marker='folder-icon-dialog')  # (still open)

    await upload.handle_uploads([SmallFileUpload(name='red-blue.png', content_type='image/png', _data=picture())])
    await user.should_see(marker='frame-dialog', retries=40)
    await user.should_see('The square is the folder\'s icon.')
    [editor] = user.find(marker='frame-editor').elements
    assert editor.frame == Frame(x=1 / 6, y=0, size=1)  # (the middle square, by default)
    editor.frame = Frame(x=0, y=0, size=0.5)  # as the browser would say, after a drag and a zoom: red
    with user.scope(marker='frame-dialog'):
        user.find(marker='frame-save').click()
    await until(lambda: folders.get(fantasy.id).picture != '')
    square = folders.get(fantasy.id).picture
    assert color_at(folders, square) == (255, 0, 0)
    with user.scope(marker=f'folder-{fantasy.id}'):
        await user.should_see(marker='folder-picture')
    [shown] = [e for e in user.find(marker='folder-picture').elements]
    assert shown.props['src'] == f'/media/persona-folder-pictures/{square}' and shown.props['alt'] == ''
    response = await user.http_client.get(shown.props['src'])
    assert response.status_code == 200 and response.headers['content-type'] == 'image/webp'
    assert len(list(folders.images.folder.iterdir())) == 1  # (the whole picture: not kept)

    # Another one, its framing cancelled: nothing changes, and it isn't kept
    change_icon(user, fantasy)
    await user.should_see(marker='folder-icon-dialog')
    upload = user.find(marker='folder-picture-upload').elements.pop()
    await upload.handle_uploads([SmallFileUpload(name='again.png', content_type='image/png',
                                                 _data=picture(500, 500))])
    await user.should_see(marker='frame-dialog', retries=40)
    with user.scope(marker='frame-dialog'):
        user.find(marker='frame-cancel').click()
    await user.should_not_see(marker='frame-dialog')
    assert folders.get(fantasy.id).picture == square
    await until(lambda: len(list(folders.images.folder.iterdir())) == 1)

    # Its file gone (deleted by hand): the folder again, rather than nothing
    folders.images.delete(square)
    await user.open('/personas')
    with user.scope(marker=f'folder-{fantasy.id}'):
        await user.should_see(marker='folder-default')


async def test_in_the_pickers(page, tmp_path):
    """The new chat's persona picker, and the folder picker of a card's ⋮ menu, show the folders' icons."""
    user, folders, fantasy, ash = page
    folders.set_emoji(fantasy.id, '🏹')
    space = folders.create('Space')
    folders.set_picture(space.id, folders.add_picture(picture()), Frame(x=0, y=0, size=0.5))
    nell = new_persona('Nell, detective')
    PersonaStore(tmp_path).save(nell)
    CharacterStore(tmp_path).save(new_character('Seraphina'))

    await user.open('/characters')
    user.find(marker='new-chat').click()
    await user.should_see(marker='persona-picker')
    with user.scope(marker=f'picker-folder-{fantasy.id}'):
        await user.should_see('🏹')
        await user.should_see('Fantasy')
        await user.should_see('1 persona')
    user.find(content='Cancel').click()

    await user.open('/personas')
    with user.scope(marker=f'row-{nell.id}'):
        user.find(marker='actions').click()  # (the card's ⋮: its menu, built as it opens)
        user.find(marker='menu-add-to-folder').click()
    await user.should_see(marker='folder-picker')
    with user.scope(marker=f'pick-{fantasy.id}'):
        await user.should_see('🏹')
    with user.scope(marker=f'pick-{space.id}'):
        await user.should_see(marker='folder-picture')


async def test_characters_folders_too(tmp_path):
    characters = CharacterStore(tmp_path)
    hale = new_character('Hale')
    characters.save(hale)
    folders = FolderStore(tmp_path, 'characters', exists=characters.exists)
    noir = folders.create('Noir')
    folders.put(hale.id, noir.id)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open('/characters')
        with user.scope(marker=f'folder-{noir.id}'):
            user.find(marker='menu-folder-icon').click()
        await user.should_see(marker='folder-icon-dialog')
        user.find(marker='emoji-🕵️').click()
        await user.should_not_see(marker='folder-icon-dialog')
        assert folders.get(noir.id).emoji == '🕵️'
        assert json.loads((tmp_path / 'character-folders.json').read_text(encoding='utf-8'))['folders'][0][
            'emoji'] == '🕵️'
