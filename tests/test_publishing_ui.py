"""Publishing from the app's pages: the publisher key in Settings, a character's Publish dialog, and the page of
a card of yours (rpapp/ui/sharing_page.py), with a relay of the tests' own and BitTorrent on 127.0.0.1 only."""
import asyncio
import hashlib
import io
import uuid as uuids

import pytest
from nicegui import ui
from nicegui.elements.upload_files import SmallFileUpload
from nicegui.testing import user_simulation
from PIL import Image

pytest.importorskip('coincurve', reason='coincurve (sharing cards) is installed for Python 3.13 and earlier')
pytest.importorskip('libtorrent', reason='libtorrent (sharing files) is installed for Python 3.13 and earlier')

from fake_relay import FakeRelay  # noqa: E402

from rpapp.cards import card_data, card_png, read_card  # noqa: E402
from rpapp.characters import CharacterStore, new_character  # noqa: E402
from rpapp.folders import FolderStore  # noqa: E402
from rpapp.publishing import catalog_format as cf  # noqa: E402
from rpapp.publishing import identity, nostr  # noqa: E402
from rpapp.publishing.seeder import TorrentSession  # noqa: E402
from rpapp.publishing.sharing import PublicationDraft, Sharing  # noqa: E402
from rpapp.settings import SettingsStore  # noqa: E402
from rpapp.ui.app import build_root  # noqa: E402
from rpapp.ui.sharing_page import KEY_FILE, NOTICE_VERSION  # noqa: E402

SLOW = 50  # (should_see's tries, 0.1 s apart: for what goes through the relay)


def local_sharing(tmp_path, relay) -> Sharing:
    return Sharing(tmp_path, key_file=identity.key_path(tmp_path), default_relays=[relay.url],
                   session=TorrentSession(listen='127.0.0.1:0', dht=False, local_discovery=False, port_mapping=False))


@pytest.fixture
async def relay():
    async with FakeRelay() as fake:
        yield fake


@pytest.fixture
async def sharing(tmp_path, relay):
    return local_sharing(tmp_path, relay)


@pytest.fixture
async def user(tmp_path, sharing):
    async with user_simulation(build_root(tmp_path, sharing=sharing)) as user:
        yield user


def value_of(user, marker):
    return user.find(marker=marker).elements.pop().value


def set_value(user, marker, value):
    user.find(marker=marker).elements.pop().set_value(value)


async def until(condition, timeout=5.0):
    for _ in range(int(timeout / 0.05)):
        if condition():
            return
        await asyncio.sleep(0.05)
    raise AssertionError('never happened')


def aria(tmp_path):
    store = CharacterStore(tmp_path)
    character = new_character('Aria the Wanderer')
    character.name = 'Aria'
    character.summary = 'A wandering bard.'
    character.scenario = '{{char}} sings of old roads.'
    store.save(character)
    return store, character


# --- the creator key, in My publications ----------------------------------------------------------------

async def test_making_and_backing_up_the_key(user, tmp_path):
    await user.open('/publications')
    await user.should_see(marker='publications-make-key')
    await user.should_not_see(marker='publications-profile')
    user.find(marker='publications-make-key').click()
    await user.should_see('Your creator key is made')
    await user.should_see(marker='publications-profile', retries=SLOW)
    me = identity.load_identity(identity.key_path(tmp_path))  # (with the HTTPS key, in certificates/)

    user.find(marker='publications-show-key').click()
    await user.should_see(marker='key-backup')
    await user.should_see(me.npub)  # (its public half, said too)
    assert value_of(user, 'key-backup-nsec') == me.nsec()
    user.find(marker='key-backup-file').click()
    assert (await user.download.next()).content == f'{me.nsec()}\n'.encode()
    with user.scope(marker='key-backup'):
        user.find(kind=ui.button, content='Done').click()
    await user.should_not_see(marker='key-backup')


async def test_using_another_key(user, tmp_path, sharing):
    first = sharing.create_identity()
    await user.open('/publications')
    await user.should_see(marker='publications-profile')
    user.find(marker='publications-menu').click()
    user.find(marker='menu-use-another-key').click()
    await user.should_see(marker='key-warning')
    user.find(marker='key-import-input').type(first.npub)  # (the public half: not a backup)
    user.find(marker='key-import').click()
    await user.should_see('That\'s a public key (npub)')

    other = nostr.new_secret()
    user.find(marker='key-import-input').clear().type(nostr.to_nsec(other))
    user.find(marker='key-import').click()
    await user.should_see('Your creator key is now')
    assert sharing.identity().secret == other
    await user.should_see(marker='publications-profile', retries=SLOW)
    user.find(marker='publications-show-key').click()
    await user.should_see(nostr.to_npub(nostr.public_key(other)))
    with user.scope(marker='key-backup'):
        user.find(kind=ui.button, content='Done').click()
    await user.should_not_see(marker='key-backup')
    kept = [p for p in (tmp_path / 'certificates').iterdir() if p.name.startswith('nostr-key.replaced-')]
    assert len(kept) == 1 and identity.load_identity(kept[0]) == first  # (the one replaced, kept)

    user.find(marker='publications-menu').click()
    user.find(marker='menu-use-another-key').click()
    await user.should_see(marker='key-make-new')
    user.find(marker='key-make-new').click()
    await user.should_see('Your creator key is now')
    assert sharing.identity().secret not in (first.secret, other)


