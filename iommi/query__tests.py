from collections import defaultdict
from datetime import (
    date,
    datetime,
    time,
)

import pytest
import time_machine
from django.db.models import (
    F,
    Q,
    QuerySet,
)
from django.test import override_settings

from docs.models import Album
from iommi import (
    Style,
    Table,
    from_model,
)
from iommi.base import (
    items,
    keys,
)
from iommi.declarative import get_members
from iommi.declarative.namespace import Namespace
from iommi.endpoint import perform_ajax_dispatch
from iommi.form import (
    Field,
    Form,
)
from iommi.from_model import (
    NoRegisteredSearchFieldException,
    register_search_fields,
)
from iommi.query import (
    FREETEXT_SEARCH_NAME,
    Q_OPERATOR_BY_QUERY_OPERATOR,
    Filter,
    Query,
    QueryException,
    build_query_expression,
    choice_queryset_value_to_q,
    value_to_str_for_query,
)
from iommi.shortcut import (
    Shortcut,
    get_shortcuts_by_name,
    is_shortcut,
    with_defaults,
)
from iommi.struct import Struct
from iommi.style_test_base import test
from tests.helpers import (
    req,
    verify_part_html,
)
from tests.models import (
    Bar,
    BooleanFromModelTestModel,
    CamelCaseFieldModel,
    ChoicesModel,
    EndPointDispatchModel,
    Foo,
    FromModelWithInheritanceTest,
    NonStandardName,
    TBar,
    TBaz,
    TFoo,
)


# This function is here to avoid declaring the query at import time, which is annoying when trying to debug unrelated tests
@pytest.fixture
def MyTestQuery():  # noqa: N802
    class MyTestQuery(Query):
        foo_name = Filter(attr='foo', freetext=True, field__include=True)
        bar_name = Filter.case_sensitive(attr='bar', freetext=True, field__include=True)
        baz_name = Filter(attr='baz')

    return MyTestQuery


# F/Q expressions don't have a __repr__ which makes testing properly impossible, so let's just monkey patch that in
def f_repr(self):
    return '<F: %s>' % self.name


F.__repr__ = f_repr
Q.__repr__ = lambda self: str(self)


def test_include_trivial():
    class AQuery(Query):
        foo = Filter(
            include=False,
        )

    assert list(AQuery().bind().filters.keys()) == []


def test_include():
    class ShowQuery(Query):
        foo = Filter()
        bar = Filter(
            include=lambda query, filter, **_: query.get_request().GET['foo'] == 'include'
            and filter.extra.foo == 'include2',
            extra__foo='include2',
        )

    assert list(ShowQuery().bind(request=req('get', foo='hide')).filters.keys()) == ['foo']
    assert list(ShowQuery().bind(request=req('get', foo='include')).filters.keys()) == ['foo', 'bar']


def test_empty_string(MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=None)
    assert repr(query.parse_query_string('')) == repr(Q())


def test_parse_query_string_shares_the_grammar_between_queries(monkeypatch):
    from iommi import query as query_module

    create_grammar = Query._create_grammar
    calls = []

    def counting_create_grammar(get_query):
        calls.append(get_query)
        return create_grammar(get_query)

    monkeypatch.setattr(query_module._grammar_local, 'grammar', None)
    monkeypatch.setattr(Query, '_create_grammar', staticmethod(counting_create_grammar))

    class FooQuery(Query):
        foo = Filter()

    class BarQuery(Query):
        bar = Filter()

    foo_query = FooQuery().bind(request=None)
    bar_query = BarQuery().bind(request=None)
    assert repr(foo_query.parse_query_string('foo=1')) == repr(Q(foo__iexact='1'))
    assert repr(bar_query.parse_query_string('bar=1 or bar=2')) == repr(Q(bar__iexact='1') | Q(bar__iexact='2'))
    with pytest.raises(QueryException) as e:
        foo_query.parse_query_string('!bar')
    assert 'Unknown unary filter "bar"' in str(e.value)
    with pytest.raises(QueryException) as e:
        foo_query.parse_query_string('foo=1 and (')
    assert str(e.value) == 'Invalid syntax for query'
    assert repr(foo_query.parse_query_string('foo=2')) == repr(Q(foo__iexact='2'))

    assert len(calls) == 1


def test_parse_query_string_in_a_callback_of_another_query():
    class InnerQuery(Query):
        baz = Filter()

    inner_query = InnerQuery().bind(request=None)

    class OuterQuery(Query):
        foo = Filter(
            value_to_q=lambda value_string_or_f, **_: inner_query.parse_query_string(f'baz={value_string_or_f}')
        )
        bar = Filter()

    outer_query = OuterQuery().bind(request=None)
    assert repr(outer_query.parse_query_string('foo=1 and bar=2')) == repr(Q(baz__iexact='1') & Q(bar__iexact='2'))
    assert repr(outer_query.parse_query_string('bar=3')) == repr(Q(bar__iexact='3'))


def test_unknown_field(MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=None)
    with pytest.raises(QueryException) as e:
        query.parse_query_string('unknown_filter=1')

    assert 'Unknown filter "unknown_filter"' in str(e.value)
    assert isinstance(e.value, QueryException)


def test_unknown_field_wrong_case(MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=None)
    with pytest.raises(QueryException) as e:
        query.parse_query_string('unknown_filTER=1')

    assert 'Unknown filter "unknown_filTER"' in str(e.value)
    assert isinstance(e.value, QueryException)


def test_freetext(MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=None)
    expected = repr(Q(**{'foo__icontains': 'asd'}) | Q(**{'bar__contains': 'asd'}))
    assert repr(query.parse_query_string('"asd"')) == expected

    assert FREETEXT_SEARCH_NAME in MyTestQuery().bind().form.fields
    query2 = MyTestQuery().bind(request=req('get', **{'-': '-', FREETEXT_SEARCH_NAME: 'asd'}))
    assert repr(query2.get_q()) == expected


def test_or(MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=None)
    assert repr(query.parse_query_string('foo_name="asd" or bar_name = 7')) == repr(
        Q(**{'foo__iexact': 'asd'}) | Q(**{'bar__exact': '7'})
    )


def test_and(MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=None)
    assert repr(query.parse_query_string('foo_name="asd" and bar_name = 7')) == repr(
        Q(**{'foo__iexact': 'asd'}) & Q(**{'bar__exact': '7'})
    )


