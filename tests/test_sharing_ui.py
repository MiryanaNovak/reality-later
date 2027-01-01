"""The shared cards pages (rpapp/ui/sharing_page.py): publishers, a publisher's page, following, the cards of those
followed, a card's page, downloading, a character's note, blocking, following by link, the settings. Marie publishes
from an app of her own (no pages); the pages are Tom's. BitTorrent on 127.0.0.1 only, a relay of the tests' own."""
import asyncio
import time
import uuid as uuids

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

pytest.importorskip('coincurve', reason='coincurve (sharing cards) is installed for Python 3.13 and earlier')
pytest.importorskip('libtorrent', reason='libtorrent (sharing files) is installed for Python 3.13 and earlier')

from fake_relay import FakeRelay  # noqa: E402
from test_sharing import Apps, card, draft, noted, ready  # noqa: E402

from rpapp.characters import CharacterStore  # noqa: E402
from rpapp.conversations import ConversationStore  # noqa: E402
from rpapp.folders import FolderStore  # noqa: E402
from rpapp.personas import PersonaStore, new_persona  # noqa: E402
from rpapp.publishing import catalog_format as cf  # noqa: E402
from rpapp.settings import SettingsStore  # noqa: E402
from rpapp.ui.app import build_root  # noqa: E402

SLOW = 100  # (should_see's tries, 0.1 s apart: for what goes through the relay and BitTorrent)


@pytest.fixture
async def relay():
    async with FakeRelay() as fake:
        yield fake


@pytest.fixture
async def apps(tmp_path, relay):
    made = Apps(tmp_path, relay)
    yield made
    for app in made.all[:1]:  # (Marie's: Tom's is the pages', closed with them)
        await app.close()


@pytest.fixture
async def marie(apps):
    app = apps.make('marie')
    app.create_identity()
    return app


@pytest.fixture
async def tom(apps, marie):
    app = apps.make('tom')
    await apps.started()
    return app


@pytest.fixture
async def user(tmp_path, tom):
    async with user_simulation(build_root(tmp_path / 'tom', sharing=tom)) as user:
        yield user


async def publish(app, name, *, uuid=None, **more):
    made = await app.publish(draft(name, **more), card(name), card_uuid=uuid or str(uuids.uuid4()))
    await noted(app, made.catalog.seq)
    return made


async def wait_for(condition, timeout=20.0):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, 'never happened'
        await asyncio.sleep(0.05)


def set_value(user, marker, value):
    user.find(marker=marker).elements.pop().set_value(value)


# --- Discover, a creator's catalog, following them -----------------------------------------------------

async def test_discover_then_following(user, marie, tom):
    aria = await publish(marie, 'Aria the Wanderer', card_description='A wandering bard.', card_tags=('fantasy',))
    await publish(marie, 'Bram after Dark', content_rating='nsfw', card_tags=('romance',), language='fr')
    await marie.set_profile('Marie', 'I write bards.')
    await noted(marie, (await marie.own_catalog()).seq)
    await user.open('/')
    user.find(marker='nav-discover').click()
    await user.should_see(marker=f'creator-{marie.own_key()}', retries=SLOW)  # (her note, found as the page opened)
    await user.should_see('2 characters · published', retries=SLOW)  # (her total, whatever the filters)
    await user.should_see('its relay answered', retries=SLOW)
    await user.should_see('NSFW hidden', retries=SLOW)
    user.find(marker=f'creator-{marie.own_key()}').click()

    await user.should_see(marker='creator-about', retries=SLOW)  # (their note, at once)
    await user.should_see('I write bards.', retries=SLOW)
    await user.should_see('Aria the Wanderer', retries=SLOW)  # (their catalog, once it's here)
    await user.should_not_see('Bram after Dark')
    await user.should_see(marker='state-not-added', retries=SLOW)
    await wait_for(lambda: tom.picture_path(aria.entry.picture) is not None)
    user.find(marker='creator-follow').click()
    await user.should_see('Following Marie', retries=SLOW)
    await user.should_see(marker='creator-unfollow', retries=SLOW)
    assert (await tom.call(tom.store.catalog, marie.own_key())).followed

    await user.open('/discover')
    await user.should_see('You follow every creator found.', retries=SLOW)
    await user.open('/following')
    await user.should_see(marker='following-characters', retries=SLOW)
    await user.should_see('Aria the Wanderer', retries=SLOW)
    await user.should_see(marker='character-creator', retries=SLOW)  # (Marie, a link to her catalog)
    await user.should_not_see('Bram after Dark')
    set_value(user, 'following-view', 'creators')
    await user.should_see(marker='following-creators', retries=SLOW)
    await user.should_see(marker=f'creator-{marie.own_key()}', retries=SLOW)
    assert SettingsStore(tom.folder.parent).load().sharing.following_view == 'creators'  # (remembered)
    await user.open('/following?view=characters&q=nothing')
    await user.should_see('No character matches “nothing”.', retries=SLOW)
    user.find(marker='following-empty-clear-the-search').click()
    await user.should_see('Aria the Wanderer', retries=SLOW)


