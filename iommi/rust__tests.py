import sys

import pytest
from django.conf import LazySettings
from django.test import override_settings

from iommi import rust
from iommi.base import (
    items,
    keys,
    values,
)
from iommi.declarative.namespace import (
    EMPTY,
    Namespace,
    setdefaults_path,
)
from iommi.evaluate import (
    evaluate,
    evaluate_as_needed,
    evaluate_as_needed_recursively,
    evaluate_member,
    evaluate_members,
    evaluate_strict,
    get_signature,
    signature_from_kwargs,
)
from iommi.refinable import flatten_items
from iommi.struct import (
    Struct,
    merged,
)


def test_load_is_off_by_default(settings):
    del settings.IOMMI_EXPERIMENTAL_RUST
    assert rust._load() == (None, 'off')


def test_load_when_settings_are_not_configured(monkeypatch):
    monkeypatch.delenv('DJANGO_SETTINGS_MODULE', raising=False)
    monkeypatch.setattr('django.conf.settings', LazySettings())
    assert rust._load() == (None, 'settings not configured')


@override_settings(IOMMI_EXPERIMENTAL_RUST=True)
def test_load_warns_when_the_extension_is_not_available(monkeypatch):
    monkeypatch.setitem(sys.modules, 'iommi._rust', None)
    with pytest.warns(RuntimeWarning, match='the native extension of iommi is not available'):
        assert rust._load() == (None, 'not available')


def test_the_setting_decides_what_is_loaded(settings):
    if settings.IOMMI_EXPERIMENTAL_RUST:
        assert rust.status == 'on'
        assert rust.native is not None
        assert evaluate is rust.native.evaluate
        assert rust.python_implementations['iommi.evaluate.evaluate'].__module__ == 'iommi.evaluate'
    else:
        assert rust.status == 'off'
        assert rust.native is None
        assert rust.python_implementations == {}
        assert evaluate.__module__ == 'iommi.evaluate'


def test_accelerate_does_nothing_without_the_extension(monkeypatch):
    monkeypatch.setattr(rust, 'native', None)

    def merged():
        pass  # pragma: no cover

    module_globals = dict(__name__='foo', merged=merged)
    rust.accelerate(module_globals, 'merged')
    assert module_globals['merged'] is merged


def test_accelerate_replaces_functions_and_keeps_the_python_implementation(monkeypatch):
    def native_merged():
        pass  # pragma: no cover

    def merged():
        pass  # pragma: no cover

    monkeypatch.setattr(rust, 'native', Struct(merged=native_merged))
    monkeypatch.setattr(rust, 'python_implementations', {})

    module_globals = dict(__name__='foo', merged=merged)
    rust.accelerate(module_globals, 'merged')
    assert module_globals['merged'] is native_merged
    assert rust.python_implementations == {'foo.merged': merged}


@override_settings(IOMMI_EXPERIMENTAL_RUST=True)
@pytest.mark.parametrize('status', ['off', 'settings not configured'])
def test_check_setting_warns_when_the_setting_was_not_seen_at_import(monkeypatch, status):
    monkeypatch.setattr(rust, 'status', status)
    with pytest.warns(RuntimeWarning, match='it was not set when iommi was imported'):
        rust.check_setting()


@pytest.mark.parametrize(
    'setting, status',
    [
        (True, 'on'),
        (True, 'not available'),  # this got its own warning at import
        (False, 'off'),
    ],
)
def test_check_setting_is_silent_when_the_setting_was_seen(monkeypatch, settings, setting, status):
    settings.IOMMI_EXPERIMENTAL_RUST = setting
    monkeypatch.setattr(rust, 'status', status)
    rust.check_setting()


# The tests below pass with and without the extension. They are for the cases where the native code has
# a path of its own: what it delegates back to python, and what it must not do differently.


class LazyItems(dict):
    # Like MemberBinder: items() gives something else than the contents of the dict
    def items(self):
        return [(k, lambda v=v, **_: v * 2) for k, v in dict.items(self)]

    def keys(self):
        return [k.upper() for k in dict.keys(self)]

    def values(self):
        return [v * 3 for v in dict.values(self)]


def test_items_keys_values_use_the_methods_of_the_type():
    d = LazyItems(a=1)
    assert [(k, v()) for k, v in items(d)] == [('a', 2)]
    assert keys(d) == ['A']
    assert values(d) == [3]

    for container in [dict(a=1), Struct(a=1), Namespace(a=1)]:
        assert list(items(container)) == [('a', 1)]
        assert list(keys(container)) == ['a']
        assert list(values(container)) == [1]


def test_evaluate_as_needed_uses_the_items_of_the_type():
    assert evaluate_as_needed(LazyItems(a=1, b=2), dict(x=1)) == dict(a=2, b=4)


def test_evaluate_as_needed():
    d = Namespace(
        static=lambda **_: 'not called',
        callback=lambda x, **_: x + 1,
        value=7,
        ignored=lambda **_: 1 / 0,
        nested=Namespace(callback=lambda x, **_: x + 2),
    )
    object.__setattr__(d, '_static_items', {'static'})

    result = evaluate_as_needed(d, dict(x=1), ignore=('ignored', 'nested'))
    assert not isinstance(result, Namespace)
    assert result == dict(static=d.static, callback=2, value=7)
    assert list(result) == ['static', 'callback', 'value']

    result = evaluate_as_needed_recursively(d, dict(x=1), ignore=('ignored',))
    assert type(result) is Namespace
    assert result == dict(static=d.static, callback=2, value=7, nested=dict(callback=3))
    assert type(result.nested) is Namespace

    # The source is untouched
    assert callable(d.callback)
    assert callable(d.nested.callback)


