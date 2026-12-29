import itertools
from textwrap import dedent
from unittest import mock

import pytest

from iommi import (
    Column,
    Field,
    Form,
    Fragment,
    Menu,
    MenuItem,
    Style,
    Table,
    register_style,
)
from iommi._web_compat import Template
from iommi.base import (
    items,
    keys,
)
from iommi.declarative import declarative
from iommi.declarative.dispatch import dispatch
from iommi.declarative.namespace import (
    EMPTY,
    Namespace,
)
from iommi.evaluate import evaluate_strict
from iommi.member import (
    bind_members,
    refine_done_members,
)
from iommi.page import (
    Page,
)
from iommi.refinable import (
    EvaluatedRefinable,
    Refinable,
    RefinableMembers,
    SpecialEvaluatedRefinable,
    evaluated_refinable,
)
from iommi.shortcut import (
    superinvoking_classmethod,
    with_defaults,
)
from iommi.struct import Struct
from iommi.traversable import (
    Traversable,
    build_long_path_by_path,
)
from tests.helpers import (
    Basket,
    Box,
    Fruit,
    python_implementations_only,
    req,
    verify_html,
)
from tests.models import TFoo


def test_traverse():
    bar = Basket(
        fruits=dict(
            baz=Fruit(),
            buzz=Fruit(),
        ),
    )
    foo = Box(
        items__bar=bar,
    )
    root = Box(
        _name='root',
        items__foo=foo,
    ).refine_done()

    expected = {
        '': '',
        'foo': 'items/foo',
        'bar': 'items/foo/items/bar',
        'baz': 'items/foo/items/bar/fruits/baz',
        'buzz': 'items/foo/items/bar/fruits/buzz',
    }
    actual = build_long_path_by_path(root)
    assert items(actual) == items(expected)
    assert len(keys(actual)) == len(set(keys(actual)))