def test_negation(MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=None)
    assert repr(query.parse_query_string('foo_name!:"asd" and bar_name != 7')) == repr(
        ~Q(**{'foo__icontains': 'asd'}) & ~Q(**{'bar__exact': '7'})
    )


def test_precedence(MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=None)
    assert repr(query.parse_query_string('foo_name="asd" and bar_name = 7 or baz_name = 11')) == repr(
        (Q(**{'foo__iexact': 'asd'}) & Q(**{'bar__exact': '7'})) | Q(**{'baz__iexact': '11'})
    )
    assert repr(query.parse_query_string('foo_name="asd" or bar_name = 7 and baz_name = 11')) == repr(
        Q(**{'foo__iexact': 'asd'}) | (Q(**{'bar__exact': '7'})) & Q(**{'baz__iexact': '11'})
    )


@pytest.mark.parametrize(
    'op,django_op',
    [
        ('>', 'gt'),
        ('=>', 'gte'),
        ('>=', 'gte'),
        ('<', 'lt'),
        ('<=', 'lte'),
        ('=<', 'lte'),
        ('=', 'iexact'),
        (':', 'icontains'),
    ],
)
def test_ops(op, django_op, MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=None)
    assert repr(query.parse_query_string('foo_name%sbar' % op)) == repr(Q(**{'foo__%s' % django_op: 'bar'}))


def test_parenthesis(MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=None)
    assert repr(query.parse_query_string('foo_name="asd" and (bar_name = 7 or baz_name = 11)')) == repr(
        Q(**{'foo__iexact': 'asd'}) & (Q(**{'bar__exact': '7'}) | Q(**{'baz__iexact': '11'}))
    )


def test_request_to_q_advanced(MyTestQuery):  # noqa: N803
    q = MyTestQuery().bind(request=req('get'))
    query = MyTestQuery().bind(
        request=req('get', **{q.get_advanced_query_param(): 'foo_name="asd" and (bar_name = 7 or baz_name = 11)'})
    )
    assert repr(query.get_q()) == repr(
        Q(**{'foo__iexact': 'asd'}) & (Q(**{'bar__exact': '7'}) | Q(**{'baz__iexact': '11'}))
    )


@pytest.mark.django_db
def test_boolean_filter():
    for i in range(3):
        BooleanFromModelTestModel.objects.create(b=True)

    for i in range(5):
        BooleanFromModelTestModel.objects.create(b=False)

    q = Query(auto__model=BooleanFromModelTestModel).bind(request=req('get', b='1')).get_q()
    assert BooleanFromModelTestModel.objects.filter(q).count() == 3

    q = Query(auto__model=BooleanFromModelTestModel).bind(request=req('get', b='0')).get_q()
    assert BooleanFromModelTestModel.objects.filter(q).count() == 5

    with pytest.raises(QueryException) as e:
        Query(auto__model=BooleanFromModelTestModel).bind(request=req('get', **{'-query': 'b>0'})).get_q()

    assert str(e.value) == 'Invalid operator ">" for boolean filter. The only valid operator is "=".'

    with pytest.raises(QueryException) as e:
        Query(auto__model=BooleanFromModelTestModel).bind(request=req('get', **{'-query': 'b=9'})).get_q()

    assert str(e.value) == 'Invalid value for filter "b": 9 is not a valid boolean value'


def test_request_to_q_simple(MyTestQuery):  # noqa: N803
    class Query2(MyTestQuery):
        bazaar = Filter.boolean(attr='quux__bar__bazaar', field__include=True)

    query2 = Query2().bind(request=req('get', **{'foo_name': "asd", 'bar_name': '7', 'bazaar': 'true'}))
    assert list(query2.form.fields.keys()) == ['freetext_search', 'foo_name', 'bar_name', 'baz_name', 'bazaar']
    assert repr(query2.get_q()) == repr(
        Q(**{'foo__iexact': 'asd'}) & Q(**{'bar__exact': '7'}) & Q(**{'quux__bar__bazaar__exact': True})
    )

    query2 = Query2().bind(request=req('get', **{'foo_name': "asd", 'bar_name': '7', 'bazaar': 'false'}))
    assert repr(query2.get_q()) == repr(
        Q(**{'foo__iexact': 'asd'}) & Q(**{'bar__exact': '7'}) & Q(**{'quux__bar__bazaar__exact': False})
    )


def test_boolean_parse():
    class MyQuery(Query):
        foo = Filter.boolean()

    assert repr(MyQuery().bind(request=None).parse_query_string('foo=false')) == repr(Q(**{'foo__exact': False}))
    assert repr(MyQuery().bind(request=None).parse_query_string('foo=true')) == repr(Q(**{'foo__exact': True}))


def test_boolean_unary_op():
    class MyQuery(Query):
        foo = Filter.boolean()

    assert repr(MyQuery().bind(request=None).parse_query_string('foo')) == repr(Q(**{'foo__exact': True}))
    assert repr(MyQuery().bind(request=None).parse_query_string('!foo')) == repr(Q(**{'foo__exact': False}))


def test_boolean_unary_op_error_messages():
    class MyQuery(Query):
        foo = Filter.integer()

    with pytest.raises(QueryException) as e:
        repr(MyQuery().bind(request=None).parse_query_string('foo'))

    assert str(e.value) == '"foo" is not a unary filter, you must use it like "foo=something"'

    with pytest.raises(QueryException) as e:
        repr(MyQuery().bind(request=None).parse_query_string('bar'))

    assert str(e.value) == 'Unknown unary filter "bar", available filters: foo'


def test_custom_value_to_q():
    def fail(**_):
        raise AssertionError('should not be called')

    class MyQuery(Query):
        foo = Filter.choice(
            choices=['banana'],
            pk_lookup_to_q=fail,
            value_to_q=lambda op, value_string_or_f, **_: Q(foo__startswith=value_string_or_f),
        )

    assert repr(MyQuery().bind(request=None).parse_query_string('foo=banana')) == repr(Q(foo__startswith='banana'))


def test_custom_pk_lookup_to_q():
    def fail(**_):
        raise AssertionError('should not be called')

    class MyQuery(Query):
        foo = Filter.choice_queryset(
            choices=Foo.objects.all(),
            pk_lookup_to_q=lambda pk, **_: Q(pk=pk) & Q(pk__gt=17),
            value_to_q=fail,
        )

    assert repr(MyQuery().bind(request=None).parse_query_string('foo.pk=42')) == repr(Q(pk=42) & Q(pk__gt=17))


def query_str(query):
    return repr(query).replace('FakeDate', 'datetime.date')


