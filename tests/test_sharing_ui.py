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


# --- publishers, and following one --------------------------------------------------------------------

async def test_publishers_and_following_one(user, marie, tom):
    aria = await publish(marie, 'Aria the Wanderer', card_description='A wandering bard.', card_tags=('fantasy',))
    await publish(marie, 'Bram after Dark', content_rating='nsfw', card_tags=('romance',), language='fr')
    await marie.set_profile('Marie', 'I write bards.')
    await noted(marie, (await marie.own_catalog()).seq)
    await user.open('/')
    user.find(marker='nav-shared-cards').click()
    await user.should_see('Marie', retries=SLOW)       # (her note, found on the relay as the page opened)
    await user.should_see('I write bards.', retries=SLOW)
    await user.should_see('1 card (as their note says)', retries=SLOW)  # (NSFW hidden: Bram isn't counted)
    await user.should_see('NSFW cards hidden', retries=SLOW)
    user.find(marker=f'row-{marie.own_key()}').click()

    await user.should_see(marker='publisher-about', retries=SLOW)  # (their note, at once)
    await user.should_see('Their note says: 2 cards (1 SFW, 1 NSFW)', retries=SLOW)
    await user.should_see('Aria the Wanderer', retries=SLOW)  # (their catalog, once it's here)
    await user.should_not_see('Bram after Dark')
    await user.should_see('1 more card hidden by your settings', retries=SLOW)
    await user.should_see('Kept for 7 days', retries=SLOW)
    await wait_for(lambda: tom.picture_path(aria.entry.picture) is not None)
    user.find(marker='publisher-follow-button').click()
    await user.should_see('Following Marie', retries=SLOW)
    await user.should_see(marker='publisher-unfollow', retries=SLOW)
    assert (await tom.call(tom.store.catalog, marie.own_key())).followed

    await user.open('/shared?following=1')
    await user.should_see('Marie', retries=SLOW)
    await user.open('/shared/cards')
    await user.should_see('Aria the Wanderer', retries=SLOW)
    languages = user.find(marker='cards-language').elements.pop()
    assert languages.options == {'': 'Any language', 'en': 'English'}  # (those of the cards shown: Bram's hidden)
    await user.open('/shared/cards?q=nothing')
    await user.should_see('No card matches', retries=SLOW)
    await user.open('/shared/cards?language=de')
    await user.should_see('No card matches', retries=SLOW)
    assert user.find(marker='cards-language').elements.pop().value == 'de'


async def test_a_card_downloaded_and_its_new_version(user, marie, tom, tmp_path):
    aria = await publish(marie, 'Aria the Wanderer', card_tags=('fantasy',))
    await tom.refresh_notes()
    got = await tom.follow(marie.own_key())
    await wait_for(lambda: not got.running)
    await user.open(f'/shared/card/{marie.own_key()}/{aria.entry.uuid}')
    await user.should_see('Add it to your characters', retries=SLOW)
    await user.should_see(marker='card-picture', retries=SLOW)
    [chip] = user.find(marker='card-tag-fantasy').elements
    hints = [t.text for t in chip.parent_slot.parent.descendants()
             if isinstance(t, ui.tooltip) and t.props.get('target') == f'#{chip.html_id}']
    assert hints == ['Magic, other worlds, mythical creatures']  # (what the app's own tag means)
    user.find(marker='card-add').click()
    await user.should_see('Added as', retries=SLOW)
    characters = CharacterStore(tmp_path / 'tom').list()
    assert [c.title for c in characters] == ['Aria the Wanderer']
    character = characters[0]
    await user.open(f'/characters/{character.id}')
    await user.should_see('From a shared card by', retries=SLOW)
    await user.should_see(marker='character-shared-card', retries=SLOW)

    newer = await marie.publish(draft('Aria the Wanderer', card_description='Now with a lute.'),
                                card('Aria the Wanderer', scenario='Aria plays.'), card_uuid=aria.entry.uuid)
    await noted(marie, newer.catalog.seq)
    got = await tom.get_catalog(marie.own_key())
    await wait_for(lambda: not got.running)
    await user.open(f'/characters/{character.id}')
    await user.should_see('A newer version is out', retries=SLOW)
    await user.open(f'/shared/card/{marie.own_key()}/{aria.entry.uuid}')
    await user.should_see(marker='card-newer', retries=SLOW)
    await user.should_see('Download the new version', retries=SLOW)

    await marie.withdraw([aria.entry.uuid])
    await noted(marie, (await marie.own_catalog()).seq)
    got = await tom.get_catalog(marie.own_key())
    await wait_for(lambda: not got.running)
    await user.open(f'/characters/{character.id}')
    await user.should_see('Its publisher withdrew it', retries=SLOW)
    await user.open(f'/shared/card/{marie.own_key()}/{aria.entry.uuid}')
    await user.should_see('This card isn\'t in the catalog here', retries=SLOW)