@pytest.mark.django_db
def test_traverse_on_iommi():
    class MyPage(Page):
        header = Fragment()
        some_form = Form(
            fields=Namespace(
                fisk=Field(),
            )
        )
        some_other_form = Form(
            fields=Namespace(
                fjomp=Field(),
                fisk=Field(),
            )
        )
        a_table = Table(
            model=TFoo,
            columns=Namespace(
                columns=Column(),
                fusk=Column(attr='b', filter__include=True),
            ),
        )

    page = MyPage().refine_done()
    actual = build_long_path_by_path(page)
    assert actual == {
        '': 'parts/header',
        'a_table': 'parts/a_table',
        'a_table/columns': 'parts/a_table/columns/columns',
        'a_table/fusk': 'parts/a_table/columns/fusk',
        'a_table/tbody': 'parts/a_table/endpoints/tbody',
        'actions': 'parts/a_table/outer/children/actions',
        'advanced': 'parts/a_table/query/advanced',
        'bulk_container': 'parts/a_table/bulk_container',
        'columns': 'parts/a_table/query/form/fields/columns',
        'columns/config': 'parts/a_table/query/form/fields/columns/endpoints/config',
        'columns/help': 'parts/a_table/query/form/fields/columns/help',
        'columns/input': 'parts/a_table/query/form/fields/columns/input',
        'columns/label': 'parts/a_table/query/form/fields/columns/label',
        'columns/non_editable_input': 'parts/a_table/query/form/fields/columns/non_editable_input',
        'columns/validate': 'parts/a_table/query/form/fields/columns/endpoints/validate',
        'config': 'parts/some_form/fields/fisk/endpoints/config',
        'csv': 'parts/a_table/endpoints/csv',
        'container': 'parts/a_table/container',
        'errors': 'parts/a_table/query/endpoints/errors',
        'fisk': 'parts/some_form/fields/fisk',
        'fisk/config': 'parts/some_other_form/fields/fisk/endpoints/config',
        'fisk/help': 'parts/some_other_form/fields/fisk/help',
        'fisk/input': 'parts/some_other_form/fields/fisk/input',
        'fisk/label': 'parts/some_other_form/fields/fisk/label',
        'fisk/non_editable_input': 'parts/some_other_form/fields/fisk/non_editable_input',
        'fisk/validate': 'parts/some_other_form/fields/fisk/endpoints/validate',
        'fjomp': 'parts/some_other_form/fields/fjomp',
        'fjomp/config': 'parts/some_other_form/fields/fjomp/endpoints/config',
        'fjomp/help': 'parts/some_other_form/fields/fjomp/help',
        'fjomp/input': 'parts/some_other_form/fields/fjomp/input',
        'fjomp/label': 'parts/some_other_form/fields/fjomp/label',
        'fjomp/non_editable_input': 'parts/some_other_form/fields/fjomp/non_editable_input',
        'fjomp/validate': 'parts/some_other_form/fields/fjomp/endpoints/validate',
        'form': 'parts/a_table/query/form',
        'form_container': 'parts/a_table/query/form_container',
        'freetext_search': 'parts/a_table/query/form/fields/freetext_search',
        'freetext_search/config': 'parts/a_table/query/form/fields/freetext_search/endpoints/config',
        'freetext_search/help': 'parts/a_table/query/form/fields/freetext_search/help',
        'freetext_search/input': 'parts/a_table/query/form/fields/freetext_search/input',
        'freetext_search/label': 'parts/a_table/query/form/fields/freetext_search/label',
        'freetext_search/non_editable_input': 'parts/a_table/query/form/fields/freetext_search/non_editable_input',
        'freetext_search/validate': 'parts/a_table/query/form/fields/freetext_search/endpoints/validate',
        'fusk': 'parts/a_table/query/form/fields/fusk',
        'fusk/config': 'parts/a_table/query/form/fields/fusk/endpoints/config',
        'fusk/help': 'parts/a_table/query/form/fields/fusk/help',
        'fusk/input': 'parts/a_table/query/form/fields/fusk/input',
        'fusk/label': 'parts/a_table/query/form/fields/fusk/label',
        'fusk/non_editable_input': 'parts/a_table/query/form/fields/fusk/non_editable_input',
        'fusk/validate': 'parts/a_table/query/form/fields/fusk/endpoints/validate',
        'h_tag': 'parts/a_table/outer/children/h_tag',
        'help': 'parts/some_form/fields/fisk/help',
        'incremental_js': 'parts/a_table/assets/incremental_js',
        'incremental_page': 'parts/a_table/endpoints/incremental_page',
        'input': 'parts/some_form/fields/fisk/input',
        'label': 'parts/some_form/fields/fisk/label',
        'header': 'parts/a_table/header',
        'load_more': 'parts/a_table/parts/page/load_more',
        'non_editable_input': 'parts/some_form/fields/fisk/non_editable_input',
        'outer': 'parts/a_table/outer',
        'outer/container': 'parts/a_table/outer/children/container',
        'outer/query': 'parts/a_table/outer/children/query',
        'page': 'parts/a_table/parts/page',
        'query': 'parts/a_table/query',
        'query/columns': 'parts/a_table/query/filters/columns',
        'query/fusk': 'parts/a_table/query/filters/fusk',
        'query_form_toggle_script': 'parts/a_table/query/advanced/assets/query_form_toggle_script',
        'retry': 'parts/a_table/parts/page/retry',
        'row': 'parts/a_table/row',
        'select': 'parts/a_table/columns/select',
        'some_form': 'parts/some_form',
        'some_other_form': 'parts/some_other_form',
        'some_other_form/fisk': 'parts/some_other_form/fields/fisk',
        'submit': 'parts/a_table/query/form/actions/submit',
        'table_js_select_all': 'parts/a_table/assets/table_js_select_all',
        'table_tag_wrapper': 'parts/a_table/table_tag_wrapper',
        'tbody': 'parts/a_table/tbody',
        'text': 'parts/a_table/container/children/text',
        'toggle': 'parts/a_table/query/advanced/toggle',
        'validate': 'parts/some_form/fields/fisk/endpoints/validate',
        'iommi_css': 'parts/a_table/query/assets/iommi_css',
    }
    assert len(actual.values()) == len(set(actual.values()))
    page = page.bind(request=req('get'))

    assert page.iommi_path == ''
    assert page.parts.header.iommi_path == 'header'
    assert page.parts.some_form.fields.fisk.iommi_path == 'fisk'
    assert page.parts.some_other_form.fields.fisk.iommi_path == 'some_other_form/fisk'
    assert page.parts.a_table.query.form.iommi_path == 'form'
    assert page.parts.a_table.query.form.fields.fusk.iommi_path == 'fusk'
    assert page.parts.a_table.columns.fusk.iommi_path == 'a_table/fusk'
    assert page._name == 'root'
    assert set(keys(page.iommi_evaluate_parameters())) == {'traversable', 'page', 'params', 'request', 'user'}