@pytest.mark.parametrize(
    'shortcut, input, expected_parse',
    [
        (Filter.date, '2014-03-07', date(2014, 3, 7)),
        (Filter.time, '11', time(11)),
        (Filter.time, '11:13', time(11, 13)),
        (Filter.time, '11:13:17', time(11, 13, 17)),
    ],
)
@override_settings(USE_TZ=True)
def test_filter_parsing_simple(shortcut, input, expected_parse):
    class MyQuery(Query):
        bazaar = shortcut(attr='quux__bar__bazaar')

    query = MyQuery().bind(request=req('get', bazaar=input))
    assert 'bazaar' in query.form.fields
    assert not query.form.get_errors(), query.form.get_errors()
    assert query.form.fields.bazaar.iommi_path == 'bazaar'
    assert query_str(query.get_q()) == query_str(Q(**{'quux__bar__bazaar__iexact': expected_parse}))


@pytest.mark.parametrize(
    'shortcut, input, expected_parse',
    [
        (
            Filter.datetime,
            '2014-03-07',
            date(2014, 3, 7),
        ),
    ],
)
@override_settings(USE_TZ=True)
def test_filter_parsing_datetime(shortcut, input, expected_parse):
    class MyQuery(Query):
        bazaar = shortcut(attr='quux__bar__bazaar')

    query = MyQuery().bind(request=req('get', bazaar=input))
    assert 'bazaar' in query.form.fields
    assert not query.form.get_errors(), query.form.get_errors()
    assert query.form.fields.bazaar.iommi_path == 'bazaar'
    assert query_str(query.get_q()) == query_str(Q(**{'quux__bar__bazaar__date__iexact': expected_parse}))


@pytest.mark.parametrize(
    'shortcut, input, expected_parse',
    [
        (Filter.integer, '11', 11),
        (Filter.float, '11.5', 11.5),
    ],
)
@override_settings(USE_TZ=True)
def test_filter_parsing_simple_number(shortcut, input, expected_parse):
    class MyQuery(Query):
        bazaar = shortcut(attr='quux__bar__bazaar')

    query = MyQuery().bind(request=req('get', bazaar=input))
    assert 'bazaar' in query.form.fields
    assert not query.form.get_errors(), query.form.get_errors()
    assert query.form.fields.bazaar.iommi_path == 'bazaar'
    assert query_str(query.get_q()) == query_str(Q(**{'quux__bar__bazaar__exact': expected_parse}))


@pytest.mark.parametrize(
    'shortcut, input, expected_parse',
    [
        (Filter.boolean, 'true', True),
        (Filter.boolean, 'False', False),
        (Filter.boolean_tristate, 'True', True),
    ],
)
def test_filter_parsing_boolean(shortcut, input, expected_parse):
    class MyQuery(Query):
        bazaar = shortcut(attr='quux__bar__bazaar')

    query = MyQuery().bind(request=req('get', bazaar=input))
    assert not query.form.get_errors(), query.form.get_errors()
    assert query_str(query.get_q()) == query_str(Q(**{'quux__bar__bazaar__exact': expected_parse}))


def test_filter_parsing_boolean_tristate_empty():
    class MyQuery(Query):
        bazaar = Field.boolean_tristate(attr='quux__bar__bazaar')

    query = MyQuery().bind(request=req('get', bazaar=''))
    assert query_str(query.get_q()) == query_str(Q())


def test_gui_is_not_required():
    class Query2(Query):
        foo = Filter()

    query = Query2().bind()
    assert query.form.fields.foo.required is False


def test_invalid_value():
    q = Query(
        filters__bazaar=Filter.integer(value_to_q=lambda filter, op, value_string_or_f, **_: None),
    ).bind(request=req('get'))
    request = req('get', **{q.get_advanced_query_param(): 'bazaar=asd'})

    query2 = Query(
        filters__bazaar=Filter.integer(value_to_q=lambda filter, op, value_string_or_f, **_: None),
    ).bind(request=request)
    with pytest.raises(QueryException) as e:
        query2.get_q()
    assert 'Unknown value "asd" for filter "bazaar"' in str(e)


def test_invalid_filter():
    q = Query(
        filters__bazaar=Filter(),
    ).bind(request=req('get'))

    query2 = Query(
        filters__bazaar=Filter(),
    ).bind(request=req('get', **{q.get_advanced_query_param(): 'not_bazaar=asd'}))
    with pytest.raises(QueryException) as e:
        query2.get_q()
    assert 'Unknown filter "not_bazaar"' in str(e)


def test_invalid_form_data():
    query2 = Query(
        filters__bazaar=Filter.integer(attr='quux__bar__bazaar', field__include=True),
    ).bind(request=req('get', bazaar='asds'))
    assert query2.get_query_string() == ''
    assert repr(query2.get_q()) == repr(Q())


@pytest.mark.skip('This assert is broken currently, due to value_to_q being a function by default which is truthy')
def test_none_attr():  # pragma: no cover
    with pytest.raises(AssertionError) as e:
        Query(
            filters__bazaar=Filter(attr=None, field__include=True),
        ).bind(request=req('get', bazaar='foo'))

    assert (
        str(e.value)
        == "bazaar cannot be a part of a query, it has no attr or value_to_q so we don't know what to search for. If you want to include it anyway set check_filterable=False (filter__check_filterable=False for a Column)"
    )


def test_none_attr_with_value_to_q():
    q = Query(
        filters__bazaar=Filter(
            attr=None,
            value_to_q=lambda filter, op, value_string_or_f, **_: Q(bazonk=value_string_or_f),
            field__include=True,
        ),
    ).bind(request=req('get', bazaar='foo'))
    assert q.get_q() == Q(bazonk='foo')


def test_request_to_q_freetext(MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=req('get', **{FREETEXT_SEARCH_NAME: "asd"}))
    assert repr(query.get_q()) == repr(Q(**{'foo__icontains': 'asd'}) | Q(**{'bar__contains': 'asd'}))


def test_self_reference_with_f_object(MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=None)
    assert repr(query.parse_query_string('foo_name=bar_name')) == repr(Q(**{'foo__iexact': F('bar')}))


def test_null(MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=None)
    assert repr(query.parse_query_string('foo_name=null')) == repr(Q(**{'foo': None}))


def test_date_out_of_range():
    class MyTestQuery(Query):
        foo = Filter.date()

    query = MyTestQuery().bind(request=None)
    with pytest.raises(QueryException) as e:
        query.parse_query_string('foo=2014-02-31')

    assert 'out of range' in str(e)