async def test_discover_says_why_it_is_empty(user, marie, tom, relay):
    await user.open('/discover')
    await user.should_see('No creators found yet.', retries=SLOW)
    await user.should_see(marker='discover-empty-follow-by-link')
    await publish(marie, 'Bram after Dark', content_rating='nsfw')
    user.find(marker='discover-reload').click()
    await user.should_see('Your filters hide the 1 creator found.', retries=SLOW)  # (NSFW hidden: her only one)
    user.find(marker='discover-empty-edit-the-filters').click()
    await user.should_see(marker='filter-dialog')
    set_value(user, 'filter-nsfw', True)
    await user.should_see(marker=f'creator-{marie.own_key()}', retries=SLOW)
    await user.should_see('NSFW shown', retries=SLOW)
    user.find(marker='filter-done').click()
    set_value(user, 'discover-search', 'nobody')
    await user.should_see('No creator matches “nobody”.', retries=SLOW)


async def test_tags_search_and_block(user, marie, tom, tmp_path):
    """A click on a tag searches for it; a right click (a long press) says what it means, and blocks it."""
    await publish(marie, 'Aria the Wanderer', card_tags=('fantasy', 'female'))
    await publish(marie, 'Cass', card_tags=('sci-fi',))
    await tom.refresh_notes()
    await ready(await tom.follow(marie.own_key()))
    await user.open('/following')
    await user.should_see('Aria the Wanderer', retries=SLOW)
    user.find(kind=ui.chip, content='#female').trigger('contextmenu')
    await user.should_see('The character is a woman', retries=SLOW)  # (its hint)
    user.find(marker='menu-block-this-tag').click()
    await user.should_see('Blocked #female', retries=SLOW)
    await wait_for(lambda: SettingsStore(tmp_path / 'tom').load().sharing.hidden_tags == ['female'])
    await user.should_see('1 tag blocked', retries=SLOW)
    await user.should_not_see('Aria the Wanderer', retries=SLOW)
    user.find(kind=ui.chip, content='#sci-fi').click()
    await wait_for(lambda: user.find(marker='following-search').elements.pop().value == 'sci-fi')
    await user.should_see('Cass', retries=SLOW)