def test_evil_names_that_work():
    class EvilPage(Page):
        name = Fragment()
        parent = Fragment()
        path = Fragment()

    assert EvilPage().bind(request=req('get')).render_to_response().status_code == 200


def test_evil_names():
    class ErrorMessages(Page):
        bind = Fragment()
        iommi_style = Fragment()
        iommi_path = Fragment()
        iommi_dunderpath = Fragment()
        on_bind = Fragment()
        own_evaluate_parameters = Fragment()
        get_request = Fragment()

    with pytest.raises(Exception) as e:
        ErrorMessages().refine_done()

    assert (
        str(e.value)
        == 'The names bind, get_request, iommi_path, iommi_style, on_bind, own_evaluate_parameters are reserved by iommi, please pick other names'
    )


def test_dunder_path_is_fully_qualified_and_skipping_root():
    banana = Fruit()
    basket = Basket(fruits__banana=banana)
    root = basket.bind(request=None)

    assert root.iommi_path == ''

    assert root.iommi_bound_members().fruits.iommi_bound_members().banana.iommi_path == 'banana'
    assert root.iommi_bound_members().fruits.iommi_bound_members().banana.iommi_dunder_path == 'fruits__banana'


def test_evaluated_refinable_function():
    class Foo(Traversable):
        @staticmethod
        @evaluated_refinable
        def foo(**_):
            return 1

    f = Foo().bind(request=None)
    assert f.foo == 1


def test_extra_evaluated():
    class Foo(Traversable):
        extra_evaluated = Refinable()

        def own_evaluate_parameters(self):
            return dict(x=3)

    f = Foo(extra_evaluated__foo=lambda x, **_: x).bind(request=None)
    assert f.extra_evaluated.foo == 3


def test_attrs_evaluated():
    class Foo(Traversable):
        attrs = Refinable()

        def own_evaluate_parameters(self):
            return dict(x=3)

    f = Foo(attrs__foo=lambda x, **_: x).bind(request=None)
    assert f.attrs.foo == 3


def test_instance_in_eval_args():
    class Foo(Traversable):
        bar = EvaluatedRefinable()

    f = Foo(bar=lambda traversable, **_: traversable).bind(request=None)
    assert f.bar == f


def test_initial_setup():
    t = Traversable()
    assert t.iommi_name() is None
    assert t.iommi_parent() is None
    assert t._is_bound is False
    assert t.get_request() is None
    assert t.iommi_evaluate_parameters() is None


def test_traversable_repr():
    banana = Fruit(_name='banana')
    basket = Basket(_name='basket', fruits__banana=banana)

    assert repr(basket) == '<tests.helpers.Basket basket>'
    assert repr(banana) == '<tests.helpers.Fruit banana>'

    basket = basket.bind(request=None)

    assert repr(basket) == "<tests.helpers.Basket basket (bound) members:['fruits']>"
    assert (
        repr(basket._bound_members.fruits) == "<iommi.member.Members fruits (bound) path:<no path> members:['banana']>"
    )


def test_apply_style_not_affecting_definition(settings):
    with register_style('my_style', Style(Fragment__attrs__class__foo=True)), register_style(
        'other_style',
        Style(Fragment__attrs__class__bar=True),
    ):
        definition = Fragment()

        settings.IOMMI_DEFAULT_STYLE = 'my_style'
        fragment = definition.bind(request=None)
        assert fragment.attrs['class'] == dict(foo=True)

        settings.IOMMI_DEFAULT_STYLE = 'other_style'
        fragment = definition.bind(request=None)
        assert fragment.attrs['class'] == dict(bar=True)


def test_apply_style_not_affecting_definition_2():
    with register_style(
        'foo_style',
        Style(
            MenuItem__attrs__class__foo=True,
            MenuItem__active_class='active',
        ),
    ), register_style(
        'bar_style',
        Style(
            MenuItem__attrs__class__bar=True,
            MenuItem__active_class='active',
        ),
    ):

        class MyPage(Page):
            menu = Menu(sub_menu=dict(root=MenuItem()))

        class OtherPage(Page):
            menu = MyPage.menu

        page = MyPage(iommi_style='foo_style').bind(request=req('get'))
        assert page.parts.menu.sub_menu.root.attrs['class'] == dict(foo=True)

        page = OtherPage(iommi_style='bar_style').bind(request=req('get'))
        assert page.parts.menu.sub_menu.root.attrs['class'] == dict(bar=True)