def test_relative_date():
    class MyTestQuery(Query):
        foo = Filter.date()

    with time_machine.travel('2014-03-07', tick=False):
        query = MyTestQuery().bind(request=None)
        assert repr(query.parse_query_string('foo > "3 days ago"')) == repr(Q(**{'foo__gt': date(2014, 3, 4)}))
        assert repr(query.parse_query_string('foo > "-3d"')) == repr(Q(**{'foo__gt': date(2014, 3, 4)}))

        with pytest.raises(QueryException) as e:
            query.parse_query_string('foo < "700q"')
        assert str(e.value) == '"700q" is not a valid relative date. 700 is too big (max is 166).'

        with pytest.raises(QueryException) as e:
            query.parse_query_string('foo < 700q')
        assert str(e.value) == '"700q" is not a valid relative date. 700 is too big (max is 166).'


def test_invalid_syntax(MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=None)
    with pytest.raises(QueryException) as e:
        query.parse_query_string('??asdadad213124av@$#$#')

    assert 'Invalid syntax for query' in str(e)


def test_missing_choices():
    with pytest.raises(AssertionError, match='To use Filter.choice, you must pass the choices list'):
        Filter.choice().refine_done()

    with pytest.raises(
        AssertionError,
        match='The convenience feature to automatically get the parameter model set only works for QuerySet instances',
    ):
        Filter.choice_queryset().refine_done()


@pytest.mark.django_db
def test_choice_queryset():
    foos = [Foo.objects.create(foo=5), Foo.objects.create(foo=7)]

    # make sure we get either 1 or 3 objects later when we choose a random pk
    Bar.objects.create(foo=foos[0])
    Bar.objects.create(foo=foos[1])
    Bar.objects.create(foo=foos[1])
    Bar.objects.create(foo=foos[1])

    class Query2(Query):
        foo = Filter.choice_queryset(
            choices=Foo.objects.all(),
            field__include=True,
            search_fields=['foo'],
        )

    random_valid_obj = Foo.objects.all().order_by('?')[0]

    # test GUI
    form = (
        Query2()
        .bind(
            request=req('get', **{'-': '-', 'foo': 'asdasdasdasd'}),
        )
        .form
    )
    assert not form.is_valid()
    query2 = Query2().bind(request=req('get', **{'-': '-', 'foo': str(random_valid_obj.pk)}))
    form = query2.form
    assert form.is_valid(), form.get_errors()
    assert set(form.fields['foo'].choices) == set(Foo.objects.all())
    q = query2.get_q()
    assert set(Bar.objects.filter(q)) == set(Bar.objects.filter(foo__pk=random_valid_obj.pk))

    # test searching for something that does not exist
    query2 = Query2().bind(
        request=req('get', **{'-': '-', query2.get_advanced_query_param(): 'foo=%s' % str(11)}),
    )
    value_that_does_not_exist = 11
    assert Foo.objects.filter(foo=value_that_does_not_exist).count() == 0
    with pytest.raises(QueryException) as e:
        query2.get_q()
    assert ('Unknown value "%s" for filter "foo"' % value_that_does_not_exist) in str(e)

    # test invalid ops
    valid_ops = ['=']
    for invalid_op in [op for op in keys(Q_OPERATOR_BY_QUERY_OPERATOR) if op not in valid_ops]:
        query2 = Query2().bind(
            request=req(
                'get',
                **{
                    '-': '-',
                    query2.get_advanced_query_param(): 'foo{}{}'.format(invalid_op, str(random_valid_obj.foo)),
                },
            ),
        )
        with pytest.raises(QueryException) as e:
            query2.get_q()
        assert ('Invalid operator "{}" for filter "foo"'.format(invalid_op)) in str(e)

    # test a string with the contents "null"
    assert repr(query2.parse_query_string('foo="null"')) == repr(Q(foo=None))


@pytest.mark.django_db
def test_choice_queryset_value_to_q_misc():
    assert choice_queryset_value_to_q(Filter(attr=None).refine_done(), op='=', value_string_or_f=None) == Q()
    assert choice_queryset_value_to_q(Filter(attr='foo').refine_done(), op='=', value_string_or_f='null') == Q(foo=None)

    foo = Foo.objects.create(foo=1)

    assert choice_queryset_value_to_q(
        Filter(attr='foo', search_fields=['foo'], choices=Foo.objects.all()).refine_done(),
        op='=',
        value_string_or_f='1',
    ) == Q(foo__pk=foo.pk)

    Foo.objects.create(foo=1)
    with pytest.raises(QueryException) as e:
        choice_queryset_value_to_q(
            Filter(attr='foo', search_fields=['foo'], choices=Foo.objects.all()).refine_done(),
            op='=',
            value_string_or_f='1',
        )

    assert str(e.value) == 'Found more than one object for name "1"'


def test_base_value_to_q_misc():
    assert Filter.value_to_q(Filter(attr=None).refine_done(), op='=', value_string_or_f=None) == Q()


@pytest.mark.django_db
def test_multi_choice_queryset():
    foos = [Foo.objects.create(foo=5), Foo.objects.create(foo=7)]

    # make sure we get either 1 or 3 objects later when we choose a random pk
    Bar.objects.create(foo=foos[0])
    Bar.objects.create(foo=foos[1])
    Bar.objects.create(foo=foos[1])
    Bar.objects.create(foo=foos[1])
    Bar.objects.create(foo=foos[1])
    Bar.objects.create(foo=foos[1])
    Bar.objects.create(foo=foos[1])

    class Query2(Query):
        foo = Filter.multi_choice_queryset(
            choices=Foo.objects.all(),
            field__include=True,
            search_fields=['foo'],
        )

    random_valid_obj, random_valid_obj2 = Foo.objects.all().order_by('?')[:2]

    # test GUI
    form = Query2().bind(request=req('get', **{'-': '-', 'foo': 'asdasdasdasd'})).form
    assert not form.is_valid()
    query2 = Query2().bind(
        request=req('get', **{'-': '-', 'foo': [str(random_valid_obj.pk), str(random_valid_obj2.pk)]})
    )
    form = query2.form
    assert form.is_valid(), form.get_errors()
    assert set(form.fields['foo'].choices) == set(Foo.objects.all())
    q = query2.get_q()
    assert set(Bar.objects.filter(q)) == set(
        Bar.objects.filter(foo__pk__in=[random_valid_obj.pk, random_valid_obj2.pk])
    )

    # test searching for something that does not exist
    query2 = Query2().bind(request=req('get', **{'-': '-', query2.get_advanced_query_param(): 'foo=%s' % str(11)}))
    value_that_does_not_exist = 11
    assert Foo.objects.filter(foo=value_that_does_not_exist).count() == 0
    with pytest.raises(QueryException) as e:
        query2.get_q()
    assert ('Unknown value "%s" for filter "foo"' % value_that_does_not_exist) in str(e)

    # test invalid ops
    valid_ops = ['=']
    for invalid_op in [op for op in keys(Q_OPERATOR_BY_QUERY_OPERATOR) if op not in valid_ops]:
        query2 = Query2().bind(
            request=req(
                'get',
                **{
                    '-': '-',
                    query2.get_advanced_query_param(): 'foo{}{}'.format(invalid_op, str(random_valid_obj.foo)),
                },
            )
        )
        with pytest.raises(QueryException) as e:
            query2.get_q()
        assert ('Invalid operator "%s" for filter "foo"' % invalid_op) in str(e)


