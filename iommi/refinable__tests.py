import re
from copy import copy

import pytest
from django.template import Template

from iommi import (
    Form,
    Fragment,
    Header,
    Page,
)
from iommi.declarative.dispatch import dispatch
from iommi.declarative.namespace import Namespace
from iommi.declarative.with_meta import with_meta
from iommi.refinable import Prio, Refinable, RefinableMembers, RefinableObject, RefinableStack, prefixes, refinable
from tests.helpers import req


def test_i_stil_med2():
    f = RefinableStack(foo__call_target__cls=Header)
    f = f._refine(
        Prio.refine,
        foo=Fragment(),
    )
    assert str(f.as_stack()) == str(
        [
            ('base', {'foo__call_target__cls': Header}),
            ('refine', {'foo': Fragment()}),
        ]
    )
    f.get('foo').refine_done()


def test_empty():
    class MyRefinableObject(RefinableObject):
        def __init__(self, a, x=None, **kwargs):
            self.a = a
            self.x = x
            super().__init__(**kwargs)

    my_refinable = MyRefinableObject(17, x=42)
    assert my_refinable.a == 17
    assert my_refinable.x == 42
    assert my_refinable.iommi_namespace.as_namespace() == Namespace()


def test_refinable():
    class MyRefinableObject(RefinableObject):
        def __init__(self, a, x=None, **kwargs):
            self.a = a
            self.x = x
            super().__init__(**kwargs)

        b = Refinable()

    my_refinable = MyRefinableObject(17, x=42, b=4711)
    assert my_refinable.a == 17
    assert my_refinable.x == 42
    assert my_refinable.iommi_namespace.as_namespace() == Namespace(b=4711)


def test_with_meta():
    class MyRefinableObject(RefinableObject):
        a = Refinable()
        b = Refinable()

        class Meta:
            a = 1
            b__c = 3

    my_refinable = MyRefinableObject(b=2)
    assert my_refinable.refine_done().iommi_namespace.as_namespace() == Namespace(a=1, b=2)
    assert my_refinable.get_meta() ==Namespace(a=1, b__c=3)
    assert my_refinable.get_meta_flat() ==dict(a=1, b__c=3)

def test_with_dispatch():
    class MyRefinableObject(RefinableObject):
        a = Refinable()
        b = Refinable()

        @dispatch(a=1)
        def __init__(self, **kwargs):
            super().__init__(**kwargs)

    my_refinable = MyRefinableObject(b=2)
    assert my_refinable.iommi_namespace.as_namespace() == Namespace(a=1, b=2)


def test_refine():
    class MyRefinableObject(RefinableObject):
        a = Refinable()

    my_refinable = MyRefinableObject(a=17)
    assert my_refinable.iommi_namespace.as_namespace() == Namespace(a=17)

    my_refined_namespacey = my_refinable.refine(a=42)
    assert my_refined_namespacey.iommi_namespace.as_namespace() == Namespace(a=42)
    assert isinstance(my_refined_namespacey, MyRefinableObject)


@pytest.mark.parametrize(
    'path, result',
    [
        ('', []),
        ('foo', ['foo']),
        ('foo__bar', ['foo', 'foo__bar']),
        ('foo__bar__boink', ['foo', 'foo__bar', 'foo__bar__boink']),
    ],
)
def test_prefixes(path, result):
    assert list(prefixes(path)) == result


class Fruit(RefinableObject):
    taste: str = Refinable()
    color: str = Refinable()


class Basket(RefinableObject):
    fruits: dict[str, Fruit] = RefinableMembers()


def test_refine_recursive():
    basket = Basket(fruits__banana=Fruit(color='yellow'))
    basket = basket.refine(fruits__banana__taste='good').refine_done()
    banana = basket.fruits.banana.refine_done()

    assert banana.color == 'yellow'
    assert banana.taste == 'good'
    assert str(basket.iommi_namespace.as_stack()) == (
        "[('base', {'fruits__banana': <Fruit color=yellow>}), ('refine', {'fruits__banana__taste': 'good'})]"
    )


def test_refine_recursive_defaults():
    basket = Basket(fruits__banana=Fruit(color='yellow'))
    basket = basket.refine_defaults(
        fruits__banana__color='blue',
        fruits__banana__taste='good',
    ).refine_done()
    banana = basket.fruits.banana.refine_done()

    assert banana.color == 'yellow'
    assert banana.taste is None  # Shadowed by the wholesale overwrite by Fruit
    assert str(basket.iommi_namespace.as_stack()) == (
        "["
        "('refine_defaults', {'fruits__banana__color': 'blue', 'fruits__banana__taste': 'good'}), "
        "('base', {'fruits__banana': <Fruit color=yellow>})"
        "]"
    )