async def test_a_damaged_key(user, tmp_path, sharing):
    sharing.key_file.parent.mkdir(parents=True)
    sharing.key_file.write_text('not a key', encoding='utf-8')
    await user.open('/publications')
    await user.should_see(marker='publications-key-problem')
    user.find(marker='publications-restore-key').click()
    await user.should_see(marker='key-dialog')
    secret = nostr.new_secret()
    user.find(marker='key-import-input').type(nostr.to_nsec(secret))
    user.find(marker='key-import').click()
    await user.should_see('Your creator key is now')
    assert sharing.identity().secret == secret
    assert [p.read_text(encoding='utf-8') for p in (tmp_path / 'certificates').iterdir()
            if p.name.startswith('nostr-key.replaced-')] == ['not a key']  # (set aside, not lost)


def accept_notice(tmp_path):
    """As if the wizard had been through once already: the card's form only."""
    store = SettingsStore(tmp_path)
    settings = store.load()
    settings.sharing.publishing_accepted = NOTICE_VERSION
    store.save(settings)


async def open_publishing(user, character):
    await user.open(f'/characters/{character.id}/edit')
    user.find(marker='menu-publish').click()
    await user.should_see(marker='publish-dialog')


async def through_the_wizard(user, *, make_key=True):
    await user.should_see(marker='wizard-notice')
    user.find(marker='wizard-agree').click()
    await user.should_see(marker='wizard-key')
    if make_key:
        user.find(marker='wizard-make-key').click()
        await user.should_see(marker='wizard-nsec')
    set_value(user, 'wizard-saved', True)
    user.find(marker='wizard-key-next').click()
    await user.should_see(marker='wizard-sharing')
    user.find(marker='wizard-sharing-next').click()
    await user.should_see(marker='publish-name')


# --- publishing a character --------------------------------------------------------------------------

async def test_publishing_a_character(user, tmp_path, sharing, relay):
    store, character = aria(tmp_path)
    await open_publishing(user, character)
    await through_the_wizard(user)  # (the first time: what it means, the key made, how it's shared)
    await user.should_see('Step 4 of 4: Your character')
    assert value_of(user, 'publish-name') == 'Aria the Wanderer'
    assert value_of(user, 'publish-description') == 'A wandering bard.'
    await user.should_not_see('Everything in the card becomes public')  # (said by the wizard's first step)

    user.find(marker='publish-confirm').click()
    await user.should_see('Give your creator name')
    user.find(marker='publish-publisher').type('Marie')
    user.find(marker='publish-confirm').click()
    await user.should_see('Rate it: SFW or NSFW.')
    set_value(user, 'publish-rating', 'sfw')
    language = user.find(marker='publish-language').elements.pop()
    assert language.value is None and '' not in language.options  # (no "not said": one must be chosen)
    assert language.options['el'] == 'Greek'
    user.find(marker='publish-confirm').click()
    await user.should_see('Say which language it\'s in.')
    set_value(user, 'publish-tags', ['Fantasy'])
    tags = user.find(marker='publish-tags')
    tags.trigger('inputValue', 'bard')  # (typed, without Enter: added as the field is left for Publish)
    tags.trigger('focusout')
    set_value(user, 'publish-language', 'en')
    user.find(marker='publish-confirm').click()

    await user.should_see('Published "Aria the Wanderer" in your catalog', retries=SLOW)
    await user.should_see(marker='own-sharing', retries=SLOW)  # (its page)
    await user.should_see('Shared from this computer while the app runs', retries=SLOW)
    await user.should_see('by you', retries=SLOW)
    await user.should_see(marker='card-picture', retries=SLOW)  # (the character's own, made small)
    await user.should_not_see(marker='menu-block-this-creator')

    saved = store.get(character.id)
    assert saved.shared_uuid  # (given, and kept: publishing it again makes a new version)
    assert (saved.summary, saved.tags) == ('A wandering bard.', ['fantasy', 'bard'])  # (the character's, as published)
    me = sharing.identity().public_key
    [p] = sharing.store.catalog_cards(me)
    assert (p.uuid, p.title, p.published_name, p.tags, p.rating, p.language) == \
        (saved.shared_uuid, 'Aria the Wanderer', 'Marie', ('fantasy', 'bard'), 'sfw', 'en')
    assert sharing.store.source(p.uuid).character_id == character.id  # (what it was published from)
    await until(lambda: any(e['kind'] == cf.KIND_NOTE for e in relay.events.values()))  # (its note sent)
    assert SettingsStore(tmp_path).load().sharing.publisher_name == 'Marie'  # (next time's)
    kept = (tmp_path / 'sharing' / 'files' / p.file_name).read_bytes()
    card = read_card(p.file_name, kept)  # (the card file: as Export makes it, with its UUID)
    assert card.character.shared_uuid == saved.shared_uuid and card.character.name == 'Aria'
    seq = sharing.store.catalog(me).seq

    # Again, unchanged: nothing new (and no wizard). Then changed: a new version, from what was announced
    await open_publishing(user, character)
    await user.should_see(marker='publish-new-version')
    await user.should_not_see(marker='wizard-card')
    assert value_of(user, 'publish-publisher') == 'Marie' and value_of(user, 'publish-rating') == 'sfw'
    assert value_of(user, 'publish-tags') == ['fantasy', 'bard']
    user.find(marker='publish-confirm').click()
    await user.should_see('was already published, unchanged', retries=SLOW)
    assert sharing.store.catalog(me).seq == seq  # (no new version of the catalog)

    saved.scenario = '{{char}} sings, and fights.'
    store.save(saved)
    await user.open(f'/characters/{character.id}/edit')
    user.find(marker='menu-publish').click()
    await user.should_see(marker='publish-new-version')
    user.find(marker='publish-confirm').click()
    await user.should_see('Published a new version of "Aria the Wanderer"', retries=SLOW)
    [newer] = sharing.store.catalog_cards(me)
    assert newer.uuid == p.uuid and newer.sha256 != p.sha256 and sharing.store.catalog(me).seq > seq