@pytest.mark.django_db
def test_from_model_with_model_class():
    t = Query(auto__model=Foo).bind(request=None)
    assert set(t.iommi_namespace.get('filters').keys()) == {
        'id',
        'foo',
        'bars',
        'qux',
        'fieldfrommodelforeignkeytest_set',
        'fieldfrommodelonetoonetest',
        'createoreditobjecttest_set',
        'limitchoicestofktest_set',
        'fktofooproxytest_set',
    }
    assert list(t.filters.keys()) == ['foo']


@pytest.mark.django_db
def test_from_model_with_queryset():
    t = Query(auto__rows=Foo.objects.all()).bind(request=None)
    assert set(t.iommi_namespace.get('filters').keys()) == {
        'id',
        'foo',
        'bars',
        'qux',
        'fieldfrommodelforeignkeytest_set',
        'fieldfrommodelonetoonetest',
        'createoreditobjecttest_set',
        'limitchoicestofktest_set',
        'fktofooproxytest_set',
    }
    assert list(t.filters.keys()) == ['foo']


@pytest.mark.django_db
def test_from_model_foreign_key():
    class MyQuery(Query):
        class Meta:
            filters = Query.filters_from_model(model=Bar)

    t = MyQuery().bind(request=req('get'))
    assert set(t.iommi_namespace.get('filters').keys()) == {'id', 'foo'}
    assert isinstance(t.filters['foo'].choices, QuerySet)


@pytest.mark.django_db
def test_endpoint_dispatch():
    EndPointDispatchModel.objects.create(name='foo')
    x = EndPointDispatchModel.objects.create(name='bar')

    class MyQuery(Query):
        foo = Filter.choice_queryset(
            field__include=True,
            field__attr='name',
            choices=EndPointDispatchModel.objects.all().order_by('id'),
        )

    request = req('get')
    query = MyQuery().bind(request=request)

    assert query.form.fields.foo.endpoints.choices.endpoint_path == '/choices'
    expected = {
        'results': [
            {'id': x.pk, 'text': str(x)},
        ],
        'pagination': {'more': False},
        'page': 1,
    }
    assert perform_ajax_dispatch(root=query, path='/form/fields/foo/endpoints/choices', value='ar') == expected
    assert perform_ajax_dispatch(root=query, path='/choices', value='ar') == expected


def test_endpoint_dispatch_errors():
    class MyQuery(Query):
        foo = Filter.choice(
            field__include=True,
            field__attr='name',
            choices=('a', 'b'),
        )

    q = MyQuery().bind(request=req('get'))

    assert perform_ajax_dispatch(
        root=MyQuery().bind(request=req('get', **{q.get_advanced_query_param(): '!!'})),
        path='/errors',
        value='',
    ) == {'global': ['Invalid syntax for query']}
    assert (
        perform_ajax_dispatch(
            root=MyQuery().bind(request=req('get', **{q.get_advanced_query_param(): 'foo=a'})),
            path='/errors',
            value='',
        )
        == {}
    )
    assert perform_ajax_dispatch(
        root=MyQuery().bind(request=req('get', foo='q')),
        path='/errors',
        value='',
    ) == {'fields': {'foo': ['q not in available choices']}}


def test_filter_repr():
    assert repr(Filter(_name='foo')) == '<iommi.query.Filter foo>'


@pytest.mark.django_db
def test_nice_error_message():
    with pytest.raises(NoRegisteredSearchFieldException) as e:
        value_to_str_for_query(
            Filter(search_fields=['custom_name_field']).refine_done(), NonStandardName(non_standard_name='foo')
        )

    assert (
        str(e.value)
        == "NonStandardName has no attribute custom_name_field. Please register search fields with register_search_fields or specify search_fields."
    )


@pytest.mark.django_db
def test_value_to_str_for_query_dunder_path():
    bar = Bar.objects.create(foo=Foo.objects.create(foo=17))
    assert value_to_str_for_query(Filter(search_fields=['foo__foo']).refine_done(), bar) == '"17"'


def test_value_to_str_for_query_primitives():
    # bool renders as 1/0, numbers render bare (no quotes), everything else is quoted.
    assert value_to_str_for_query(None, True) == '1'
    assert value_to_str_for_query(None, False) == '0'
    assert value_to_str_for_query(None, 5) == '5'
    assert value_to_str_for_query(None, 1.5) == '1.5'
    assert value_to_str_for_query(None, 'hello') == '"hello"'


@pytest.mark.django_db
def test_build_query_expression_for_model_with_no_search_fields():
    foo = Foo.objects.create(foo=17)
    assert build_query_expression(filter=Filter(query_name='bar').refine_done(), value=foo) == f'bar.pk={foo.pk}'


@pytest.mark.django_db
def test_build_query_expression_for_model_with_search_fields():
    old_search_fields_by_model = dict(from_model._search_fields_by_model)

    register_search_fields(model=Foo, search_fields=['foo', 'pk'], allow_non_unique=True)

    foo = Foo.objects.create(foo=17)
    assert (
        build_query_expression(
            filter=Filter(query_name='bar', search_fields=['foo']).refine_done(),
            value=foo,
        )
        == f'bar.pk={foo.pk}'
    )

    from_model._search_fields_by_model = old_search_fields_by_model