def test_refine_recursive_defaults2():
    basket = Basket(fruits__banana=Fruit(color='yellow'))
    basket = basket.refine_defaults(
        fruits__banana=Fruit(
            color='blue',
            taste='good',
        ),
    ).refine_done()
    banana = basket.fruits.banana.refine_done()

    assert banana.taste is None
    assert banana.color == 'yellow'
    assert str(basket.iommi_namespace.as_stack()) == (
        "["
        "('refine_defaults', {'fruits__banana': <Fruit color=blue taste=good>}), "
        "('base', {'fruits__banana': <Fruit color=yellow>})"
        "]"
    )


def test_refine_recursive_2():
    basket = Basket(fruits__banana=Fruit(color='yellow'))
    basket = basket.refine(
        fruits__banana=Fruit(
            color='blue',
            taste='good',
        ),
    ).refine_done()
    banana = basket.fruits.banana.refine_done()

    assert banana.color == 'blue'
    assert banana.taste == 'good'
    assert str(basket.iommi_namespace.as_stack()) == (
        "["
        "('base', {'fruits__banana': <Fruit color=yellow>}), "
        "('refine', {'fruits__banana': <Fruit color=blue taste=good>})"
        "]"
    )


def test_refine_defaults():
    class MyRefinableObject(RefinableObject):
        a = Refinable()

    my_refined_refinable = MyRefinableObject().refine_defaults(a=42)
    assert my_refined_refinable.iommi_namespace.as_namespace() == Namespace(a=42)

    my_refinable = MyRefinableObject(a=17)
    assert my_refinable.iommi_namespace.as_namespace() == Namespace(a=17)

    my_refined_refinable = my_refinable.refine_defaults(a=42)
    assert my_refined_refinable.iommi_namespace.as_namespace() == Namespace(a=17)


def test_refine_fail_on_call_target():
    class MyRefinableObject(RefinableObject):
        a = Refinable()

    MyRefinableObject().refine(a=17).refine_done()

    with pytest.raises(TypeError) as e:
        MyRefinableObject().refine(b=17).refine_done()
    assert str(e.value) == (
        'MyRefinableObject object has no refinable attribute(s): "b".\nAvailable attributes:\n    a\n'
    )

    with pytest.raises(TypeError) as e:
        MyRefinableObject().refine(call_target=lambda **_: None).refine_done()
    assert str(e.value) == (
        'MyRefinableObject object has no refinable attribute(s): "call_target".\nAvailable attributes:\n    a\n'
    )


def test_done_refine():
    class MyRefinableObject(RefinableObject):
        a = Refinable()

    my_namespacey = MyRefinableObject(a=42)
    my_namespacey = my_namespacey.refine_done()

    assert my_namespacey.a == 42


def test_no_double_done_refine():
    with pytest.raises(AssertionError) as e:
        RefinableObject().refine_done().refine_done()
    assert 'refine_done() already invoked on' in str(e.value)


def test_refined_namespace():
    base = RefinableStack(a=1, b=2)
    refined = base._refine(Prio.refine, b=3)
    assert refined.as_namespace() == Namespace(a=1, b=3)


def test_refined_defaults():
    base = RefinableStack(a=1, b=2)
    refined = base._refine(Prio.refine_defaults, b=3, c=4)
    assert refined.as_namespace() == Namespace(a=1, b=2, c=4)


def test_refined_as_stack():
    namespace = RefinableStack(a=1)
    namespace = namespace._refine(Prio.refine, b=2)
    namespace = namespace._refine(Prio.refine_defaults, c=3)
    namespace = namespace._refine(Prio.refine, d=4)
    namespace = namespace._refine(Prio.refine_defaults, e=5)
    assert namespace.as_namespace() == dict(a=1, b=2, c=3, d=4, e=5)
    assert namespace.as_stack() == [
        ('refine_defaults', {'c': 3}),
        ('refine_defaults', {'e': 5}),  # Later defaults now shadow earlier defaults
        ('base', {'a': 1}),
        ('refine', {'b': 2}),
        ('refine', {'d': 4}),
    ]


def test_refine_done_not_mutating():
    o = RefinableObject()
    result = o.refine_done()
    assert o.is_refine_done is False
    assert result.is_refine_done is True