async def test_tags_asked_by_category(user, tmp_path, sharing, relay):
    """Gender and POV a tap each, a franchise typed (a tag of the catalogs here offered, even mistyped), a name,
    the tags its summary mentions, `original` (or a franchise: not both): each stays where it's put; the card
    holds them all, the character each in its field."""
    store, character = aria(tmp_path)
    sharing.create_identity()
    await sharing.publish(PublicationDraft(publisher_name='Marie', card_name='Ghost', card_tags=('call-of-duty',),
                                           language='en'), card_png(card_data(new_character('Ghost')), None),
                          card_uuid=str(uuids.uuid4()), new_catalog=True)
    await open_publishing(user, character)
    await through_the_wizard(user, make_key=False)
    await user.should_see(marker='publish-tags-gender')
    others = user.find(marker='publish-tags').elements.pop()
    female = user.find(marker='publish-tag-female').elements.pop()
    female.selected = True  # (a tap)
    user.find(marker='publish-tag-any-pov').elements.pop().selected = True
    await asyncio.sleep(0.1)
    assert others.value == []  # (not among the others)

    franchise = user.find(marker='publish-franchise')
    franchise_field = next(iter(franchise.elements))
    franchise.trigger('inputValue', 'calofduty')
    await user.should_see('Did you mean call-of-duty?')
    await user.should_see('1 character here')
    user.find(marker='publish-franchise-suggestion-call-of-duty').click()
    await until(lambda: franchise_field.value == ['call-of-duty'])  # (it stays there)
    franchise.trigger('focusout')
    await asyncio.sleep(0.2)
    assert franchise_field.value == ['call-of-duty']  # (nothing half-typed added with it)
    set_value(user, 'publish-character-name', ['Aria'])

    set_value(user, 'publish-description', 'A bard in a dark fantasy, a slow burn.')
    user.find(marker='publish-description').trigger('blur')
    await user.should_see(marker='publish-offered-dark-fantasy')
    user.find(marker='publish-offered-dark-fantasy').click()
    await until(lambda: others.value == ['dark-fantasy'])
    await user.should_not_see(marker='publish-offered-dark-fantasy')  # (taken)

    set_value(user, 'publish-tags', ['dark-fantasy', 'Male'])  # (typed among the others: to its toggle)
    male = user.find(marker='publish-tag-male').elements.pop()
    await until(lambda: male.selected and others.value == ['dark-fantasy'])
    male.selected = female.selected = False  # (taps again: taken away)

    original = user.find(marker='publish-tag-original').elements.pop()
    original.selected = True  # (from no franchise: the franchise goes)
    await until(lambda: franchise_field.value == [])
    set_value(user, 'publish-franchise', ['call-of-duty'])  # (and back: `original` goes)
    await until(lambda: not original.selected)

    user.find(marker='publish-publisher').type('Marie')
    set_value(user, 'publish-rating', 'sfw')
    set_value(user, 'publish-language', 'en')
    user.find(marker='publish-confirm').click()
    await user.should_see('Published "Aria the Wanderer" in your catalog', retries=SLOW)
    published = next(c for c in sharing.store.catalog_cards(sharing.own_key()) if c.title == 'Aria the Wanderer')
    assert published.tags == ('call-of-duty', 'aria', 'any-pov', 'dark-fantasy')  # (the telling ones first)
    saved = store.get(character.id)
    assert (saved.franchise, saved.character_names, saved.gender, saved.pov, saved.original, saved.tags) == \
        (['call-of-duty'], ['aria'], [], ['any-pov'], False, ['dark-fantasy'])


async def test_another_picture(user, tmp_path, sharing, relay):
    """The card's picture in the catalog: the character's (its initials, without one), or another chosen; a file
    that isn't a picture is refused, and the one shown stays."""
    store, character = aria(tmp_path)
    await open_publishing(user, character)
    await through_the_wizard(user)
    await user.should_see('No picture: its initials, as on its card.')
    await user.should_see('Choose one')
    picker = user.find(marker='publish-picture-upload').elements.pop()
    await picker.handle_uploads([SmallFileUpload(name='notes.txt', content_type='text/plain', _data=b'words')])
    await user.should_see('isn\'t a picture this app can read')
    await user.should_see('No picture: its initials, as on its card.')
    await picker.handle_uploads([SmallFileUpload(name='portrait.png', content_type='image/png', _data=png())])
    await user.should_see('Another picture: portrait.png (its middle square).')
    await user.should_see(marker='publish-picture-own')

    user.find(marker='publish-publisher').type('Marie')
    set_value(user, 'publish-rating', 'sfw')
    set_value(user, 'publish-language', 'en')
    user.find(marker='publish-confirm').click()
    await user.should_see('Published "Aria the Wanderer" in your catalog', retries=SLOW)
    [p] = sharing.store.catalog_cards(sharing.identity().public_key)
    assert p.picture == hashlib.sha256(cf.make_picture(png())).hexdigest()  # (the one chosen, made small)

    # A new version, back to the character's own: its card's picture again
    await open_publishing(user, character)
    assert value_of(user, 'publish-language') == 'en'  # (the last version's, said then)
    await picker_upload(user, png((200, 40, 40)))
    await user.should_see('Another picture')
    user.find(marker='publish-picture-own').click()
    await user.should_see('No picture: its initials, as on its card.')
    set_value(user, 'publish-name', 'Aria, again')
    user.find(marker='publish-confirm').click()
    await user.should_see('Published a new version', retries=SLOW)
    [newer] = sharing.store.catalog_cards(sharing.identity().public_key)
    card = (tmp_path / 'sharing' / 'files' / newer.file_name).read_bytes()
    assert newer.picture == hashlib.sha256(cf.make_picture(card)).hexdigest() != p.picture