@pytest.mark.django_db
def test_build_query_expression_for_filter_on_model_itself():
    # A choice_queryset filter on the same model as the table targets `pk`, so
    # the expression must be `pk=...`, not `<query_name>.pk=...`.
    foo = Foo.objects.create(foo=17)
    filter = Filter(query_name='self_filter', attr='pk').refine_done()
    assert build_query_expression(filter=filter, value=foo) == f'pk={foo.pk}'


@pytest.mark.django_db
def test_filter_on_model_itself_round_trip():
    foo = Foo.objects.create(foo=17)
    Foo.objects.create(foo=18)

    class MyQuery(Query):
        self_filter = Filter.choice_queryset(attr='pk', model=Foo, choices=Foo.objects.all())

    query = MyQuery().bind(request=req('get'))
    expression = build_query_expression(filter=query.filters['self_filter'], value=foo)
    assert expression == f'pk={foo.pk}'
    assert repr(query.parse_query_string(expression)) == repr(Q(pk=foo.pk))


@pytest.mark.django_db
def test_choice_queryset_value_to_q_multiple_hits_takes_first():
    a = Foo.objects.create(foo=42)
    assert a.pk != a.foo
    b = Foo.objects.create(foo=a.pk)

    assert choice_queryset_value_to_q(
        filter=Struct(
            attr='foo',
            search_fields=['foo', 'pk'],
            choices=Foo.objects.all(),
        ),
        op='=',
        value_string_or_f=str(a.pk),
    ) == Q(foo__pk=b.pk)


def test_escape_quote():
    class MyQuery(Query):
        foo = Filter(field__include=True)

    query = MyQuery().bind(request=Struct(method='GET', GET={'foo': '"', '-': '-'}))
    assert query.get_query_string() == 'foo="\\""'
    assert repr(query.get_q()) == repr(Q(**{'foo__iexact': '"'}))


def test_escape_quote_freetext():
    class MyQuery(Query):
        foo = Filter(freetext=True)

    query = MyQuery().bind(request=Struct(method='GET', GET={FREETEXT_SEARCH_NAME: '"', '-': '-'}))
    assert query.get_query_string() == '(foo:"\\"")'
    assert repr(query.get_q()) == repr(Q(**{'foo__icontains': '"'}))


def test_freetext_combined_with_other_stuff():
    class MyTestQuery(Query):
        foo_name = Filter(attr='foo', freetext=True, field__include=True)
        bar_name = Filter.case_sensitive(attr='bar', freetext=True, field__include=True)

        baz_name = Filter(attr='baz', field__include=True)

    expected = repr(Q(**{'baz__iexact': '123'}) & Q(Q(**{'foo__icontains': 'asd'}) | Q(**{'bar__contains': 'asd'})))

    assert (
        repr(
            MyTestQuery().bind(request=req('get', **{'-': '-', FREETEXT_SEARCH_NAME: 'asd', 'baz_name': '123'})).get_q()
        )
        == expected
    )


def test_turn_off_freetext_with_none():
    class TestQuery(Query):
        class Meta:
            form__fields__freetext_search = None

    assert 'freetext_search' not in TestQuery().bind().form.fields


def test_turn_off_freetext_with_include_false():
    class TestQuery(Query):
        class Meta:
            form__fields__freetext_search__include = False

    assert 'freetext_search' not in TestQuery().bind().form.fields


@pytest.mark.django_db
def test_from_model_with_inheritance():
    was_called = defaultdict(int)

    class MyField(Field):
        @classmethod
        @with_defaults
        def float(cls, **kwargs):
            was_called['MyField.float'] += 1
            return cls(**kwargs)

    class MyForm(Form):
        class Meta:
            member_class = MyField

    class MyFilter(Filter):
        @classmethod
        @with_defaults(
            field__call_target__attribute='float',
        )
        def float(cls, **kwargs):
            was_called['MyVariable.float'] += 1
            return cls(**kwargs)

    class MyQuery(Query):
        class Meta:
            member_class = MyFilter
            form_class = MyForm

    query = MyQuery(
        auto__model=FromModelWithInheritanceTest,
        filters__value__field__include=True,
    )
    query.bind(request=req('get'))

    assert was_called == {
        'MyField.float': 1,
        'MyVariable.float': 1,
    }


@pytest.mark.parametrize('name, shortcut', get_shortcuts_by_name(Filter).items())
def test_shortcuts_map_to_form(name, shortcut):
    whitelist = [
        'case_sensitive',
        'textarea',
        'foreign_key',
        'foreign_key_reverse',
        'many_to_many',
        'many_to_many_reverse',
        'related_multiple',
    ]

    if name in whitelist:  # This has no equivalent in Field
        return

    kwargs = {}
    if name in [
        'choice_queryset',
        'multi_choice_queryset',
        'related',
        'related_multiple',
    ]:
        kwargs['model'] = None

    if name == 'datetime':
        name = 'date'

    assert shortcut(**kwargs).iommi_namespace.get('field').call_target.attribute == name


@pytest.mark.django_db
def test_all_filter_shortcuts():
    class MyFancyFilter(Filter):
        class Meta:
            extra__fancy = True

    class MyFancyQuery(Query):
        class Meta:
            member_class = MyFancyFilter

    all_shortcut_names = keys(
        get_members(
            cls=MyFancyFilter,
            member_class=Shortcut,
            is_member=is_shortcut,
        )
    )

    config = {f'filters__filter_of_type_{t}__call_target__attribute': t for t in all_shortcut_names}

    type_specifics = Namespace(
        filters__filter_of_type_choice__choices=[],
        filters__filter_of_type_multi_choice__choices=[],
        filters__filter_of_type_checkboxes__choices=[],
        filters__filter_of_type_choice_queryset__choices=TFoo.objects.none(),
        filters__filter_of_type_multi_choice_queryset__choices=TFoo.objects.none(),
        filters__filter_of_type_many_to_many__model_field=TBaz.foo.field,
        filters__filter_of_type_foreign_key__model_field=TBar.foo.field,
        filters__filter_of_type_foreign_key_reverse__model_field=TFoo.tbar_set.field,
        filters__filter_of_type_many_to_many_reverse__model_field=TFoo.tbar_set.field,
        filters__filter_of_type_related__model_field=TBar.foo.field,
        filters__filter_of_type_related__model=TFoo,
        filters__filter_of_type_related_multiple__model_field=TBaz.foo.field,
        filters__filter_of_type_related_multiple__model=TFoo,
    )

    query = MyFancyQuery(**config, **type_specifics).bind(request=req('get'))

    for name, filter in items(query.filters):
        assert filter.extra.get('fancy'), name