def test_subclass_override():
    class MyRefinable(RefinableObject):
        @staticmethod
        @refinable
        def foo():
            return 'MyRefinable'

    assert MyRefinable(foo=lambda: 'from argument').refine_done().foo() == 'from argument'
    assert MyRefinable().refine_done().foo() == 'MyRefinable'

    class MySubclass(MyRefinable):
        @staticmethod
        @refinable
        def foo():
            return 'MySubclass'

    assert MySubclass(foo=lambda: 'from argument').refine_done().foo() == 'from argument'
    assert MySubclass().refine_done().foo() == 'MySubclass'

    class MySubclass(MyRefinable):
        # Somewhat unexpected the base class refinable shadows the subclass override if the override is not decorated
        # @refinable
        @staticmethod
        def foo():
            return 'MySubclass'

    # Still refinable
    assert MySubclass(foo=lambda: 'from argument').refine_done().foo() == 'from argument'
    # But the default is from the base class having the @refinable decorator
    assert MySubclass().refine_done().foo() == 'MyRefinable'
    # assert MySubclass().refine_done().foo() == 'MySubclass'


def test_check_attribute_existence():
    with pytest.raises(
        TypeError,
        match=(
            'Fruit object has no refinable attribute\\(s\\): "smell".\n'
            'Available attributes:\n'
            '    color\n'
            '    taste\n'
        ),
    ):
        Fruit(smell=17)


def test_no_add_init_kwargs():
    class MyRefinable(RefinableObject):
        a = Refinable()

        class Meta:
            a = 17

    assert MyRefinable(a=42).refine_done().a == 42
    assert MyRefinable().refine_done().a == 17

def test_with_meta_merge():
    class MyRefinable(RefinableObject):
        a = Refinable()

        class Meta:
            a__foo = 17

    assert MyRefinable(a__bar=42).refine_done().a == dict(foo=17, bar=42)

def test_fragment_in_fields():
    class MyForm(Form):
        class Meta:
            fields__foo__after = 0

    form = MyForm(
        fields__foo=Fragment(
            template=Template(
                "I see a black moon rising",
            )
        )
    )
    assert "I see a black moon rising" in form.bind(request=req("get")).__html__()

def test_refinable_stack_lazy_resolution():
    """_refine() must not trigger resolution; first .get() resolves and caches."""
    from iommi.refinable import RefinableStack

    stack = RefinableStack(a=1)
    stack2 = stack._refine(Prio.refine, b=2)
    stack3 = stack2._refine(Prio.refine_defaults, a=99)  # lower prio, loses

    # No resolution has happened yet
    assert object.__getattribute__(stack3, '_resolved') is None

    # First access triggers resolution
    assert stack3.get('a') == 1   # Prio.refine wins over Prio.refine_defaults
    assert stack3.get('b') == 2

    # Subsequent access uses cache
    resolved_id = id(object.__getattribute__(stack3, '_resolved'))
    _ = stack3.get('a')
    assert id(object.__getattribute__(stack3, '_resolved')) == resolved_id


def test_refinable_stack_get_last_set():
    stack = RefinableStack(a=1)._refine(Prio.style, a=2, b=3)

    assert stack.get_last_set('a') == 1  # Prio.base wins over Prio.style
    assert stack.get_last_set('b') == 3
    assert stack.get_last_set('c') is None
    assert stack.get_last_set('c', 4) == 4
    assert object.__getattribute__(stack, '_resolved') is None

    stack.set('a', 5)
    assert stack.get_last_set('a') == 5


def test_refine_refinable_object_merged_in_from_a_dict():
    class Inner(RefinableObject):
        a = Refinable()

    # The dict is merged into the existing namespace for x, so the Inner object ends up
    # where the next layer refines it, and that refinement should get the layer's prio
    stack = RefinableStack(x__other=1)
    stack = stack._refine(Prio.member, x=dict(inner=Inner()))
    stack = stack._refine(Prio.member, x__inner__a=2)

    inner = stack.get('x').inner
    assert inner.iommi_namespace.as_stack() == [('member', {'a': 2})]


def test_copy():
    obj = RefinableObject()
    obj.foo = 1

    copied = copy(obj)

    assert copied is not obj
    assert type(copied) is RefinableObject
    assert vars(copied) == vars(obj)
    copied.foo = 2
    assert obj.foo == 1


def test_with_meta_warning():
    @with_meta
    class MyPage(Page):
        class Meta:
            extra__banana=17

    with pytest.warns(Warning) as records:
        p = MyPage().refine_done()

    assert (
        re.match(
            r'RefinableObject .* should not merge class Meta attributes into the constructor invocation. '
            r'Drop @with_meta decorator.',
            str(records[0].message)
        )
    )

    assert p.extra.banana == 17


def test_copy_of_a_refinable():
    class MyRefinable(Refinable):
        pass

    original = MyRefinable()
    original.foo = ['foo']

    result = copy(original)
    assert type(result) is MyRefinable
    assert result is not original
    assert result.foo is original.foo

    result.bar = 'bar'
    assert not hasattr(original, 'bar')