async def test_a_character_downloaded_and_its_new_version(user, marie, tom, tmp_path):
    aria = await publish(marie, 'Aria the Wanderer', card_tags=('fantasy',))
    await tom.refresh_notes()
    got = await tom.follow(marie.own_key())
    await wait_for(lambda: not got.running)
    await user.open(f'/creator/{marie.own_key()}/{aria.entry.uuid}')
    await user.should_see('Add it to your characters', retries=SLOW)
    await user.should_see(marker='card-picture', retries=SLOW)
    user.find(marker='card-add').click()
    await user.should_see('Added as', retries=SLOW)
    characters = CharacterStore(tmp_path / 'tom').list()
    assert [c.title for c in characters] == ['Aria the Wanderer']
    character = characters[0]
    await user.open('/following')
    await user.should_see(marker='state-added', retries=SLOW)
    await user.open(f'/characters/{character.id}')
    await user.should_see('From a shared character by', retries=SLOW)
    await user.should_see(marker='character-shared-card', retries=SLOW)
    with tom.store._write():  # (had 10 s ago, looked at 5 s ago, once Following has said it was looked at: not in
        tom.store._db.execute('UPDATE cards SET added_at = added_at - 10, updated_at = updated_at - 10 '
                              'WHERE publisher = ?', (marie.own_key(),))  # the second its new version comes)
    tom.store.set_seen(marie.own_key(), at=int(time.time()) - 5)

    newer = await marie.publish(draft('Aria the Wanderer', card_description='Now with a lute.'),
                                card('Aria the Wanderer', scenario='Aria plays.'), card_uuid=aria.entry.uuid)
    await noted(marie, newer.catalog.seq)
    got = await tom.get_catalog(marie.own_key())
    await wait_for(lambda: not got.running)
    await user.open(f'/characters/{character.id}')
    await user.should_see('A newer version is out', retries=SLOW)
    await user.open('/following')
    await user.should_see(marker='state-newer-version', retries=SLOW)
    await user.should_see(marker='badge-updated', retries=SLOW)
    await user.open(f'/creator/{marie.own_key()}/{aria.entry.uuid}')
    await user.should_see(marker='card-newer', retries=SLOW)
    await user.should_see('Download the new version', retries=SLOW)

    await marie.withdraw([aria.entry.uuid])
    await noted(marie, (await marie.own_catalog()).seq)
    got = await tom.get_catalog(marie.own_key())
    await wait_for(lambda: not got.running)
    await user.open(f'/characters/{character.id}')
    await user.should_see('Its creator withdrew it', retries=SLOW)
    await user.open(f'/creator/{marie.own_key()}/{aria.entry.uuid}')
    await user.should_see('This character isn\'t in the catalog here', retries=SLOW)


async def test_a_new_version_replaces_the_character_or_is_kept_too(user, marie, tom, tmp_path):
    """Download the new version ▾: Replace the character you have (in place: its conversations, folder... kept;
    asked first once you edited it) or Keep both (another character)."""
    aria = await publish(marie, 'Aria the Wanderer')
    await tom.refresh_notes()
    got = await tom.follow(marie.own_key())
    await wait_for(lambda: not got.running)
    page = f'/creator/{marie.own_key()}/{aria.entry.uuid}'
    await user.open(page)
    await user.should_see(marker='card-add', retries=SLOW)
    user.find(marker='card-add').click()
    await user.should_see('Added as', retries=SLOW)
    store = CharacterStore(tmp_path / 'tom')
    [character] = store.list()
    bards = FolderStore(tmp_path / 'tom', 'characters', exists=store.exists).create('Bards')
    FolderStore(tmp_path / 'tom', 'characters', exists=store.exists).put(character.id, bards.id)
    mira = new_persona('Mira')
    PersonaStore(tmp_path / 'tom').save(mira)
    chat = ConversationStore(tmp_path / 'tom').start(character, mira)

    async def new_version(scenario: str):
        made = await marie.publish(draft('Aria the Wanderer', card_description=f'{scenario} (new)'),
                                   card('Aria the Wanderer', scenario=scenario), card_uuid=aria.entry.uuid)
        await noted(marie, made.catalog.seq)
        got = await tom.get_catalog(marie.own_key())
        await wait_for(lambda: not got.running)
        return made

    second = await new_version('Aria plays the lute.')
    user.navigate.to('/characters')  # (elsewhere, then back: built again)
    await user.should_see(marker='new-folder')
    user.navigate.to(page)
    await user.should_see(marker='card-newer', retries=SLOW)
    with user.scope(marker='card-replace'):
        await user.should_see('Replace "Aria the Wanderer"')
        await user.should_see('Its conversations go on with the new version.')
    user.find(marker='card-replace').click()  # (not edited: no question)
    await user.should_see('Replaced "Aria the Wanderer" by its new version', retries=SLOW)
    await user.should_not_see(marker='card-newer', retries=SLOW)
    await user.should_see('Added as', retries=SLOW)
    [replaced] = store.list()  # (the same character, updated in place)
    assert replaced.id == character.id and replaced.scenario == 'Aria plays the lute.'
    assert FolderStore(tmp_path / 'tom', 'characters', exists=store.exists).get(bards.id).members == [character.id]
    assert [c.id for c in ConversationStore(tmp_path / 'tom').list()] == [chat.id]
    records = tom.store.downloads(character_id=character.id)
    assert [r.sha256 for r in records] == [second.entry.sha256]  # (the version it was: forgotten)
    await user.open(f'/characters/{character.id}')
    await user.should_see(marker='character-not-edited', retries=SLOW)

    replaced.scenario = 'Aria sings, my way.'  # (edited since: Replace asks first)
    store.save(replaced)
    await new_version('Aria dances.')
    await user.open(page)
    await user.should_see(marker='card-newer', retries=SLOW)
    with user.scope(marker='card-replace'):
        await user.should_see('You edited it: your changes will be lost.')
    user.find(marker='card-replace').click()
    await user.should_see(marker='confirm-dialog')
    await user.should_see('You edited it since you downloaded it: your changes will be lost.')
    with user.scope(marker='confirm-dialog'):
        user.find(kind=ui.button, content='Cancel').click()
    await user.should_not_see(marker='confirm-dialog')
    assert store.get(character.id).scenario == 'Aria sings, my way.'  # (nothing replaced)

    user.find(marker='card-keep-both').click()
    await wait_for(lambda: len(store.list()) == 2)
    assert sorted(c.scenario for c in store.list()) == ['Aria dances.', 'Aria sings, my way.']