def test_pk(MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=None)
    assert repr(query.parse_query_string('foo_name.pk=7')) == repr(Q(**{'foo__pk': 7}))


def test_pk_not_int(MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=None)
    assert repr(query.parse_query_string('foo_name.pk=bar')) == repr(Q(**{'foo__pk': 'bar'}))


def test_pk_error_message_2(MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=None)
    with pytest.raises(QueryException) as e:
        query.parse_query_string('foo_name.pk:7')

    assert str(e.value) == 'Only = is supported for primary key lookup'


def test_error_message_when_trying_freetext_via_advanced_query_when_no_freetext_field_exists():
    class MyTestQuery(Query):
        foo_name = Filter(attr='foo')

    query = MyTestQuery().bind(request=None)

    with pytest.raises(QueryException) as e:
        query.parse_query_string('"freetext"')

    assert str(e.value) == 'There are no freetext filters available'


def test_custom_query_name(MyTestQuery):  # noqa: N803
    query = MyTestQuery(filters__foo_name__query_name='bar').bind(request=None)
    assert repr(query.parse_query_string('bar=7')) == repr(Q(**{'foo__iexact': '7'}))
    assert repr(query.parse_query_string('bar.pk=7')) == repr(Q(**{'foo__pk': 7}))


@pytest.mark.django_db
def test_filter_model_mixup():
    q = Query(auto__model=TBar).bind(request=req('get'))
    assert q.filters.foo.model == TFoo


@pytest.mark.django_db
def test_filter_api():
    Foo.objects.create(foo=5)
    Foo.objects.create(foo=7)

    query = Query(auto__model=Foo).bind(request=req('get'))
    assert list(query.filter(query=query, rows=Foo.objects.all())) == list(Foo.objects.all())

    def refined_filter(query, rows, **_):
        assert isinstance(query, Query)
        return rows.filter(foo=5)

    query = Query(auto__model=Foo, filter=refined_filter).bind(request=req('get'))
    assert list(query.filter(query=query, rows=Foo.objects.all())) == list(Foo.objects.filter(foo=5))


@pytest.mark.django_db
def test_filter_on_camel_case():
    CamelCaseFieldModel.objects.create(camelCaseField=True)
    CamelCaseFieldModel.objects.create(camelCaseField=False)
    CamelCaseFieldModel.objects.create(camelCaseField=False)

    query = Query(auto__model=CamelCaseFieldModel).bind()
    assert repr(query.parse_query_string('camelCaseField=1')) == repr(Q(camelCaseField__exact=True))


def test_no_freetext_when_not_included():
    class MyQuery(Query):
        foo = Filter(include=False, freetext=True)

    assert FREETEXT_SEARCH_NAME not in MyQuery().bind().form.fields


@pytest.mark.django_db
def test_choices_in_char_field_model():
    ChoicesModel(color='purple').save()
    ChoicesModel(color='orange').save()

    query = Query(auto__model=ChoicesModel).bind(
        request=req('get', color='purple'),
    )

    assert Query.filter(query, ChoicesModel.objects.all()).get().color == 'purple'

    field = query.form.fields.color
    assert field.choices == ['purple', 'orange']

    choice, display_name = ChoicesModel.CHOICES[0]
    assert field.invoke_callback(field.choice_id_formatter, choice=choice) == choice
    assert field.invoke_callback(field.choice_display_name_formatter, choice=choice) == display_name
    assert field.choice_tuples == [
        (None, '', '---', False, 0),
        ('purple', 'purple', 'Purple', True, 1),
        ('orange', 'orange', 'Orange', False, 2),
    ]


@pytest.mark.django_db
def test_choices_in_char_field_model_as_class():
    from tests.models import ChoicesClassModel

    ChoicesClassModel(color='purple').save()
    ChoicesClassModel(color='orange').save()

    query = Query(auto__model=ChoicesClassModel).bind(request=req('get', color='orange'))

    assert Query.filter(query, ChoicesClassModel.objects.all()).get().color == 'orange'

    field = query.form.fields.color
    assert field.choices == ['purple_thing-thing', 'orange']

    choice, label = ChoicesClassModel.ColorChoices.choices[0]
    assert field.invoke_callback(field.choice_id_formatter, choice=choice) == choice
    assert field.invoke_callback(field.choice_display_name_formatter, choice=choice) == label

    assert field.choice_tuples == [
        (None, '', '---', False, 0),
        ('purple_thing-thing', 'purple_thing-thing', 'Purple', False, 1),
        ('orange', 'orange', 'Orange', True, 2),
    ]


@pytest.mark.django_db
def test_required_freetext():
    t = Table(
        auto__model=Album,
        auto__include=['name'],
        columns__name=dict(
            filter__include=True,
            filter__freetext=True,
        ),
        query__advanced__include=False,
        query__form__fields__freetext_search__display_name='Zearch',
        iommi_style=Style(
            test,
            Field=dict(
                label__attrs__class__required=lambda field, **_: bool(field.required),
            ),
        ),
    ).bind(request=req('get'))
    assert t.query.form.fields.freetext_search.required is False
    assert t.query.form.fields.freetext_search.label.attrs['class']['required'] is False

    verify_part_html(
        part=t,
        find=dict(class_='iommi_query_form_simple'),
        # language=html
        expected_html='''
            <span class="iommi_query_form_simple">
                <div>
                    <label for="id_freetext_search"> Zearch </label>
                    <input id="id_freetext_search" name="freetext_search" type="text" value=""/>
                </div>
            </span>
        ''',
    )


def test_advanced_toggle_action():
    q = Query(auto__model=Foo).bind(request=req('get'))
    assert q.advanced.toggle._name == 'toggle'
    assert str(q.advanced.toggle.display_name) == 'Switch to advanced search'



@pytest.mark.django_db
def test_related_filter_is_multi_select_by_default():
    query = Query(auto__model=TBar).bind(request=req('get'))
    assert query.form.fields.foo.is_list is True
    assert 'multiple' in query.form.fields.foo.__html__()


@pytest.mark.django_db
def test_related_filter_is_list_is_refinable():
    query = Query(auto__model=TBar).refine(filters__foo__field__is_list=False).bind(request=req('get'))
    assert query.form.fields.foo.is_list is False
    assert 'multiple' not in query.form.fields.foo.__html__()