def test_get_config():
    with register_style(
        'fruit_style',
        Style(
            Fruit__attrs__class__style=True,
        ),
    ):

        class FruitBase(Traversable):
            attrs = Refinable()

            @dispatch(
                attrs__class__fruit_base=True,
            )
            def __init__(self, **kwargs):
                super(FruitBase, self).__init__(**kwargs)

            @classmethod
            @with_defaults(
                attrs__class__fruit_shortcut_base=True,
            )
            def fruit_shortcut(cls, **kwargs):
                return cls(**kwargs)

        class Fruit(FruitBase):
            @dispatch(
                attrs__class__fruit=True,
            )
            def __init__(self, **kwargs):
                super(Fruit, self).__init__(**kwargs)

            @classmethod
            @superinvoking_classmethod
            @with_defaults(
                attrs__class__fruit_shortcut=True,
            )
            def fruit_shortcut(cls, super_classmethod=None, **kwargs):
                return super_classmethod(**kwargs)

        @declarative(Fruit, 'fruits', add_init_kwargs=False)
        class BasketBase(Traversable):
            fruits: dict = RefinableMembers()

            class Meta:
                fruits__banana__attrs__class__basket_base = True

            @dispatch(
                fruits=EMPTY,
            )
            def __init__(self, **kwargs):
                super(BasketBase, self).__init__(**kwargs)

            def on_refine_done(self):
                refine_done_members(
                    self,
                    name='fruits',
                    members_from_namespace=self.fruits,
                    members_from_declared=self.get_declared('fruits'),
                    cls=Fruit,
                )

            def on_bind(self) -> None:
                bind_members(self, name='fruits')

        class Basket(BasketBase):
            class Meta:
                fruits__banana__attrs__class__basket = True
                iommi_style = 'fruit_style'

        class MyBasket(Basket):
            banana = Fruit.fruit_shortcut(
                attrs__class__my_basket_fruit_invoke=True,
            )

        basket = MyBasket(fruits__banana__attrs__class__my_basket_invoke=True).bind(request=None)

        assert sorted(set(basket.fruits.banana.attrs['class'].keys())) == sorted(
            {
                'fruit',
                'fruit_base',
                'style',
                'basket',
                'basket_base',
                'my_basket_invoke',
                'fruit_shortcut',
                'fruit_shortcut_base',
                'my_basket_fruit_invoke',
            }
        )


class MyCallbackTraversable(Traversable):
    def own_evaluate_parameters(self):
        return dict(a=1)


def test_invoke_callback():
    t = MyCallbackTraversable().bind()

    def callback(**kwargs):
        return kwargs

    assert t.invoke_callback(callback, b=2) == dict(
        a=1,
        b=2,
        params=Struct(),
        request=None,
        user=None,
        traversable=t,
    )


def test_invoke_callback_error_message_lambda():
    t = Traversable().bind()
    with pytest.raises(TypeError) as e:
        t.invoke_callback(lambda a: None, b=2)

    assert (
        str(e.value)
        == dedent('''
        TypeError when invoking callback lambda found at: `t.invoke_callback(lambda a: None, b=2)`.
        Keyword arguments:
            b
            params
            request
            root
            traversable
            user
    ''').strip()
    )


def test_invoke_callback_error_message_function():
    def broken_callback(a):
        pass

    t = Traversable().bind()
    with pytest.raises(TypeError) as e:
        t.invoke_callback(broken_callback)

    actual = str(e.value)
    expected = 'TypeError when invoking callback iommi.traversable__tests.broken_callback.\nKeyword arguments:\n    params\n    request\n    root\n    traversable\n    user'
    assert actual == expected


def test_invoke_callback_transparent_type_error():
    def broken_callback(**_):
        raise TypeError('not modified')

    t = Traversable().bind()
    with pytest.raises(TypeError) as e:
        t.invoke_callback(broken_callback)

    assert str(e.value) == 'not modified'


@python_implementations_only
@mock.patch('iommi.evaluate.evaluate_strict')
def test_only_evaluate_callbacks(mock_evaluate_strict):
    counter = itertools.count()

    def side_effect(func_or_value, __signature=None, __match_empty=True, **kwargs):
        assert callable(func_or_value)
        next(counter)
        return evaluate_strict(
            func_or_value,
            __signature=__signature,
            __match_empty=__match_empty,
            **kwargs,
        )

    mock_evaluate_strict.side_effect = side_effect

    class Foo(Traversable):
        extra_evaluated = Refinable()

    f = Foo(
        extra_evaluated__foo=lambda **_: 'banana',
        extra_evaluated__bar='apple',
    ).bind()

    assert f.extra_evaluated == dict(bar='apple', foo='banana')

    assert next(counter) == 1