async def test_blocking_and_unblocking(user, marie, tom):
    await publish(marie, 'Aria the Wanderer')
    await user.open('/shared')
    await user.should_see('Marie', retries=SLOW)
    await user.open(f'/shared/publisher/{marie.own_key()}')
    await user.should_see('Aria the Wanderer', retries=SLOW)
    user.find(marker='menu-block-this-publisher').click()
    await user.should_see(marker='confirm-dialog')
    with user.scope(marker='confirm-dialog'):
        user.find(kind=ui.button, content='Block').click()
    await user.should_see('Blocked Marie', retries=SLOW)
    await user.should_see('No publishers found yet', retries=SLOW)
    await user.open(f'/shared/publisher/{marie.own_key()}')
    await user.should_see('You blocked this publisher', retries=SLOW)
    await user.open('/settings')
    await user.should_see(marker='sharing-blocked', retries=SLOW)
    user.find(marker=f'unblock-{marie.own_key()}').click()
    await wait_for(lambda: tom.store.note(marie.own_key()) is not None)


async def test_following_by_link(user, marie, tom, relay):
    await publish(marie, 'Aria the Wanderer')
    link = await marie.link()
    relay.forget(kind=cf.KIND_NOTE)  # (found only by the link)
    await user.open('/shared')
    user.find(marker='shared-follow-link').click()
    await user.should_see(marker='link-dialog')
    user.find(marker='link-input').type('not a link')
    user.find(marker='link-follow').click()
    await user.should_see('That isn\'t a catalog link', retries=SLOW)
    set_value(user, 'link-input', link)
    user.find(marker='link-follow').click()
    await user.should_see(marker='publisher-about', retries=SLOW)
    await user.should_see('Aria the Wanderer', retries=SLOW)
    await user.should_see(marker='publisher-unfollow', retries=SLOW)


async def test_the_settings_choose_what_shows(user, marie, tom, tmp_path):
    await publish(marie, 'Aria the Wanderer', language='en')
    await publish(marie, 'Hana', language='fr', content_rating='nsfw')
    await user.open('/settings')
    await user.should_see(marker='sharing-languages', retries=SLOW)
    set_value(user, 'sharing-languages', ['fr'])
    set_value(user, 'sharing-nsfw', True)
    await wait_for(lambda: tom.filters.languages == ('fr',) and tom.filters.show_nsfw)
    await wait_for(lambda: SettingsStore(tmp_path / 'tom').load().sharing.languages == ['fr'])
    await user.should_see(marker='sharing-disk-space')
    await tom.refresh_notes()
    await user.open(f'/shared/publisher/{marie.own_key()}')
    await user.should_see('Hana', retries=SLOW)
    await user.should_not_see('Aria the Wanderer')
    await user.should_see('1 more card hidden by your settings', retries=SLOW)


async def test_hidden_tags_and_words(user, marie, tom, tmp_path):
    """Tags to hide, however they're written (by them, by you); words hidden in a card's name or summary, for the
    cards not tagged."""
    await publish(marie, 'Ghost', card_tags=('call-of-duty', 'male'))
    await publish(marie, 'Price', card_description='A captain, from Call of Duty.', card_tags=())
    await publish(marie, 'Aria the Wanderer', card_description='A wandering bard.')
    await tom.refresh_notes()
    await ready(await tom.follow(marie.own_key()))
    await user.open('/settings')
    await user.should_see(marker='sharing-hidden-tags', retries=SLOW)
    hidden = user.find(marker='sharing-hidden-tags')
    hidden.trigger('inputValue', 'CallOfDuty')
    await user.should_see(marker='sharing-hidden-tags-suggestion-call-of-duty')  # (theirs, but for its dashes)
    hidden.trigger('focusout')  # (kept as typed: it hides theirs all the same)
    await wait_for(lambda: SettingsStore(tmp_path / 'tom').load().sharing.hidden_tags == ['callofduty'])
    await wait_for(lambda: tom.filters.hidden_tags == ('callofduty',))
    set_value(user, 'sharing-hidden-words', ['call of duty'])
    await wait_for(lambda: tom.filters.hidden_words == ('call of duty',))
    await user.open('/shared/cards')
    await user.should_see('Aria the Wanderer', retries=SLOW)
    await user.should_not_see('Ghost')
    await user.should_not_see('Price')
    await user.should_see('1 tag hidden · 1 word hidden')


async def test_nobody_shares_their_catalog(user, marie, tom, apps):
    await publish(marie, 'Aria the Wanderer')
    await tom.refresh_notes()
    await marie.close()
    apps.all.remove(marie)
    tom.look_again = (60,)
    await user.open(f'/shared/publisher/{marie.own_key()}')
    await user.should_see(marker='publisher-about', retries=SLOW)
    await user.should_see('Nobody sharing it was found', retries=SLOW)
