"""Tags as they're typed (rpapp/tags.py): the app's own list (tags.json) and what's offered for what's typed."""
import pytest

from rpapp import tags as T
from rpapp.publishing import catalog_format as cf

LOCAL = [('call-of-duty', 12), ('callofduty', 3), ('simon-ghost-riley', 5), ('undertale', 4), ('fantasy', 30)]


def offered(typed, **more):
    return [(s.tag, s.near) for s in T.suggest(typed, local=more.pop('local', LOCAL), **more)]


def test_the_apps_own_tags():
    """Written as the format writes tags, each once (by key), each with a hint; the categories the publish dialog
    asks by are there."""
    tags = [t for c in T.categories() for t in c.tags]
    assert 100 <= len(tags) <= 150
    assert all(cf.normalize_tag(t.tag) == t.tag and len(t.tag) <= cf.MAX_CARD_TAG for t in tags)
    assert len({cf.tag_key(t.tag) for t in tags}) == len(tags)
    assert all(t.hint.strip() and len(t.hint) <= 80 for t in tags)
    assert [t.tag for t in T.category('gender').tags][:2] == ['female', 'male']
    assert {'any-pov', 'female-pov', 'male-pov'} <= {t.tag for t in T.category('pov').tags}
    assert T.hint('female') == 'The character is a woman'
    assert T.hint('Female POV') == 'Written for a user who plays a woman'  # (however it's spelled)
    assert T.hint('call-of-duty') == '' and T.known('original').category == 'card'


def test_what_is_offered_for_what_is_typed():
    assert offered('callofduty') == [('call-of-duty', False)]  # (the one it is, but for its dashes)
    assert offered('call of') == offered('duty') == [('call-of-duty', False)]  # (a start, a word's start)
    assert offered('fem')[:2] == [('female', False), ('female-pov', False)]  # (the app's own first)
    assert offered('fem', local=[('female-pov', 9)])[:2] == [('female', False), ('female-pov', False)]  # (fewer words)
    assert ('female', True) not in offered('male')  # (two letters apart: never offered for male)
    assert offered('calofduty') == [('call-of-duty', True)]  # (a letter away: only suggested)
    assert offered('fantasi') == [('fantasy', True)]
    assert offered('fantasy', taken=['Fantasy']) == [('dark-fantasy', False)]  # (not the one there already)
    assert offered('') == offered('!!') == []
    counted = T.suggest('call', local=LOCAL)[0]
    assert (counted.tag, counted.count, counted.hint) == ('call-of-duty', 15, '')  # (both spellings' cards)
    assert len(T.suggest('a', local=[(f'a{i}', 1) for i in range(20)])) == T.MAX_SUGGESTIONS


def test_the_tags_a_text_mentions():
    found = [s.tag for s in T.in_text('Simon "Ghost" Riley', 'From Call of Duty. A slow burn, in dark fantasy.',
                                      local=LOCAL)]
    assert found[0] == 'simon-ghost-riley' and set(found[1:3]) == {'call-of-duty', 'dark-fantasy'}  # (longest)
    assert 'slow-burn' in found
    assert 'fantasy' not in found and 'ghost' not in found  # (parts of longer ones found)
    assert 'call-of-duty' not in [s.tag for s in T.in_text('Call of Duty', local=LOCAL, taken=['callofduty'])]


@pytest.mark.parametrize('a, b, most, distance', [
    ('calofduty', 'callofduty', 2, 1), ('fantasi', 'fantasy', 1, 1), ('fnatasy', 'fantasy', 1, 1),  # (swapped)
    ('male', 'female', 1, None), ('abc', 'xyz', 2, None)])
def test_the_distance_between_tags(a, b, most, distance):
    assert T._distance(a, b, most) == distance