def test_attribute_non_evaluation():
    class MyTraversable(Traversable):
        color = Refinable()
        taste = EvaluatedRefinable()
        smell = SpecialEvaluatedRefinable()

    my_instance = MyTraversable(
        color='red',
        taste='sour',
        smell='foul',
    ).bind()

    assert my_instance.color == 'red'
    assert my_instance.taste == 'sour'
    assert my_instance.smell == 'foul'


def test_attribute_evaluation():
    class MyTraversable(Traversable):
        color = Refinable()
        taste = EvaluatedRefinable()
        smell = SpecialEvaluatedRefinable()

    my_callbacky_instance = MyTraversable(
        color=lambda **_: 'red',
        taste=lambda **_: 'sour',
    ).bind()
    assert callable(my_callbacky_instance.color)
    assert my_callbacky_instance.taste == 'sour'


def test_attribute_evaluation_special_handling():
    class MySpecialEvaluatingTraversable(Traversable):
        smell = SpecialEvaluatedRefinable()

        def on_bind(self):
            self.smell = self.smell()

    my_special_evaluated_instance = MySpecialEvaluatingTraversable(
        smell=lambda **_: 'foul',
    ).bind()
    assert my_special_evaluated_instance.smell == 'foul'


def test_attribute_evaluation_missed_special_handling():
    class MyTraversable(Traversable):
        smell = SpecialEvaluatedRefinable()

    with pytest.raises(AssertionError):
        MyTraversable(
            smell=lambda **_: 'foul',
        ).bind()


def test_extra_params():
    class MyPage(Page):
        class Meta:
            @staticmethod
            def extra_params(x, **_):
                return dict(y=x + 1)

        content = Template('x={{params.x}} y={{params.y}}')

    view = MyPage().as_view()
    response = view(req('get'), x=17)

    verify_html(
        actual_html=response.content.decode(),
        find=dict(name='body'),
        # language=HTML
        expected_html='''
            <body>
                x=17 y=18
            </body>
        ''',
    )


def test_extra_params_params():
    my_request = req('get')

    class MyPage(Page):
        class Meta:
            @staticmethod
            def extra_params(request, foo, **_):
                assert request is my_request
                assert foo == 17
                return {}

    MyPage().as_view()(my_request, foo=17)


def test_extra_params_missing_return_value():
    with pytest.raises(AssertionError) as e:
        Page(extra_params=lambda **_: None).as_view()(req('get'))
    assert str(e.value) == 'extra_params needs to return a dict with additional parameters'


def test_request_in_evaluate_parameters():
    my_request = req('get')
    was_called = False

    def callback(request, **_):
        nonlocal was_called
        was_called = True
        assert request is my_request
        return ''

    Page(title=callback).bind(request=my_request)
    assert was_called


def test_user_in_evaluate_parameters():
    my_request = req('get')
    my_request.user = object()
    was_called = False

    def callback(user, **_):
        nonlocal was_called
        was_called = True
        assert user is my_request.user
        return ''

    Page(title=callback).bind(request=my_request)
    assert was_called


def test_params_gets_expanded_during_evaluate():
    my_request = req('get')
    was_called = False

    def callback(request, foo, **_):
        nonlocal was_called
        was_called = True
        assert request is my_request
        assert foo == 17
        return ''

    Page(title=callback).as_view()(my_request, foo=17)
    assert was_called


def test_evaluated_refinable_respects_order():
    class MyRefinableObject(Traversable):
        a = EvaluatedRefinable()
        b = EvaluatedRefinable()
        c = EvaluatedRefinable()
        d = EvaluatedRefinable()
        e = EvaluatedRefinable()
        f = EvaluatedRefinable()

    order = []

    def register(name):
        nonlocal order
        order.append(name)

    MyRefinableObject(
        a=lambda **_: register('a'),
        b=lambda **_: register('b'),
        c=lambda **_: register('c'),
        d=lambda **_: register('d'),
        e=lambda **_: register('e'),
        f=lambda **_: register('f'),

    ).bind()

    assert order == [
        'a',
        'b',
        'c',
        'd',
        'e',
        'f',
    ]