def test_evaluate_as_needed_with_ignore_by_keyword_and_other_containers():
    d = dict(a=lambda x, **_: x, b=2)
    assert evaluate_as_needed(d, kwargs=dict(x=1), ignore=['b']) == dict(a=1)
    assert evaluate_as_needed(d, dict(x=1), {'a'}) == dict(b=2)
    assert evaluate_as_needed(d=d, kwargs=dict(x=1)) == dict(a=1, b=2)


def test_evaluate_with_the_special_parameters():
    def f(x):
        return x + 1

    assert evaluate(f, x=1) == 2
    assert evaluate(f, __signature='x', x=1) == 2
    assert evaluate(f, __signature='y', x=1) is f
    assert evaluate(f, y=1) is f
    assert evaluate(f, __strict=False, y=1) is f
    with pytest.raises(AssertionError, match="didn't resolve it into a value but strict mode was active"):
        evaluate(f, __strict=True, y=1)
    with pytest.raises(AssertionError, match="didn't resolve it into a value but strict mode was active"):
        evaluate_strict(f, y=1)

    def catch_all(**_):
        return 'called'

    assert evaluate(catch_all, x=1) == 'called'
    assert evaluate(catch_all, __match_empty=False, x=1) is catch_all
    assert evaluate_strict(catch_all, x=1) == 'called'
    assert evaluate_strict(catch_all, __match_empty=True, x=1) == 'called'

    assert evaluate(7, x=1) == 7
    assert evaluate_strict(7) == 7
    assert evaluate_strict(Namespace(a=1), x=1) == Namespace(a=1)
    assert evaluate_strict(Namespace(call_target=f), x=1) == 2


def test_evaluate_member_and_members():
    class Foo:
        _refinables_dynamic = dict(a=None, b=None)

        def __init__(self):
            self.a = lambda x, **_: x + 1
            self.b = 'static'
            self.c = lambda **_: 'not dynamic'

    foo = Foo()
    evaluate_members(foo, x=1)
    assert (foo.a, foo.b) == (2, 'static')
    assert callable(foo.c)

    evaluate_member(foo, 'c', x=1)
    assert foo.c == 'not dynamic'

    foo.c = lambda y: y
    evaluate_member(foo, 'c', False, x=1)
    assert callable(foo.c)
    with pytest.raises(AssertionError):
        evaluate_member(foo, 'c', x=1)


def test_signatures():
    def f(a, b=1, **kwargs):
        pass  # pragma: no cover

    class Callable:
        def __call__(self, x):
            pass  # pragma: no cover

    class Sub(Callable):
        pass

    assert get_signature(f) == 'a|b|*'
    assert get_signature(f) == 'a|b|*'
    # The cached signature of a base class must not be used for a subclass
    assert get_signature(Callable) == '||'
    assert get_signature(Sub) == '||'
    assert '__iommi_declarative_signature' in vars(Sub)

    assert signature_from_kwargs(dict(b=1, a=2)) == 'a,b'
    assert signature_from_kwargs({}) == ''
    assert signature_from_kwargs(LazyItems(b=1, a=2)) == 'A,B'


def test_setdefaults_path():
    def f():
        pass  # pragma: no cover

    class MyNamespace(Namespace):
        pass

    target = dict(a__b=1, call=f, sub__y=2, empty=EMPTY)
    result = setdefaults_path(
        target,
        dict(a__c=2, call__x=1, sub=MyNamespace(x=1)),
        dict(a__c=3, a__d=4),
        e__f__g=5,
        empty__h=6,
    )
    assert result is target
    assert target == dict(
        # The keys of the target stay, the merged namespace is added to it
        a__b=1,
        sub__y=2,
        a=dict(b=1, c=2, d=4),
        call=dict(call_target=f, x=1),
        sub=dict(x=1, y=2),
        e=dict(f=dict(g=5)),
        empty=dict(h=6),
    )
    assert type(target['a']) is Namespace
    assert type(target['sub']) is MyNamespace
    assert target['empty'] is not EMPTY

    with pytest.raises(TypeError):
        setdefaults_path()
    with pytest.raises(TypeError):
        setdefaults_path(dict(), 'not a dict')


def test_merged():
    assert merged() == Struct()
    assert type(merged()) is Struct

    result = merged(dict(a=1), Struct(b=2), a=3)
    assert not isinstance(result, Struct)
    assert result == dict(a=3, b=2)

    result = merged(Struct(a=1), dict(b=2), [('c', 3)])
    assert type(result) is Struct
    assert result == dict(a=1, b=2, c=3)

    result = merged(Namespace(a__b=1), dict(a__c=2))
    assert type(result) is Namespace
    assert result == dict(a=dict(b=1, c=2))


def test_flatten_items():
    ns = Namespace(a__b__c=1, a__d=2, e=Namespace(), f=dict(g=3))
    assert list(flatten_items(ns)) == [('a__b__c', 1), ('a__d', 2), ('e', Namespace()), ('f', dict(g=3))]
    assert list(flatten_items({})) == []


def test_a_namespace_that_contains_itself_is_a_recursion_error():
    ns = Namespace(a=1)
    dict.__setitem__(ns, 'myself', ns)

    with pytest.raises(RecursionError):
        list(flatten_items(ns))

    with pytest.raises(RecursionError):
        evaluate_as_needed_recursively(ns, dict(x=1))