@pytest.mark.django_db
def test_related_filter_is_list_from_style():
    query = Query(
        auto__model=TBar,
        iommi_style=Style(test, Filter__shortcuts__related__field__is_list=False),
    ).bind(request=req('get'))
    assert query.form.fields.foo.is_list is False


@pytest.mark.django_db
def test_related_filter_multi_select_backwards_compatibility():
    query = Query(auto__model=TBar, filters__foo__multi_select=False).bind(request=req('get'))
    assert query.form.fields.foo.is_list is False

    query = Query(auto__model=TBar, filters__foo__multi_select=True).bind(request=req('get'))
    assert query.form.fields.foo.is_list is True

    # An explicit field__is_list wins
    query = Query(
        auto__model=TBar,
        filters__foo__multi_select=True,
        filters__foo__field__is_list=False,
    ).bind(request=req('get'))
    assert query.form.fields.foo.is_list is False


def test_filter_is_list_on_choice():
    query = Query(
        filters__foo=Filter.choice(choices=['a', 'b'], field__is_list=True, field__include=True),
    ).bind(request=req('get', foo=['a', 'b']))
    assert query.form.fields.foo.value == ['a', 'b']
    assert query.get_query_string() == '(foo="a" OR foo="b")'


def test_value_to_str_for_query_aware_datetime_is_made_naive_in_utc():
    aware = datetime.fromisoformat('2020-01-02T05:04:05+02:00')
    assert value_to_str_for_query(None, aware) == '"2020-01-02 03:04:05"'


@pytest.mark.parametrize(
    'query_string, expected',
    [
        ('foo_name=', '"foo_name" is not a unary filter, you must use it like "foo_name=something"'),
        ('(foo_name=1', 'Invalid syntax for query'),
        ('foo_name=1 and', 'Invalid syntax for query'),
        ('foo_name=1 )', 'Invalid syntax for query'),
        ('()', 'Invalid syntax for query'),
        # identifiers start with a letter
        ('_foo_name=1', 'Invalid syntax for query'),
    ],
)
def test_invalid_syntax_variants(MyTestQuery, query_string, expected):  # noqa: N803
    query = MyTestQuery().bind(request=None)
    with pytest.raises(QueryException) as e:
        query.parse_query_string(query_string)

    assert str(e.value) == expected


def test_parse_query_string_details(MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=None)
    # A quoted value is a string, even if it's the name of a filter
    assert str(query.parse_query_string('foo_name="bar_name"')) == "(AND: ('foo__iexact', 'bar_name'))"
    assert str(query.parse_query_string('foo_name=bar_name')) == "(AND: ('foo__iexact', <F: bar>))"
    # and/or are case insensitive
    assert str(query.parse_query_string('foo_name=1 AND bar_name=2 OR baz_name=3')) == (
        "(OR: (AND: ('foo__iexact', '1'), ('bar__exact', '2')), ('baz__iexact', '3'))"
    )
    # Only the surrounding quotes are stripped from a free text search
    assert str(query.parse_query_string('"Xavier"')) == (
        "(OR: ('foo__icontains', 'Xavier'), ('bar__contains', 'Xavier'))"
    )
    assert query._lowercase_filters() is query._lowercase_filters()


def test_get_query_string_exact(MyTestQuery):  # noqa: N803
    query = MyTestQuery().bind(request=req('get', foo_name='a', bar_name='b', freetext_search='c'))
    assert query.get_query_string() == 'foo_name="a" and bar_name="b" and (foo_name:"c" or bar_name:"c")'


def test_unary_filter_values_and_unknown_unary_filter(MyTestQuery):  # noqa: N803
    query = Query(
        filters__u=Filter(unary=True, value_to_q=lambda value_string_or_f, **_: Q(x=value_string_or_f)),
        filters__v=Filter(),
    ).bind(request=None)
    assert str(query.parse_query_string('u')) == "(AND: ('x', 'true'))"
    assert str(query.parse_query_string('!u')) == "(AND: ('x', 'false'))"

    with pytest.raises(QueryException) as e:
        query.parse_query_string('nope')

    assert str(e.value) == 'Unknown unary filter "nope", available filters: u, v'


def test_pk_lookups():
    query = Query(filters__x=Filter(attr=None)).bind(request=None)
    assert str(query.parse_query_string('pk=abc')) == "(AND: ('pk', 'abc'))"
    assert str(query.parse_query_string('x.pk=3')) == "(AND: ('pk', 3))"

    with pytest.raises(QueryException) as e:
        query.parse_query_string('pk>3')

    assert str(e.value) == 'Only = is supported for primary key lookup'


def test_errors_endpoint_global_errors_are_a_list(MyTestQuery):  # noqa: N803
    from iommi.query import default_endpoint__errors

    query = MyTestQuery().bind(request=req('get'))
    query.form.add_error('nope')
    assert default_endpoint__errors(query=query) == {'global': ['nope']}


def test_query_form():
    query = Query(
        filters__foo=Filter(attr='bar', freetext=True, field__include=True, field__help_text='helpful'),
        filters__callable_include=Filter(field__include=lambda query, **_: True),
        form__fields__freetext_search__display_name='Find',
    ).bind(request=req('get'))
    form = query.form
    assert form.attrs['method'] == 'get'
    assert form.actions.submit.__html__() == (
        '<button accesskey="s" data-iommi-filter-button="" name="-submit">Filter</button>'
    )
    assert form.fields.foo.attr == 'bar'
    assert form.fields.callable_include.attr == 'callable_include'
    assert form.fields.freetext_search.display_name == 'Find'
    assert 'helpful' not in form.__html__()


@pytest.mark.django_db
def test_query_auto_include_and_model():
    assert list(Query(auto__model=TFoo, auto__include=['a']).bind(request=None).filters.keys()) == ['a']
    query = Query(auto__model=TFoo, auto__default_included=False, filters__b__include=True).bind(request=None)
    assert list(query.filters.keys()) == ['b']

    with pytest.raises(AssertionError) as e:
        Query(auto__model=TFoo, model=TFoo).refine_done()

    assert str(e.value) == (
        "You can't use the auto feature and explicitly pass model. "
        "Either pass auto__model, or we will set the model for you from auto__rows"
    )


def test_filter_model_is_evaluated_and_choice_requires_choices():
    query = Query(filters__foo=Filter(model=lambda query, **_: TFoo)).bind(request=None)
    assert query.filters.foo.model is TFoo

    with pytest.raises(AssertionError) as e:
        Filter.choice().refine_done()

    assert str(e.value) == 'To use Filter.choice, you must pass the choices list'