async def test_the_characters_picture_as_it_is_framed(user, tmp_path, sharing, relay):
    """A character's picture goes in the catalog square, as it's framed in the app (a tall one: from its top, where
    the face is), not its middle square."""
    store, character = aria(tmp_path)
    out = io.BytesIO()
    tall = Image.new('RGB', (400, 600), 'red')
    tall.paste(Image.new('RGB', (400, 100), 'blue'), (0, 0))  # (its top)
    tall.save(out, 'PNG')
    store.set_picture(character, out.getvalue())
    store.save(character)
    await open_publishing(user, character)
    await through_the_wizard(user)
    await user.should_see('The character\'s picture, framed as in your list.')
    user.find(marker='publish-publisher').type('Marie')
    set_value(user, 'publish-rating', 'sfw')
    set_value(user, 'publish-language', 'en')
    user.find(marker='publish-confirm').click()
    await user.should_see('Published "Aria the Wanderer" in your catalog', retries=SLOW)
    [p] = sharing.store.catalog_cards(sharing.identity().public_key)
    with Image.open(sharing.picture_path(p.picture)) as shown:
        assert shown.size[0] == shown.size[1] and shown.convert('RGB').getpixel((5, 5))[2] > 200  # (square, blue)


def png(color=(30, 90, 60)) -> bytes:
    out = io.BytesIO()
    Image.new('RGB', (600, 800), color).save(out, 'PNG')
    return out.getvalue()


async def picker_upload(user, data: bytes, name: str = 'picture.png') -> None:
    picker = user.find(marker='publish-picture-upload').elements.pop()
    await picker.handle_uploads([SmallFileUpload(name=name, content_type='image/png', _data=data)])


async def test_beyond_the_safeguards_said_first(user, tmp_path, sharing, relay, monkeypatch):
    """A card others' apps wouldn't add (here: its file too big, the limit made small) isn't published: said
    as soon as it's asked, before the wizard, with what makes it big."""
    from rpapp.lorebooks import lore_book_store, new_lore_book
    sharing.create_identity()
    store, character = aria(tmp_path)
    monkeypatch.setattr(cf, 'MAX_FILE_BYTES', 2_000)  # (its picture alone is bigger)
    await user.open(f'/characters/{character.id}/edit')
    user.find(marker='menu-publish').click()
    await user.should_see(marker='publish-beyond-safeguards', retries=SLOW)
    await user.should_see('"Aria the Wanderer" can\'t be published')
    await user.should_see('Its card is too big to share: its file is')
    await user.should_see('Most of it is its picture: choose a smaller one.')
    await user.should_not_see(marker='publish-dialog')  # (no wizard)
    user.find(marker='publish-beyond-ok').click()
    await user.should_not_see(marker='publish-beyond-safeguards')

    book = new_lore_book('Old roads')  # (its texts make most of it)
    book.add_entry(key=['road'], content='The old roads. ' * 4_000)
    lore_book_store(tmp_path).save(book)
    character.add_lorebook(book.id, book.name)
    store.save(character)
    monkeypatch.setattr(cf, 'MAX_FILE_BYTES', 50_000)
    await user.open(f'/characters/{character.id}/edit')
    user.find(marker='menu-publish').click()
    await user.should_see('Most of it is its texts and lorebooks', retries=SLOW)
    await user.should_see('shorten them, or take a lorebook off the character.')
    assert relay.events == {} and sharing.store.catalogs() == ()  # (nothing published)