def test_iommi_bound_members_before_bind_asserts():
    from iommi import Part

    with pytest.raises(AssertionError) as e:
        Part().iommi_bound_members()

    assert str(e.value) == 'Not bound yet'


def test_repr_of_unnamed_part():
    from iommi import Part

    assert repr(Part()) == '<iommi.part.Part>'


def test_trace_worst_offenders_registers_candidate():
    from iommi import traversable
    from iommi.traversable import trace_worst_offenders

    assert 'apply_style' in traversable.worst_offenders_candidates

    def my_traced_function_for_test():
        return 7

    traced = trace_worst_offenders(my_traced_function_for_test)
    assert traced() == 7
    assert 'my_traced_function_for_test' in traversable.worst_offenders_candidates
    traversable.worst_offenders_candidates.discard('my_traced_function_for_test')


@pytest.fixture
def current_request():
    from iommi.thread_locals import set_current_request

    def set_request(request):
        set_current_request(request)
        return request

    yield set_request
    set_current_request(None)


def test_trace_worst_offenders_counts_the_callers_of_the_traced_function(current_request):
    from iommi.traversable import trace_worst_offenders

    @trace_worst_offenders
    def my_traced_function_for_test(x):
        return x + 1

    try:
        request = current_request(req('get', _iommi_func_worst_offender='my_traced_function_for_test'))
        assert my_traced_function_for_test(1) == 2
        assert my_traced_function_for_test(2) == 3
        assert list(request._iommi_func_worst_offender.values()) == [2]

        request = current_request(req('get', _iommi_func_worst_offender='another_function'))
        assert my_traced_function_for_test(1) == 2
        assert not hasattr(request, '_iommi_func_worst_offender')

        request = current_request(req('get'))
        assert my_traced_function_for_test(1) == 2
        assert not hasattr(request, '_iommi_func_worst_offender')
    finally:
        from iommi import traversable

        traversable.worst_offenders_candidates.discard('my_traced_function_for_test')


def test_bind_of_unrefined_child_gets_style_from_parent():
    from iommi.style_test_base import test

    style = Style(test, Fragment__attrs__class__from_parent_style=True)
    page = Page(iommi_style=style).bind(request=req('get'))
    fragment = Fragment(tag='div').bind(parent=page)
    assert fragment.__html__() == '<div class="from_parent_style"></div>'


def test_root_evaluate_parameter():
    page = Page(
        parts__foo=Fragment(children__text=lambda root, **_: f'root is {root._name}'),
    ).bind(request=req('get'))
    assert page.__html__() == 'root is root'


def test_special_evaluated_refinable_not_evaluated_message():
    class MyTraversable(Traversable):
        foo = SpecialEvaluatedRefinable()

    with pytest.raises(AssertionError) as e:
        MyTraversable(foo=lambda a, b, **_: None).bind(request=req('get'))

    assert str(e.value) == (
        'SpecialEvaluatedRefinable not evaluated\n'
        '\n'
        '    Refinable name:\n'
        '        foo\n'
        '\n'
        '    Path:\n'
        '        \n'
        '\n'
        '    Possible inputs:\n'
        '        request\n'
        '        user\n'
        '        root\n'
        '        traversable\n'
        '        params\n'
        '\n'
        '    Function inputs:\n'
        '        a\n'
        '        b\n'
    )


def test_declared_members_requires_refine_done():
    from iommi.traversable import declared_members

    with pytest.raises(AssertionError) as e:
        declared_members(Fragment())

    assert (
        str(e.value) == 'Trying to find declared_member on RefinableObject without doing refine_done() first'
    )


def test_path_maps_are_cached_on_root():
    from iommi.traversable import (
        get_long_path_by_path,
        get_path_by_long_path,
    )

    page = Page(parts__foo=Fragment(children__bar=Fragment())).bind(request=req('get'))
    bar = page.parts.foo

    long_path_by_path = get_long_path_by_path(bar)
    assert page._long_path_by_path is long_path_by_path
    assert get_long_path_by_path(page) is long_path_by_path

    path_by_long_path = get_path_by_long_path(bar)
    assert page._path_by_long_path is path_by_long_path
    assert get_path_by_long_path(page) is path_by_long_path
    assert path_by_long_path == {v: k for k, v in items(long_path_by_path)}