async def test_blocking_and_unblocking(user, marie, tom):
    await publish(marie, 'Aria the Wanderer')
    await user.open('/discover')
    await user.should_see(marker=f'creator-{marie.own_key()}', retries=SLOW)
    await user.open(f'/creator/{marie.own_key()}')
    await user.should_see('Aria the Wanderer', retries=SLOW)
    user.find(marker='menu-block-this-creator').click()
    await user.should_see(marker='confirm-dialog')
    with user.scope(marker='confirm-dialog'):
        user.find(kind=ui.button, content='Block').click()
    await user.should_see('Blocked Marie', retries=SLOW)
    await user.should_see('No creators found yet.', retries=SLOW)
    await user.open(f'/creator/{marie.own_key()}')
    await user.should_see('You blocked this creator.', retries=SLOW)
    await user.open('/following')
    user.find(marker='filter-button').click()
    await user.should_see(marker='filter-dialog')
    user.find(marker='filter-blocked-creators').click()
    await user.should_see(marker='blocked-list', retries=SLOW)
    user.find(marker=f'unblock-{marie.own_key()}').click()
    await user.should_see('Unblocked Marie', retries=SLOW)
    await wait_for(lambda: tom.store.note(marie.own_key()) is not None)
    await user.should_see('You haven\'t blocked any creator.', retries=SLOW)


async def test_following_by_link(user, marie, tom, relay):
    await publish(marie, 'Aria the Wanderer')
    link = await marie.link()
    relay.forget(kind=cf.KIND_NOTE)  # (found only by the link)
    await user.open('/following')
    await user.should_see('You don\'t follow any creator yet.', retries=SLOW)
    user.find(marker='following-follow-link').click()
    await user.should_see(marker='link-dialog')
    user.find(marker='link-input').type('not a link')
    user.find(marker='link-follow').click()
    await user.should_see('That isn\'t a creator\'s link', retries=SLOW)
    set_value(user, 'link-input', link)
    user.find(marker='link-follow').click()
    await user.should_see(marker='creator-about', retries=SLOW)
    await user.should_see('Aria the Wanderer', retries=SLOW)
    await user.should_see(marker='creator-unfollow', retries=SLOW)