async def test_what_the_format_refuses(user, tmp_path, sharing):
    sharing.create_identity()
    accept_notice(tmp_path)
    store, character = aria(tmp_path)
    await user.open(f'/characters/{character.id}/edit')
    user.find(marker='menu-publish').click()
    await user.should_see(marker='publish-name')
    user.find(marker='publish-publisher').type('Marie')
    set_value(user, 'publish-rating', 'nsfw')
    set_value(user, 'publish-language', 'en')
    set_value(user, 'publish-description', 'é' * (cf.MAX_DESCRIPTION_BYTES // 2 + 1))
    user.find(marker='publish-confirm').click()
    await user.should_see('The summary is too long: 32 KB at most', retries=SLOW)
    assert not store.get(character.id).shared_uuid  # (nothing published: no UUID kept)
    assert character.shared_uuid == '' and character.summary == 'A wandering bard.'  # (nor the summary changed)


async def test_the_card_starts_from_the_characters_summary_and_tags(user, tmp_path, sharing):
    sharing.create_identity()
    accept_notice(tmp_path)
    store, character = aria(tmp_path)
    character.tags = ['fantasy', 'Music']
    store.save(character)
    await user.open(f'/characters/{character.id}/edit')
    user.find(marker='menu-publish').click()
    await user.should_see(marker='publish-name')
    assert value_of(user, 'publish-description') == 'A wandering bard.'
    assert value_of(user, 'publish-tags') == ['fantasy', 'music']
    await user.should_see('the character\'s summary (changed here, it\'s changed there too)')


# --- the wizard, the first time --------------------------------------------------------------------------

async def test_cancelling_changes_nothing(user, tmp_path, sharing):
    store, character = aria(tmp_path)
    await open_publishing(user, character)
    await user.should_see('Step 1 of 4: Before you publish')
    await user.should_see(marker='wizard-rules')
    user.find(marker='wizard-cancel').click()  # (at the notice)
    await user.should_not_see(marker='publish-dialog')

    await open_publishing(user, character)
    user.find(marker='wizard-agree').click()
    await user.should_see(marker='wizard-key')
    user.find(marker='wizard-make-key').click()
    await user.should_see(marker='wizard-nsec')
    set_value(user, 'wizard-saved', True)
    user.find(marker='wizard-key-next').click()
    await user.should_see(marker='wizard-sharing')
    set_value(user, 'wizard-port', 7000)
    set_value(user, 'wizard-port-mapping', False)
    user.find(marker='wizard-cancel').click()  # (at the port: nothing kept but the key, made)
    await user.should_not_see(marker='publish-dialog')
    settings = SettingsStore(tmp_path).load().sharing
    assert (settings.port, settings.port_mapping, settings.publishing_accepted) == (None, True, 0)
    assert sharing.session.wanted_port is None and sharing.identity() is not None

    await open_publishing(user, character)  # (not through yet: again, the key there already)
    await user.should_see(marker='wizard-notice')
    user.find(marker='wizard-agree').click()
    await user.should_see('Your creator key. Its public half, which identifies you:')
    await user.should_see(sharing.identity().npub)


async def test_the_key_must_be_backed_up(user, tmp_path, sharing):
    store, character = aria(tmp_path)
    await open_publishing(user, character)
    user.find(marker='wizard-agree').click()
    await user.should_see(marker='wizard-make-key')
    user.find(marker='wizard-make-key').click()
    await user.should_see('Your key is made.')
    await user.should_see(marker='wizard-backup-warning')
    me = sharing.identity()
    assert value_of(user, 'wizard-nsec') == me.nsec()
    next_button = user.find(marker='wizard-key-next').elements.pop()
    assert not next_button.enabled  # (not before it's said to be saved)
    user.find(marker='wizard-save-file').click()
    assert (await user.download.next()).content == f'{me.nsec()}\n'.encode()
    set_value(user, 'wizard-saved', True)
    assert next_button.enabled
    user.find(marker='wizard-back').click()  # (back to the notice, and on again)
    await user.should_see(marker='wizard-agree')
    user.find(marker='wizard-agree').click()
    await user.should_see(marker='wizard-saved')
    assert not user.find(marker='wizard-key-next').elements.pop().enabled
    assert KEY_FILE.endswith('.txt')


async def test_importing_a_key(user, tmp_path, sharing):
    store, character = aria(tmp_path)
    await open_publishing(user, character)
    user.find(marker='wizard-agree').click()
    await user.should_see(marker='wizard-import-input')
    user.find(marker='wizard-import-input').type('npub1nope')
    user.find(marker='wizard-import').click()
    await user.should_see('That\'s a public key (npub)')
    secret = nostr.new_secret()
    user.find(marker='wizard-import-input').clear().type(nostr.to_nsec(secret))
    user.find(marker='wizard-import').click()
    await user.should_see(nostr.to_npub(nostr.public_key(secret)))
    assert sharing.identity().secret == secret


async def test_a_damaged_key_when_publishing(user, tmp_path, sharing):
    sharing.key_file.parent.mkdir(parents=True)
    sharing.key_file.write_text('not a key', encoding='utf-8')
    accept_notice(tmp_path)  # (through before: the key's step only)
    store, character = aria(tmp_path)
    await open_publishing(user, character)
    await user.should_see('Step 1 of 2: Your creator key')
    await user.should_see(marker='wizard-key-problem')
    secret = nostr.new_secret()
    user.find(marker='wizard-import-input').type(nostr.to_nsec(secret))
    user.find(marker='wizard-import').click()
    await user.should_see(marker='wizard-saved')
    assert sharing.identity().secret == secret
    set_value(user, 'wizard-saved', True)
    user.find(marker='wizard-key-next').click()
    await user.should_see('Step 2 of 2: Your character')  # (the port's step: seen already)


async def test_the_port_kept_once_through(user, tmp_path, sharing):
    store, character = aria(tmp_path)
    await open_publishing(user, character)
    user.find(marker='wizard-agree').click()
    await user.should_see(marker='wizard-make-key')
    user.find(marker='wizard-make-key').click()
    await user.should_see(marker='wizard-saved')
    set_value(user, 'wizard-saved', True)
    user.find(marker='wizard-key-next').click()
    await user.should_see('Step 3 of 4: Sharing its file')
    await user.should_see('nobody new can get them')
    set_value(user, 'wizard-port', 80)  # (refused)
    user.find(marker='wizard-sharing-next').click()
    await user.should_see('A port from 1024 to 65535, or empty')
    set_value(user, 'wizard-port', 7000)
    set_value(user, 'wizard-port-mapping', False)
    user.find(marker='wizard-sharing-next').click()
    await user.should_see(marker='publish-name')
    settings = SettingsStore(tmp_path).load().sharing
    assert (settings.port, settings.port_mapping, settings.publishing_accepted) == (7000, False, NOTICE_VERSION)
    assert sharing.session.wanted_port == 7000 and sharing.session.settings['enable_upnp'] is False

    user.find(marker='wizard-cancel').click()  # (the card not published: but the wizard is through)
    await open_publishing(user, character)
    await user.should_see(marker='publish-name')
    await user.should_not_see('Step 1 of')


async def test_the_key_gone_since(user, tmp_path, sharing):
    accept_notice(tmp_path)
    store, character = aria(tmp_path)
    await open_publishing(user, character)
    await user.should_see('Step 1 of 2: Your creator key')
    user.find(marker='wizard-make-key').click()
    await user.should_see(marker='wizard-saved')
    set_value(user, 'wizard-saved', True)
    user.find(marker='wizard-key-next').click()
    await user.should_see('Step 2 of 2: Your character')


# --- the character's page: published by you, changed since ---------------------------------------------

def small_card(scenario='{{char}} sings.') -> bytes:
    """A card file: shared cards are checked (cards.check_shared_card), so it must be a real one."""
    from rpapp.cards import card_data, card_png
    c = new_character('Aria')
    c.scenario = scenario
    return card_png(card_data(c), None)


def scenario_field(user):
    return next(e for e in user.find(ui.textarea).elements if e.props.get('label') == 'Scenario')


async def test_published_by_you_and_changed_since(user, tmp_path, sharing, relay):
    sharing.create_identity()
    accept_notice(tmp_path)
    store, character = aria(tmp_path)
    await open_publishing(user, character)
    await user.should_see(marker='publish-name')
    user.find(marker='publish-publisher').type('Marie')
    set_value(user, 'publish-rating', 'sfw')
    set_value(user, 'publish-language', 'en')
    user.find(marker='publish-confirm').click()
    await user.should_see(marker='own-sharing', retries=SLOW)
    uuid = store.get(character.id).shared_uuid
    assert sharing.store.source(uuid).character_id == character.id  # (what it was published from)

    await user.open(f'/characters/{character.id}')  # (its page says so too)
    await user.should_see(marker='character-published', retries=SLOW)
    await user.should_see(marker='character-up-to-date', retries=SLOW)

    await user.open(f'/characters/{character.id}/edit')
    await user.should_see(marker='character-published', retries=SLOW)
    await user.should_see('"Aria the Wanderer"', retries=SLOW)
    await user.should_see(marker='character-up-to-date', retries=SLOW)

    scenario_field(user).set_value('{{char}} sings, and now she fights too.')  # (edited here)
    await user.should_see(marker='character-changed', retries=SLOW)
    await user.should_see('Edited since published: the published character isn\'t up to date.', retries=SLOW)
    scenario_field(user).set_value('{{char}} sings of old roads.')  # (as it was: up to date again)
    await user.should_see(marker='character-up-to-date', retries=SLOW)

    scenario_field(user).set_value('{{char}} sings, and fights.')
    await user.should_see(marker='character-publish-again', retries=SLOW)
    user.find(marker='character-publish-again').click()  # (straight to the form)
    await user.should_see(marker='publish-new-version', retries=SLOW)


LOOK = 80  # (Your publications looks again every 5 s)


async def test_your_publications_say_what_changed(user, tmp_path, sharing, relay):
    """The list says what a character's page says: changed since it was published (looked at again as the page
    stays open), with a link to it, to publish it again."""
    sharing.create_identity()
    accept_notice(tmp_path)
    store, character = aria(tmp_path)
    await open_publishing(user, character)
    await user.should_see(marker='publish-name')
    user.find(marker='publish-publisher').type('Marie')
    set_value(user, 'publish-rating', 'sfw')
    set_value(user, 'publish-language', 'en')
    user.find(marker='publish-confirm').click()
    await user.should_see(marker='own-sharing', retries=SLOW)
    event_id = store.get(character.id).shared_uuid  # (its row's, in the list)

    await user.open('/publications')
    await user.should_see(marker=f'character-{event_id}', retries=SLOW)
    await user.should_not_see(marker='badge-edited-since-published')
    user.find(marker='character-menu').click()
    await user.should_not_see(marker='menu-publish-again')

    grid = user.find(marker='published-list').elements.pop()
    character = store.get(character.id)
    character.scenario = '{{char}} sings, and now she fights too.'
    store.save(character)  # (edited elsewhere: another tab...)
    await user.should_see(marker='badge-edited-since-published', retries=LOOK)
    assert user.find(marker='published-list').elements.pop() is grid  # (its card drawn again, not the list)
    user.find(marker='character-menu').click()
    await user.should_see(marker='menu-publish-again')
    user.find(marker='menu-publish-again').click()  # (straight to the form)
    await user.should_see(marker='publish-new-version', retries=SLOW)
    user.find(marker='wizard-cancel').click()
    await user.should_not_see(marker='publish-dialog')

    user.find(marker='character-menu').click()
    user.find(marker='menu-open-the-character').click()  # (to its page: "Publish it again" there too)
    await user.should_see(marker='character-changed', retries=SLOW)

    character.scenario = '{{char}} sings of old roads.'  # (as it was: up to date again)
    store.save(character)
    await user.open('/publications')
    await user.should_see(marker=f'character-{event_id}', retries=SLOW)
    await user.should_not_see(marker='badge-edited-since-published')


async def test_published_before_fingerprints(user, tmp_path, sharing):
    """Published before the fingerprint was kept: the card file that would be published now, against the
    one that was."""
    from rpapp.cards import card_data, card_png
    from rpapp.ui.list_view import initials
    sharing.create_identity()
    store, character = aria(tmp_path)
    character.shared_uuid = str(uuids.uuid4())
    store.save(character)
    content = card_png(card_data(character, []), None, initials=initials(character.title))  # (as Export makes it)
    published = await sharing.publish(PublicationDraft(publisher_name='Marie', card_name='Aria'), content,
                                      card_uuid=character.shared_uuid)
    event_id = published.entry.uuid
    await user.open(f'/characters/{character.id}/edit')
    await user.should_see(marker='character-up-to-date', retries=SLOW)
    await user.open('/publications')
    await user.should_see(marker=f'character-{event_id}', retries=SLOW)
    await user.should_not_see(marker='badge-edited-since-published')

    character.summary = 'Changed outside the page.'
    store.save(character)
    await user.open(f'/characters/{character.id}/edit')
    await user.should_see(marker='character-changed', retries=SLOW)
    await user.open('/publications')
    await user.should_see(marker='badge-edited-since-published', retries=SLOW)


async def test_the_note_doesnt_jump(user, tmp_path, sharing, monkeypatch):
    """Edited: the note stays as it is while it's worked out again (not emptied, then drawn: the page jumped),
    and it's drawn again only if what it says changes."""
    import rpapp.ui.sharing_page as page
    from rpapp.cards import card_data, card_png
    from rpapp.ui.list_view import initials
    sharing.create_identity()
    store, character = aria(tmp_path)
    character.shared_uuid = str(uuids.uuid4())
    store.save(character)
    content = card_png(card_data(character, []), None, initials=initials(character.title))
    await sharing.publish(PublicationDraft(publisher_name='Marie', card_name='Aria'), content,
                          card_uuid=character.shared_uuid)
    shown_meanwhile = []
    real = page.changed_since

    def note_shown() -> bool:
        """What it says of the character (changed, or up to date): what went, then came back."""
        for marker in ('character-changed', 'character-up-to-date'):
            try:
                if user.find(marker=marker).elements:
                    return True
            except AssertionError:  # (none)
                pass
        return False

    async def slow(*args, **kwargs):
        answer = await real(*args, **kwargs)
        await asyncio.sleep(0.3)  # (as a big picture would take)
        shown_meanwhile.append(note_shown())
        return answer
    monkeypatch.setattr(page, 'changed_since', slow)

    await user.open(f'/characters/{character.id}/edit')
    await user.should_see(marker='character-up-to-date', retries=SLOW)
    shown_meanwhile.clear()  # (the page as it opened: no note yet, of course)
    scenario_field(user).set_value('{{char}} sings, and now she fights too.')
    await user.should_see(marker='character-changed', retries=SLOW)
    note = user.find(marker='character-changed').elements.pop()
    scenario_field(user).set_value('{{char}} sings, and fights.')  # (still changed: nothing drawn again)
    await until(lambda: len(shown_meanwhile) >= 2)
    await asyncio.sleep(0.2)
    assert shown_meanwhile and all(shown_meanwhile)
    assert user.find(marker='character-changed').elements.pop() is note


async def test_no_character_here(user, tmp_path, sharing):
    """Published from another computer (your key brought here), or its character deleted since: nothing said."""
    sharing.create_identity()
    store, character = aria(tmp_path)
    character.shared_uuid = str(uuids.uuid4())
    store.save(character)
    elsewhere = await publish(sharing, 'Juno')  # (no character here is that card)
    gone = await sharing.publish(PublicationDraft(publisher_name='Marie', card_name='Aria'), small_card(),
                                 card_uuid=character.shared_uuid, source=(character.id, 'its fingerprint then'))
    store.delete(character.id)
    await user.open('/publications')
    for p in (elsewhere.entry, gone.entry):
        await user.should_see(marker=f'character-{p.uuid}', retries=SLOW)
    await user.should_not_see(marker='badge-edited-since-published')


async def test_withdrawn_since(user, tmp_path, sharing):
    store, character = aria(tmp_path)
    character.shared_uuid = str(uuids.uuid4())
    store.save(character)
    await user.open(f'/characters/{character.id}/edit')
    await user.should_see('Description', retries=SLOW)
    await user.should_not_see(marker='character-published')

    sharing.create_identity()
    await sharing.publish(PublicationDraft(publisher_name='Marie', card_name='Aria'), small_card(),
                          card_uuid=character.shared_uuid, source=(character.id, 'its fingerprint then'))
    await sharing.withdraw([character.shared_uuid])
    await user.open(f'/characters/{character.id}/edit')
    await user.should_see(marker='character-published-withdrawn', retries=SLOW)
    await user.should_not_see(marker='character-changed')


async def test_no_publishing_where_sharing_cant_run(tmp_path, monkeypatch):
    monkeypatch.setattr('rpapp.ui.app.sharing_problem', lambda: 'a library it needs is missing (coincurve)')
    store, character = aria(tmp_path)
    async with user_simulation(build_root(tmp_path)) as user:
        await user.open(f'/characters/{character.id}/edit')
        await user.should_see(marker='menu-export')
        await user.should_not_see(marker='menu-publish')


def test_a_copy_is_another_card(tmp_path):
    store, character = aria(tmp_path)
    character.shared_uuid = str(uuids.uuid4())
    store.save(character)
    copy = store.duplicate(character)
    assert copy.shared_uuid == '' and copy.title == 'Aria the Wanderer (copy)'
    assert store.get(character.id).shared_uuid == character.shared_uuid


# --- My publications, and the page of a character of yours ----------------------------------------------

async def publish(sharing, title='Aria the Wanderer', content=b'', *, uuid=None):
    from rpapp.cards import card_data, card_png
    c = new_character(title)
    c.scenario = content.decode() or title
    return await sharing.publish(PublicationDraft(publisher_name='Marie', card_name=title), card_png(card_data(c), None),
                                 card_uuid=uuid or str(uuids.uuid4()))


async def test_your_catalog(user, sharing, relay, tmp_path):
    sharing.create_identity()
    published = await publish(sharing)
    await user.open('/publications')
    await user.should_see(marker='publications-profile', retries=SLOW)
    await user.should_see('1 character published', retries=SLOW)
    assert value_of(user, 'publications-name') == 'Marie'
    await user.should_see(marker=f'character-{published.entry.uuid}', retries=SLOW)
    await user.should_see('Your catalog is online · on its relay', retries=SLOW)
    link = await sharing.link()
    copy = user.find(marker='publications-copy-link').elements.pop()
    assert any(link in (listener.js_handler or '') for listener in copy._event_listeners.values())  # (to give out)
    assert cf.parse_link(link).publisher_key == sharing.identity().public_key

    save = user.find(marker='publications-save').elements.pop()
    assert not save.enabled  # (nothing edited)
    user.find(marker='publications-name').clear().type('Marie L.')
    user.find(marker='publications-about').type('I write bards.')
    assert save.enabled
    user.find(marker='publications-save').click()
    await user.should_see('Saved: your catalog\'s new version is on its way.', retries=SLOW)
    assert not save.enabled
    info = sharing.store.catalog(sharing.identity().public_key)
    assert (info.name, info.about) == ('Marie L.', 'I write bards.')
    assert SettingsStore(tmp_path).load().sharing.publisher_name == 'Marie L.'  # (next time's)


async def test_publish_a_character_from_my_publications(user, tmp_path, sharing, relay):
    """My publications › Publish a character: yours, in their folders (as for a chat's persona), searched through
    them all; its publishing popup; then the list, with it (the page stays), and it's marked published when
    choosing again."""
    sharing.create_identity()
    accept_notice(tmp_path)
    store, character = aria(tmp_path)
    for n in range(8):  # (enough for the search field)
        store.save(new_character(f'Extra {n}'))
    bards = FolderStore(tmp_path, 'characters', exists=store.exists).create('Bards')
    FolderStore(tmp_path, 'characters', exists=store.exists).put(character.id, bards.id)
    await user.open('/publications')
    await user.should_see(marker='published-no-cards', retries=SLOW)
    await user.should_not_see(marker='publications-publish')  # (offered once: by the empty list)
    user.find(marker='published-no-cards-publish-a-character').click()
    await user.should_see(marker='pick-dialog')
    await user.should_see(marker=f'picker-folder-{bards.id}')
    await user.should_not_see(marker=f'link-{character.id}')  # (in its folder, folded: not built yet)
    await user.should_see('Extra 0')  # (those in no folder: after the folders)
    user.find(marker='pick-dialog-search').type('nobody')
    await user.should_see(marker='pick-dialog-none')
    user.find(marker='pick-dialog-search').clear().type('wandering')  # (its summary's words too)
    await user.should_see(marker=f'link-{character.id}')
    with user.scope(marker=f'link-{character.id}'):
        await user.should_see('In Bards')
    user.find(marker=f'link-{character.id}').click()
    await user.should_see(marker='publish-name')
    user.find(marker='publish-publisher').type('Marie')
    set_value(user, 'publish-rating', 'sfw')
    set_value(user, 'publish-language', 'en')
    user.find(marker='publish-confirm').click()
    await user.should_see('Published "Aria the Wanderer" in your catalog', retries=SLOW)
    uuid = store.get(character.id).shared_uuid
    await user.should_see(marker=f'character-{uuid}', retries=SLOW)  # (still My publications: the list, with it)
    await user.should_see('1 character published')

    user.find(marker='publications-publish').click()
    await user.should_see(marker='pick-dialog')
    user.find(marker=f'picker-folder-{bards.id}').elements.pop().set_value(True)  # (opened: built now)
    with user.scope(marker=f'link-{character.id}'):
        await user.should_see('Published')


async def test_a_relay_added_in_settings(user, sharing, relay):
    """Your note goes to a relay added."""
    sharing.create_identity()
    await publish(sharing)
    await until(lambda: sharing.store.note(sharing.identity().public_key) is not None)
    async with FakeRelay() as new:
        await user.open('/settings')
        await user.should_see(marker='sharing-new-relay')
        user.find(marker='sharing-new-relay').type(new.url)
        user.find(marker='sharing-add-relay').click()
        await user.should_see(marker=f'relay-{new.url}', retries=SLOW)
        await until(lambda: any(e['kind'] == cf.KIND_NOTE for e in new.events.values()))


async def test_withdrawing(user, sharing, relay, tmp_path):
    sharing.create_identity()
    published = await publish(sharing)
    me = sharing.identity().public_key
    await user.open(f'/creator/{me}/{published.entry.uuid}')
    await user.should_see(marker='own-withdraw', retries=SLOW)
    user.find(marker='own-withdraw').click()
    await user.should_see(marker='confirm-dialog')
    with user.scope(marker='confirm-dialog'):
        user.find(kind=ui.button, content='Withdraw').click()
    await user.should_see('Withdrew "Aria the Wanderer"', retries=SLOW)
    await user.should_see(marker='published-no-cards', retries=SLOW)
    assert sharing.store.catalog_cards(me) == []
    assert published.entry.infohash not in sharing.session.sharing()
    assert not (tmp_path / 'sharing' / 'files' / published.entry.file_name).exists()


async def test_someone_elses_card_has_no_panel(user, sharing, relay):
    theirs = nostr.new_secret()
    entry = cf.CardEntry(uuid=str(uuids.uuid4()), title='Cass', published_name='Juno', published_at=1000,
                         rating='sfw', spec='chara_card_v2', sha256='ab' * 32, size=10, extension='png',
                         infohash='cd' * 20)
    catalog = cf.build_catalog(theirs, name='Juno', seq=2000, cards=[entry])
    sharing.store.open_catalog(catalog.publisher_key, catalog.catalog_key)
    sharing.store.save_catalog(catalog, infohash='ef' * 20, info=b'')
    sharing.create_identity()
    await user.open(f'/creator/{catalog.publisher_key}/{entry.uuid}')
    await user.should_see('by Juno', retries=SLOW)
    await user.should_not_see(marker='own-card')
    await user.should_see(marker='card-get')
    await user.should_see(marker='menu-block-this-creator')