async def test_the_filters_choose_what_shows(user, marie, tom, tmp_path):
    """One popup, for Discover, Following and every catalog: NSFW, the languages, blocked tags however they're
    written, blocked terms for the characters not tagged."""
    await publish(marie, 'Aria the Wanderer', language='en', card_description='A wandering bard.')
    await publish(marie, 'Hana', language='fr', content_rating='nsfw')
    await publish(marie, 'Ghost', card_tags=('call-of-duty', 'male'))
    await publish(marie, 'Price', card_description='A captain, from Call of Duty.', card_tags=())
    await tom.refresh_notes()
    await ready(await tom.follow(marie.own_key()))
    await user.open(f'/creator/{marie.own_key()}')
    await user.should_see('Aria the Wanderer', retries=SLOW)
    user.find(marker='filter-button').click()
    await user.should_see(marker='filter-dialog')
    set_value(user, 'filter-nsfw', True)
    await user.should_see('Hana', retries=SLOW)
    hidden = user.find(marker='filter-blocked-tags')
    hidden.trigger('inputValue', 'CallOfDuty')
    await user.should_see(marker='filter-blocked-tags-suggestion-call-of-duty')  # (theirs, but for its dashes)
    hidden.trigger('focusout')  # (kept as typed: it blocks theirs all the same)
    await wait_for(lambda: SettingsStore(tmp_path / 'tom').load().sharing.hidden_tags == ['callofduty'])
    set_value(user, 'filter-blocked-terms', ['call of duty'])
    await wait_for(lambda: tom.filters.hidden_words == ('call of duty',))
    set_value(user, 'filter-languages', ['fr'])
    await wait_for(lambda: tom.filters.languages == ('fr',) and tom.filters.show_nsfw)
    user.find(marker='filter-done').click()
    await user.should_see('NSFW shown · French only · 1 tag blocked · 1 term blocked', retries=SLOW)
    await user.should_see('Hana', retries=SLOW)
    with user.scope(marker='creator-characters'):
        await user.should_not_see('NSFW')  # (not said on its card: it shows only to those who chose to see it)
    # As a card of the Characters page (theme.py): golden, its summary in the room left, cut by rpFitCards
    grid = user.find(marker='creator-characters').elements.pop()
    cards = [e for e in grid.descendants() if 'character-card' in e.classes]
    assert cards and all('golden' in card.classes for card in cards)
    for card in cards:
        summaries = [e for e in card.descendants() if 'character-card-summary' in e.classes]
        assert all(any('grid-card-body' in a.classes for a in summary.ancestors()) for summary in summaries)
    for name in ('Aria the Wanderer', 'Ghost', 'Price'):
        await user.should_not_see(name)
    await user.open('/following')
    await user.should_see('NSFW shown · French only · 1 tag blocked · 1 term blocked', retries=SLOW)  # (the same)
    set_value(user, 'following-search', 'aria')
    await user.should_see('Your filters hide all 1 character.', retries=SLOW)


async def test_followed_creators_hidden_by_the_filters(user, marie, tom):
    """A followed creator the filters leave nothing of isn't out of sight for good: the page says so."""
    await publish(marie, 'Bram after Dark', content_rating='nsfw')
    await tom.refresh_notes()
    await ready(await tom.follow(marie.own_key()))
    await user.open('/following?view=creators')
    await user.should_see('Your filters hide all 1 creator you follow.', retries=SLOW)
    user.find(marker='following-show-hidden').click()
    await user.should_see(marker='following-hidden-creators', retries=SLOW)
    await user.should_see('Hidden by your filters', retries=SLOW)


async def test_nobody_shares_their_catalog(user, marie, tom, apps):
    await publish(marie, 'Aria the Wanderer')
    await tom.refresh_notes()
    await marie.close()
    apps.all.remove(marie)
    tom.look_again = (60,)
    await user.open(f'/creator/{marie.own_key()}')
    await user.should_see(marker='creator-about', retries=SLOW)
    await user.should_see('Nobody sharing their catalog was found yet', retries=SLOW)


async def test_the_old_routes_lead_on(user, marie, tom):
    await publish(marie, 'Aria the Wanderer')
    await user.open('/shared')
    await user.should_see(marker=f'creator-{marie.own_key()}', retries=SLOW)
    await user.open('/shared/cards')
    await user.should_see(marker='following-view', retries=SLOW)
    await user.open(f'/shared/publisher/{marie.own_key()}')
    await user.should_see(marker='creator-about', retries=SLOW)
    await user.open('/published')
    await user.should_see(marker='publications-no-key', retries=SLOW)


async def test_settings_keep_the_technical_part(user, tom):
    await user.open('/settings')
    await user.should_see(marker='sharing-disk-space', retries=SLOW)
    await user.should_see(marker='sharing-relays')
    for gone in ('sharing-nsfw', 'sharing-languages', 'sharing-hidden-tags', 'sharing-hidden-words',
                 'sharing-publisher-name', 'sharing-key', 'sharing-blocked'):
        await user.should_not_see(marker=gone)
