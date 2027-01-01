import json
from collections import defaultdict
from datetime import (
    date,
    datetime,
    time,
)
from urllib.parse import urlencode

import pytest
from bs4 import BeautifulSoup
from django.db import connection
from django.db.models import (
    F,
    QuerySet,
    Sum,
)
from django.http import HttpResponse
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.utils.safestring import mark_safe

from docs.models import (
    Album,
    Artist,
    Track,
)
from iommi import (
    LAST,
    Action,
    Fragment,
    Page,
    PaginatorTrigger,
    html,
)
from iommi._web_compat import Template
from iommi.base import (
    items,
    keys,
)
from iommi.declarative import get_members
from iommi.declarative.namespace import getattr_path
from iommi.endpoint import (
    InvalidEndpointPathException,
    find_target,
    perform_ajax_dispatch,
)
from iommi.form import (
    Field,
    Form,
)
from iommi.from_model import (
    get_field_by_name,
    register_search_fields,
)
from iommi.query import (
    Filter,
    Query,
)
from iommi.shortcut import (
    Namespace,
    Shortcut,
    get_shortcuts_by_name,
    is_shortcut,
    with_defaults,
)
from iommi.sql_trace import (
    SQL_DEBUG_LEVEL_ALL,
    set_sql_debug,
)
from iommi.table import (
    Cells,
    Column,
    DataRetrievalMethods,
    Struct,
    Table,
    bulk_delete__post_handler,
    datetime_formatter,
    ordered_by_on_list,
    register_cell_formatter,
    yes_no_formatter,
)
from tests.helpers import (
    req,
    request_with_middleware,
    staff_req,
    user_req,
    verify_html,
    verify_part_html,
    verify_table_html,
)
from tests.models import (
    T1,
    T2,
    AutomaticUrl,
    AutomaticUrl2,
    Bar,
    BooleanFromModelTestModel,
    ChoicesModel,
    CSVExportTestModel,
    DefaultsInForms,
    FieldFromModelOneToOneTest,
    Foo,
    FromModelWithInheritanceTest,
    OrderedItem,
    OrderedItemTranslation,
    QueryFromIndexesTestModel,
    Qux,
    SortKeyOnForeignKeyB,
    TBar,
    TBar2,
    TBaz,
    TFoo,
)

register_search_fields(model=TFoo, search_fields=['b'], allow_non_unique=True, overwrite=True)


def get_rows():
    return [Struct(foo="Hello", bar=17), Struct(foo="<evil/> &", bar=42)]


def explicit_table():
    columns = dict(
        foo=Column(),
        bar=Column.number(),
    )

    return Table(rows=get_rows(), columns=columns, attrs__class__another_class=True, attrs__id='table_id')


def declarative_table():
    class TestTable(Table):
        class Meta:
            @staticmethod
            def attrs__class__another_class(table, **_):
                return True

            @staticmethod
            def attrs__id(table, **_):
                return 'table_id'

        foo = Column()
        bar = Column.number()

    return TestTable(rows=get_rows())


@pytest.mark.parametrize('table_builder', [explicit_table, declarative_table])
def test_render_impl(table_builder):
    verify_table_html(
        table=table_builder(),
        # language=html
        expected_html="""
            <table class="another_class table" id="table_id">
                <thead>
                    <tr>
                        <th class="first_column iommi_sort_header subheader">
                            <a href="?order=foo"> Foo </a>
                        </th>
                        <th class="first_column iommi_sort_header subheader">
                            <a href="?order=bar"> Bar </a>
                        </th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td> Hello </td>
                        <td class="rj"> 17 </td>
                    </tr>
                    <tr>
                        <td> &lt;evil/&gt; &amp; </td>
                        <td class="rj"> 42 </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


def test_declaration_merge():
    class MyTable(Table):
        class Meta:
            columns__name = Column()

        bar = Column()

    assert {'name', 'bar'} == set(MyTable(rows=[]).bind(request=None).columns.keys())


def test_kwarg_column_config_injection():
    class MyTable(Table):
        foo = Column()

    table = MyTable(rows=[], columns__foo__extra__stuff="baz")
    table = table.bind(request=None)
    assert 'baz' == table.columns['foo'].extra.stuff


def test_bad_arg():
    with pytest.raises(TypeError) as e:
        Table(rows=[], columns__foo=Column(), foo=None)
    assert 'foo' in str(e.value)


def test_column_ordering():
    class MyTable(Table):
        foo = Column(after='bar')
        bar = Column()

    assert ['bar', 'foo'] == list(MyTable(rows=[]).bind(request=None).columns.keys())


def test_column_with_meta():
    class MyColumn(Column):
        class Meta:
            sortable = False

    class MyTable(Table):
        foo = MyColumn()
        bar = MyColumn.icon('history')

    table = MyTable(rows=[])
    table = table.bind(request=None)
    assert not table.columns['foo'].sortable
    assert not table.columns['bar'].sortable


@pytest.mark.django_db
def test_django_table():
    f1 = TFoo.objects.create(a=17, b="Hej")
    f2 = TFoo.objects.create(a=42, b="Hopp")

    b1 = TBar.objects.create(foo=f1, c=True)
    b2 = TBar.objects.create(foo=f2, c=False)

    class TestTable(Table):
        foo_a = Column.number(attr='foo__a')
        foo_b = Column(attr='foo__b')
        foo = Column.choice_queryset(
            model=TFoo,
            choices=lambda table, **_: TFoo.objects.all(),
            filter__include=True,
            bulk__include=True,
        )

    t = TestTable(rows=TBar.objects.all().order_by('pk'))
    t = t.bind(request=req('get'))

    assert list(t.columns['foo'].choices) == list(TFoo.objects.all())

    assert t.bulk._is_bound
    assert list(t.bulk.fields['foo'].choices) == list(TFoo.objects.all())

    assert t.query.form._is_bound
    assert list(t.query.form.fields['foo'].choices) == list(TFoo.objects.all())

    verify_table_html(
        table=t,
        # language=html
        expected_html=f"""
            <table class="table" >
                <thead>
                    <tr>
                        <th class="first_column subheader" title="Select all">
                            <i class="fa fa-check-square-o" onclick="iommi_table_js_select_all(this, false)"> </i>
                        </th>
                        <th class="first_column iommi_sort_header subheader">
                            <a href="?order=foo_a"> Foo a </a>
                        </th>
                        <th class="first_column iommi_sort_header subheader">
                            <a href="?order=foo_b"> Foo b </a>
                        </th>
                        <th class="first_column iommi_sort_header subheader">
                            <a href="?order=foo"> Foo </a>
                        </th>
                    </tr>
                </thead>
                <tbody>
                    <tr data-pk="{b1.pk}">
                        <td> <input class="checkbox" name="pk_{b1.pk}" type="checkbox"/> </td>
                        <td class="rj"> 17 </td>
                        <td> Hej </td>
                        <td> Foo(17, Hej) </td>

                    </tr>
                    <tr data-pk="{b2.pk}">
                        <td> <input class="checkbox" name="pk_{b2.pk}" type="checkbox"/> </td>
                        <td class="rj"> 42 </td>
                        <td> Hopp </td>
                        <td> Foo(42, Hopp) </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


def test_inheritance():
    class FooTable(Table):
        foo = Column()

    class BarTable(Table):
        bar = Column()

    class TestTable(FooTable, BarTable):
        another = Column()

    t = TestTable(rows=[]).bind(request=None)
    assert list(t.columns.keys()) == ['foo', 'bar', 'another']


def test_output():
    class TestTable(Table):
        class Meta:
            attrs__class__foo = True
            attrs__id = 'table_id'

        foo = Column()
        bar = Column.number()
        icon = Column.icon('history', group="group")
        edit = Column.edit(group="group")
        delete = Column.delete()

    rows = [
        Struct(foo="Hello räksmörgås ><&>", bar=17, get_absolute_url=lambda: '/somewhere/'),
    ]

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="foo table"  id="table_id">
                <thead>
                    <tr>
                        <th class="superheader" colspan="1"> </th>
                        <th class="superheader" colspan="1"> </th>
                        <th class="superheader" colspan="2"> group </th>
                        <th class="superheader" colspan="1"> </th>
                    </tr>
                    <tr>
                        <th class="first_column iommi_sort_header subheader"> <a href="?order=foo"> Foo </a> </th>
                        <th class="first_column iommi_sort_header subheader"> <a href="?order=bar"> Bar </a> </th>
                        <th class="first_column subheader"> </th>
                        <th class="subheader"> Edit </th>
                        <th class="first_column subheader"> Delete </th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td> Hello räksmörgås &gt;&lt;&amp;&gt; </td>
                        <td class="rj"> 17 </td>
                        <td> <i class="fa fa-history fa-lg"> </i> </td>
                        <td> <a href="/somewhere/edit/"> <i class="fa fa-lg fa-pencil-square-o"> </i> Edit </a> </td>
                        <td> <a href="/somewhere/delete/"> <i class="fa fa-lg fa-trash-o"> </i> Delete </a> </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


def test_generator():
    class TestTable(Table):
        foo = Column()
        bar = Column()

    rows = (x for x in [Struct(foo="foo", bar="bar")])

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr>
                        <th class="first_column iommi_sort_header subheader"> <a href="?order=foo"> Foo </a> </th>
                        <th class="first_column iommi_sort_header subheader"> <a href="?order=bar"> Bar </a> </th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td> foo </td>
                        <td> bar </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


@pytest.fixture
def NoSortTable():  # noqa: N802
    class NoSortTable(Table):
        class Meta:
            sortable = False

    return NoSortTable


def test_display_name(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        foo = Column(display_name="Bar")

    rows = [Struct(foo="foo")]

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr> <th class="first_column subheader"> Bar </th> </tr>
                </thead>
                <tbody>
                    <tr> <td> foo </td> </tr>
                </tbody>
            </table>
        """,
    )


def test_link(NoSortTable):  # noqa: N803  # noqa: N803
    class TestTable(NoSortTable):
        foo = Column.link(cell__url='https://whereever', cell__url_title="whatever")
        bar = Column.link(cell__value='bar', cell__url_title=lambda value, **_: "url_title_goes_here")

    rows = [Struct(foo='foo', bar=Struct(get_absolute_url=lambda: '/get/absolute/url/result'))]

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr>
                        <th class="first_column subheader"> Foo </th>
                        <th class="first_column subheader"> Bar </th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td> <a href="https://whereever" title="whatever"> foo </a> </td>
                        <td> <a href="/get/absolute/url/result" title="url_title_goes_here"> bar </a> </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


def test_cell__url_with_attr(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        foo = Column(
            cell__url='https://whereever', cell__url_title="whatever", cell__link__attrs__class__custom='custom'
        )

    rows = [Struct(foo='foo', bar=Struct(get_absolute_url=lambda: '/get/absolute/url/result'))]

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr>
                        <th class="first_column subheader"> Foo </th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td> <a class="custom" href="https://whereever" title="whatever"> foo </a> </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


def test_css_class(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        foo = Column(header__attrs__class__some_class=True, cell__attrs__class__bar=True)

    rows = [Struct(foo="foo")]

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr>
                        <th class="first_column some_class subheader"> Foo </th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td class="bar"> foo </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


def test_header_url(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        foo = Column(header__url="/some/url")

    rows = [Struct(foo="foo")]

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr>
                        <th class="first_column iommi_sort_header subheader"> <a href="/some/url"> Foo </a> </th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td> foo </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


def test_include(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        foo = Column()
        bar = Column(include=False)

    rows = [Struct(foo="foo", bar="bar")]

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr> <th class="first_column subheader"> Foo </th> </tr>
                </thead>
                <tbody>
                    <tr> <td> foo </td> </tr>
                </tbody>
            </table>
        """,
    )


def test_include_lambda(NoSortTable):  # noqa: N803
    def include_callable(table, column, **_):
        assert isinstance(table, TestTable)
        assert column._name == 'bar'
        return False

    class TestTable(NoSortTable):
        foo = Column()
        bar = Column.icon('foo', include=include_callable)

    rows = [Struct(foo="foo", bar="bar")]

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr> <th class="first_column subheader"> Foo </th> </tr>
                </thead>
                <tbody>
                    <tr> <td> foo </td> </tr>
                </tbody>
            </table>
        """,
    )


def test_attr(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        foo = Column()
        bar = Column(attr='foo')

    rows = [Struct(foo="foo")]

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr>
                        <th class="first_column subheader"> Foo </th>
                        <th class="first_column subheader"> Bar </th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td> foo </td>
                        <td> foo </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


def test_cells_are_refine_done_once_per_table():
    refine_done_calls = []

    class MyCells(Cells):
        def refine_done(self, parent=None):
            refine_done_calls.append(self)
            return super().refine_done(parent=parent)

    table = Table(
        columns__a=Column(),
        rows=[Struct(a=1), Struct(a=2), Struct(a=3)],
        cells_class=MyCells,
        row__attrs__class__odd=lambda row, **_: row.a % 2 == 1,
    ).bind(request=req('get'))
    all_cells = list(table.cells_for_rows())

    # Refine done gives the same result for every row, but every row is bound on its own
    assert len(refine_done_calls) == 1
    assert [(cells.row.a, cells.row_index) for cells in all_cells] == [(1, 0), (2, 1), (3, 2)]
    assert [cells.attrs['class'] for cells in all_cells] == [dict(odd=True), dict(odd=False), dict(odd=True)]
    assert len({id(cells) for cells in all_cells}) == 3


# noinspection HtmlUnknownAttribute
def test_attrs(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        class Meta:
            attrs__class__classy = True

            @staticmethod
            def attrs__foo(**_):
                return 'bar'

            row__attrs__class__classier = True

            @staticmethod
            def row__attrs__foo(**_):
                return "quux"

        yada = Column()

    verify_table_html(
        table=TestTable(rows=[Struct(yada=1), Struct(yada=2)]),
        # language=html
        expected_html="""
            <table class="classy table"  foo="bar">
                <thead>
                    <tr>
                        <th class="first_column subheader"> Yada </th>
                    </tr>
                </thead>
                <tbody>
                    <tr class="classier" foo="quux">
                        <td> 1 </td>
                    </tr>
                    <tr class="classier" foo="quux">
                        <td> 2 </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


# noinspection HtmlUnknownAttribute
def test_attrs_new_syntax(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        class Meta:
            attrs__class__classy = True

            @staticmethod
            def attrs__foo(table, **_):
                return 'bar'

            row__attrs__class__classier = True

            @staticmethod
            def row__attrs__foo(table, **_):
                return 'quux'

        yada = Column()

    verify_table_html(
        table=TestTable(rows=[Struct(yada=1), Struct(yada=2)]),
        # language=html
        expected_html="""
            <table class="classy table"  foo="bar">
                <thead>
                    <tr>
                        <th class="first_column subheader"> Yada </th>
                    </tr>
                </thead>
                <tbody>
                    <tr class="classier" foo="quux">
                        <td> 1 </td>
                    </tr>
                    <tr class="classier" foo="quux">
                        <td> 2 </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


def test_column_presets(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        icon = Column.icon('some-icon')
        edit = Column.edit()
        delete = Column.delete()
        download = Column.download()
        run = Column.run()
        select = Column.select(after='run')
        boolean = Column.boolean()
        link = Column.link(cell__format="Yadahada name")
        number = Column.number()

    rows = [
        Struct(
            pk=123,
            get_absolute_url=lambda: "http://yada/",
            boolean=lambda: True,
            link=Struct(get_absolute_url=lambda: "http://yadahada/"),
            number=123,
        )
    ]
    table = TestTable(rows=rows)

    verify_table_html(
        table=table,
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr>
                        <th class="first_column subheader" />
                        <th class="first_column subheader">Edit </th>
                        <th class="first_column subheader">Delete </th>
                        <th class="first_column subheader">Download </th>
                        <th class="first_column subheader">Run </th>
                        <th class="first_column subheader" title="Select all">
                            <i class="fa fa-check-square-o" onclick="iommi_table_js_select_all(this, false)"></i>
                        </th>
                        <th class="first_column subheader"> Boolean </th>
                        <th class="first_column subheader"> Link </th>
                        <th class="first_column subheader"> Number </th>
                    </tr>
                </thead>
                <tbody>
                    <tr data-pk="123">
                        <td> <i class="fa fa-lg fa-some-icon" /> </td>
                        <td> <a href="http://yada/edit/"> <i class="fa fa-lg fa-pencil-square-o"/> Edit </a> </td>
                        <td> <a href="http://yada/delete/"> <i class="fa fa-lg fa-trash-o"/> Delete </a> </td>
                        <td> <a href="http://yada/download/"> <i class="fa fa-download fa-lg"/> Download </a> </td>
                        <td> <a href="http://yada/run/"> Run </a> </td>
                        <td> <input class="checkbox" name="pk_0" type="checkbox"/> </td> <td> <i class="fa fa-check" title="Yes" /> </td>
                        <td> <a href="http://yadahada/"> Yadahada name </a> </td>
                        <td class="rj"> 123 </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


def test_select_column_preset(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        select = Column.select()
        checked_select = Column.select(extra__checked=True)
        named_select = Column.select(extra__checkbox_name='banana')

    verify_table_html(
        table=TestTable(rows=[Struct()]),
        # language=HTML
        expected_html='''
            <table class="table" >
                <thead>
                    <tr>
                        <th class="first_column subheader" title="Select all">
                            <i class="fa fa-check-square-o" onclick="iommi_table_js_select_all(this, false)"> </i>
                        </th>
                        <th class="first_column subheader" title="Select all">
                            <i class="fa fa-check-square-o" onclick="iommi_table_js_select_all(this, false)"> </i>
                        </th>
                        <th class="first_column subheader" title="Select all">
                            <i class="fa fa-check-square-o" onclick="iommi_table_js_select_all(this, false)"> </i>
                        </th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td> <input class="checkbox" name="pk_0" type="checkbox"/> </td>
                        <td> <input checked="" class="checkbox" name="pk_0" type="checkbox"/> </td>
                        <td> <input class="checkbox" name="banana_0" type="checkbox"/> </td>
                    </tr>
                </tbody>
            </table>
        ''',
    )


@pytest.mark.skipif(pytest.__name__ == 'hammett', reason='hammett has problems with this warns() thing')
def test_column_select_shortcut_no_override_call_target(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        select = Column.select()

    TestTable().bind()


@pytest.mark.django_db
def test_column_filters():
    class TestTable(Table):
        class Meta:
            auto__model = TFoo
            columns__a__filter__include = True
            columns__edit = Column.edit()

    t = TestTable().bind()

    assert list(t.query.filters.keys()) == ['a']
    assert list(t.query.form.fields.keys()) == ['a']


@pytest.mark.django_db
def test_column_filter_include():
    t = Table(
        auto__model=TFoo,
        columns__a__filter__include=False,
        columns__a__filter__field__include=True,
    ).bind()
    assert list(t.query.filters.keys()) == []
    assert list(t.query.form.fields.keys()) == []


@pytest.mark.django_db
def test_column_filter_include_order():
    t = Table(
        auto__model=TFoo,
        columns__a__filter__include=lambda **_: False,
        columns__a__filter__field__include=False,
        columns__b__filter__include=lambda **_: True,
        columns__b__filter__field__include=True,
    ).bind()
    assert list(t.query.filters.keys()) == ['b']
    assert list(t.query.form.fields.keys()) == ['b']


@pytest.mark.django_db
def test_column_filter_include_lambda():
    t = Table(
        auto__model=TFoo,
        columns__a__filter__include=lambda **_: False,
        columns__a__filter__field__include=True,
    ).bind()
    assert list(t.query.filters.keys()) == []
    assert list(t.query.form.fields.keys()) == []


@pytest.mark.django_db
def test_column_filter_include_lambda2():
    t = Table(
        auto__model=TFoo,
        columns__b__filter__include=lambda **_: False,
        columns__b__filter__field__include=True,
    ).bind()
    assert list(t.query.filters.keys()) == []
    assert list(t.query.form.fields.keys()) == []


@pytest.mark.django_db
def test_django_table_pagination():
    for x in range(30):
        TFoo(a=x, b="foo").save()

    class TestTable(Table):
        a = Column.number(sortable=False)  # turn off sorting to not get the link with random query params
        b = Column(include=False)  # should still be able to filter on this though!

    a, b, c, d = TFoo.objects.all().order_by('pk')[:4]

    verify_table_html(
        table=TestTable(rows=TFoo.objects.all().order_by('pk')),
        query=dict(page_size=2, page=1, query='b="foo"'),
        # language=html
        expected_html=f"""
            <table class="table" >
                <thead>
                    <tr> <th class="first_column subheader"> A </th> </tr>
                </thead>
                <tbody>
                    <tr data-pk="{a.pk}"> <td class="rj"> 0 </td> </tr>
                    <tr data-pk="{b.pk}"> <td class="rj"> 1 </td> </tr>
                </tbody>
            </table>
        """,
    )

    verify_table_html(
        table=TestTable(rows=TFoo.objects.all().order_by('pk')),
        query=dict(page_size=2, page=2, query='b="foo"'),
        # language=html
        expected_html=f"""
            <table class="table" >
                <thead>
                    <tr> <th class="first_column subheader"> A </th> </tr>
                </thead>
                <tbody>
                    <tr data-pk="{c.pk}"> <td class="rj"> 2 </td> </tr>
                    <tr data-pk="{d.pk}"> <td class="rj"> 3 </td> </tr>
                </tbody>
            </table>
        """,
    )


@pytest.mark.django_db
def test_page_size():
    for x in range(10):
        TFoo(a=x, b='foo').save()

    class TestTable(Table):
        class Meta:
            page_size = 3

            @staticmethod
            def rows(**_):
                return TFoo.objects.all()

        a = Column()

    a, b, c, d = TFoo.objects.all()[:4]

    verify_table_html(
        table=TestTable(),
        find__name='tbody',
        # language=html
        expected_html=f"""
            <tbody>
                <tr data-pk="{a.pk}"> <td> 0 </td> </tr>
                <tr data-pk="{b.pk}"> <td> 1 </td> </tr>
                <tr data-pk="{c.pk}"> <td> 2 </td> </tr>
            </tbody>
        """,
    )

    verify_table_html(
        table=TestTable(),
        query=dict(page_size=2),
        find__name='tbody',
        # language=html
        expected_html=f"""
            <tbody>
                <tr data-pk="{a.pk}"> <td> 0 </td> </tr>
                <tr data-pk="{b.pk}"> <td> 1 </td> </tr>
            </tbody>
        """,
    )

    verify_table_html(
        table=TestTable(),
        query=dict(page_size='string'),
        find__name='tbody',
        # language=html
        expected_html=f"""
            <tbody>
                <tr data-pk="{a.pk}"> <td> 0 </td> </tr>
                <tr data-pk="{b.pk}"> <td> 1 </td> </tr>
                <tr data-pk="{c.pk}"> <td> 2 </td> </tr>
            </tbody>
        """,
    )


def test_max_page_size_clamps_configured_and_requested_page_size():
    rows = [Struct(pk=i, value=i) for i in range(1, 11)]
    table = Table(
        rows=rows,
        columns__value=Column(),
        page_size=8,
        max_page_size=lambda user, **_: 4 if not user.is_authenticated else 6,
    )

    assert table.bind(request=req('get')).paginator.page_size == 4
    assert table.bind(request=req('get', page_size=7)).paginator.page_size == 4
    assert table.bind(request=user_req('get', page_size=7)).paginator.page_size == 6


def test_callable_page_size_is_evaluated():
    table = Table(
        rows=[Struct(pk=i, value=i) for i in range(1, 6)],
        columns__value=Column(),
        page_size=lambda user, **_: 3,
        max_page_size=4,
    ).bind(request=req('get'))

    assert table.paginator.page_size == 3


@pytest.mark.django_db
def test_bulk_edit_table():
    assert TFoo.objects.all().count() == 0

    foos = [
        TFoo.objects.create(a=1, b=""),
        TFoo.objects.create(a=2, b=""),
        TFoo.objects.create(a=3, b=""),
        TFoo.objects.create(a=4, b=""),
    ]

    class TestTable(Table):
        a = Column.integer(
            sortable=False, bulk__include=True
        )  # turn off sorting to not get the link with random query params
        b = Column(bulk__include=True)

        class Meta:
            rows = TFoo.objects.all().order_by('pk')

    result = (
        TestTable()
        .bind(
            request=req('get'),
        )
        .__html__()
    )
    assert '<form action="" enctype="multipart/form-data" method="post">' in result, result
    assert '<button accesskey="s" name="-bulk/submit">Bulk change</button>' in result, result

    def post_bulk_edit(table, pks, queryset, updates, **_):
        assert isinstance(table, TestTable)
        assert isinstance(queryset, QuerySet)
        assert {x.pk for x in queryset} == {foos[0].pk, foos[1].pk}
        assert set(pks) == {foos[0].pk, foos[1].pk}
        assert updates == dict(a=0, b='changed')

    # The most important part of the test: don't bulk update with an invalid form!
    t = TestTable(post_bulk_edit=post_bulk_edit).bind(
        request=req(
            'post', **{f'pk_{x.pk}': '' for x in foos[:2]}, **{'bulk/a': 'asd', 'bulk/b': 'changed', '-bulk/submit': ''}
        ),
    )
    assert t._is_bound
    assert t.bulk._name == 'bulk'
    t.render_to_response()

    assert [(x.pk, x.a, x.b) for x in TFoo.objects.all()] == [
        (foos[0].pk, 1, ''),
        (foos[1].pk, 2, ''),
        (foos[2].pk, 3, ''),
        (foos[3].pk, 4, ''),
    ]

    # Now do the bulk update
    t = TestTable(post_bulk_edit=post_bulk_edit).bind(
        request=req(
            'post', **{f'pk_{x.pk}': '' for x in foos[:2]}, **{'bulk/a': '0', 'bulk/b': 'changed', '-bulk/submit': ''}
        ),
    )
    assert t._is_bound
    assert t.bulk._name == 'bulk'
    t.render_to_response()

    assert [(x.pk, x.a, x.b) for x in TFoo.objects.all()] == [
        (foos[0].pk, 0, 'changed'),
        (foos[1].pk, 0, 'changed'),
        (foos[2].pk, 3, ''),
        (foos[3].pk, 4, ''),
    ]

    # Test that empty field means "no change", even with the form set to not parse empty as None
    t = TestTable(
        # TODO: this doesn't do anything, but imo it should work :(
        # bulk__fields__b__parse_empty_string_as_none=False,
        columns__b__bulk__parse_empty_string_as_none=False,
    ).bind(
        request=req('post', **{f'pk_{x.pk}': '' for x in foos[:2]}, **{'bulk/a': '', 'bulk/b': '', '-bulk/submit': ''}),
    )
    t.render_to_response()
    assert t.bulk.fields.b.value == ''
    assert [(x.pk, x.a, x.b) for x in TFoo.objects.all()] == [
        (foos[0].pk, 0, 'changed'),
        (foos[1].pk, 0, 'changed'),
        (foos[2].pk, 3, ''),
        (foos[3].pk, 4, ''),
    ]

    # Test edit all feature
    TestTable().bind(
        request=req('post', _all_pks_='1', **{'bulk/a': '11', 'bulk/b': 'changed2', '-bulk/submit': ''}),
    ).render_to_response()

    assert [(x.pk, x.a, x.b) for x in TFoo.objects.all()] == [
        (foos[0].pk, 11, 'changed2'),
        (foos[1].pk, 11, 'changed2'),
        (foos[2].pk, 11, 'changed2'),
        (foos[3].pk, 11, 'changed2'),
    ]


@pytest.mark.django_db
def test_bulk_edit_all_multiple_tables():
    assert TFoo.objects.all().count() == 0

    foos = [
        TFoo.objects.create(a=1, b=""),
        TFoo.objects.create(a=2, b=""),
        TFoo.objects.create(a=3, b=""),
        TFoo.objects.create(a=4, b=""),
    ]

    class FirstTable(Table):
        a = Column.integer(sortable=False, bulk__include=True)
        b = Column()
        class Meta:
            page_size = 2
            rows = TFoo.objects.all().order_by('pk')

    class SecondTable(Table):
        a = Column.integer(sortable=False)
        b = Column(bulk__include=True)

        class Meta:
            page_size = 2
            rows = TFoo.objects.all().order_by('pk')

    p = Page(parts__first_table=FirstTable(), parts__second_table=SecondTable()).bind(request=req('get'))
    # These asserts are assumptions for the later requests and asserts to make sense
    assert p.parts.first_table.bulk.fields._all_pks_.iommi_path == "_all_pks_"
    assert p.parts.first_table.bulk.fields.a.iommi_path == "bulk/a"
    assert p.parts.first_table.bulk.actions.submit.iommi_path == "bulk/submit"
    assert p.parts.second_table.bulk.fields._all_pks_.iommi_path == "bulk/_all_pks_"
    assert p.parts.second_table.bulk.fields.b.iommi_path == "bulk/b"
    assert p.parts.second_table.bulk.actions.submit.iommi_path == "second_table/bulk/submit"

    result = p.__html__()
    assert '<button accesskey="s" name="-bulk/submit">Bulk change</button>' in result, result
    assert '<button accesskey="s" name="-second_table/bulk/submit">Bulk change</button>' in result, result

    # Test edit all on first table
    Page(
        parts__first_table=FirstTable(),
        parts__second_table=SecondTable()
    ).bind(
        request=req('post', **{'_all_pks_': '1', 'bulk/a': '11', '-bulk/submit': ''}),
    ).render_to_response()

    assert [(x.pk, x.a, x.b) for x in TFoo.objects.all()] == [
        (foos[0].pk, 11, ''),
        (foos[1].pk, 11, ''),
        (foos[2].pk, 11, ''),
        (foos[3].pk, 11, ''),
    ]

    # Test edit all on second table
    Page(
        parts__first_table=FirstTable(),
        parts__second_table=SecondTable()
    ).bind(
        request=req('post', **{'bulk/_all_pks_': '1', 'bulk/b': 'changed2', '-second_table/bulk/submit': ''}),
    ).render_to_response()

    assert [(x.pk, x.a, x.b) for x in TFoo.objects.all()] == [
        (foos[0].pk, 11, 'changed2'),
        (foos[1].pk, 11, 'changed2'),
        (foos[2].pk, 11, 'changed2'),
        (foos[3].pk, 11, 'changed2'),
    ]

@pytest.mark.django_db
def test_bulk_edit_filtered():
    foo1 = TFoo.objects.create(a=1, b="")
    foo2 = TFoo.objects.create(a=2, b="")

    class TestTable(Table):
        class Meta:
            rows = TFoo.objects.all()

        a = Column(filter__include=True)
        b = Column(bulk__include=True)

    response = (
        TestTable()
        .bind(
            request=req(
                'post',
                **{
                    '_all_pks_': '1',
                    'a': '1',
                    'bulk/b': 'banana',
                    '-bulk/submit': '',
                },
            ),
        )
        .render_to_response()
    )

    assert response.status_code == 302
    foo1.refresh_from_db()
    assert foo1.b == 'banana'

    foo2.refresh_from_db()
    assert foo2.b == ''


@pytest.mark.django_db
def test_bulk_edit_advance_filtered():
    foo1 = TFoo.objects.create(a=1, b="")
    foo2 = TFoo.objects.create(a=2, b="")

    class TestTable(Table):
        class Meta:
            rows = TFoo.objects.all()

        a = Column(filter__include=True)
        b = Column(bulk__include=True)

    response = (
        TestTable()
        .bind(
            request=req(
                'post',
                url='?' + urlencode({'-query/query': 'a=1'}),
                **{
                    '_all_pks_': '1',
                    'bulk/b': 'banana',
                    '-bulk/submit': '',
                },
            ),
        )
        .render_to_response()
    )

    assert response.status_code == 302
    foo1.refresh_from_db()
    assert foo1.b == 'banana'

    foo2.refresh_from_db()
    assert foo2.b == ''


@pytest.mark.django_db
def test_bulk_edit_fk():
    foo1 = TFoo.objects.create(a=1, b="")
    foo2 = TFoo.objects.create(a=2, b="")

    bar = TBar.objects.create(c=True, foo=foo1)

    class TestTable(Table):
        class Meta:
            rows = TBar.objects.all()

        foo = Column(bulk__include=True)

    response = (
        TestTable()
        .bind(
            request=req(
                'post',
                **{
                    '_all_pks_': '1',
                    'bulk/foo': str(foo2.pk),
                    '-bulk/submit': '',
                },
            ),
        )
        .render_to_response()
    )

    assert response.status_code == 302
    bar.refresh_from_db()
    assert bar.foo == foo2


@pytest.mark.django_db
def test_bulk_edit_m2m():
    foo1 = TFoo.objects.create(a=1, b="")
    foo2 = TFoo.objects.create(a=2, b="")

    baz = TBaz.objects.create()
    baz.foo.set([foo1])

    class TestTable(Table):
        class Meta:
            rows = TBaz.objects.all()

            @staticmethod
            def post_bulk_edit(m2m_updates, **_):
                assert m2m_updates == dict(foo=[foo2])

        foo = Column.from_model(
            model=TBaz,
            model_field_name='foo',
            bulk__include=True,
        )

    response = (
        TestTable()
        .bind(
            request=req(
                'post',
                **{
                    '_all_pks_': '1',
                    'bulk/foo': str(foo2.pk),
                    '-bulk/submit': '',
                },
            ),
        )
        .render_to_response()
    )

    assert response.status_code == 302
    baz.refresh_from_db()
    assert list(baz.foo.all()) == [foo2]


@pytest.mark.django_db
def test_bulk_edit_custom_response():
    class TestTable(Table):
        class Meta:
            @staticmethod
            def post_bulk_edit(**_):
                return HttpResponse('custom response')

        a = Column(bulk__include=True)

    t = TestTable(rows=TFoo.objects.none()).bind(
        request=req('post', **{'bulk/a': '1', '-bulk/submit': ''}),
    )
    assert t.render_to_response().content == b'custom response'


@pytest.mark.skip('Django trips up on update when there is an annotation to a foreign table')
@pytest.mark.django_db
def test_django_broken_update():
    TBar.objects.annotate(a=F('foo__a')).order_by('a').update(c=True)

    assert True


@pytest.mark.django_db
def test_bulk_edit_with_annotate():
    assert TBar.objects.all().count() == 0

    tbar = TBar.objects.create(
        c=False,
        foo=TFoo.objects.create(a=2, b=''),
    )

    class TestTable(Table):
        class Meta:
            rows = TBar.objects.annotate(a=F('foo__a'))
            default_sort_order = 'a'

        a = Column()
        c = Column(
            bulk__include=True,
        )

    TestTable().bind(
        request=req(
            'post',
            **{
                f'pk_{tbar.pk}': '',
                'bulk/c': 'True',
                '-bulk/submit': '',
            },
        ),
    ).render_to_response()

    x = TBar.objects.get()
    assert (x.pk, x.c) == (tbar.pk, True)


@pytest.mark.django_db
def test_bulk_edit_from_model_has_tristate_for_booleans():
    t = Table(
        auto__model=BooleanFromModelTestModel,
        columns__b__bulk__include=True,
    )

    t2 = t.bind(request=req('get'))
    assert t2.bulk.fields.b.iommi_shortcut_stack[0] == 'boolean_tristate'


def test_from_model_field():
    class MyTable(Table):
        class Meta:
            model = TBar

        c = Column.from_model(
            model_field=TBar.c.field,
            filter__include=True,
        )
        foo_a = Column.from_model(attr='foo__a', model_field=TFoo.a.field)

    f = MyTable().bind()
    assert list(f.columns.keys()) == ['c', 'foo_a']
    assert f.columns['foo_a'].attr == 'foo__a'


@pytest.mark.django_db
def test_bulk_edit_container():
    t = Table(
        auto__model=BooleanFromModelTestModel,
        columns__b__bulk__include=True,
        bulk_container__tag='megatag',
        bulk_container__attrs__class__foo=True,
    ).bind(request=req('get'))
    assert '<megatag class="foo">' in str(t)


@pytest.mark.django_db
def test_bulk_edit_for_m2m_relations():
    f1 = TFoo.objects.create(a=1, b='a')
    f2 = TFoo.objects.create(a=2, b='b')
    baz = TBaz.objects.create()
    baz.foo.set([f1, f2])

    t = Table(
        auto__model=TBaz,
        columns__foo__bulk__include=True,
    ).bind(request=req('post', _all_pks_='1', **{'bulk/foo': [f1.pk], '-bulk/submit': ''}))
    t.render_to_response()
    baz.refresh_from_db()
    assert list(baz.foo.all()) == [f1]


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_bulk_delete():
    TFoo.objects.create(a=1, b='a')
    TFoo.objects.create(a=2, b='b')
    table = Table(
        auto__model=TFoo,
        bulk__actions__delete__include=True,
    ).refine_done()
    t = table.bind(request=req('post', _all_pks_='1', **{'-delete': ''}))
    assert 'Are you sure you want to delete these' in t.render_to_response().content.decode()

    t = table.bind(request=req('post', _all_pks_='1', **{'-delete': '', 'confirmed': 'confirmed'}))
    response = t.render_to_response()
    assert response.status_code == 302, response.content.decode()

    assert TFoo.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize('trigger', [None, *list(PaginatorTrigger)])
def test_bulk_delete_uses_overridden_delete_queryset(trigger):
    item = OrderedItem.objects.create(sort_order=1)
    translation = OrderedItemTranslation.objects.create(item=item, title='translation')
    other_item = OrderedItem.objects.create(sort_order=2)
    other_translation = OrderedItemTranslation.objects.create(item=other_item, title='other translation')

    class MappedTable(Table):
        def get_delete_queryset(self, prefix='pk_'):
            source = super().get_delete_queryset(prefix=prefix)
            return OrderedItem.objects.filter(pk__in=source.values_list('item_id', flat=True))

    table = MappedTable(
        auto__model=OrderedItemTranslation,
        rows=OrderedItemTranslation.objects.select_related('item').order_by('item__sort_order'),
        page_size=1,
        parts__page__trigger=trigger,
        bulk__actions__delete__include=True,
    ).refine_done()

    selected = {f'pk_{translation.pk}': ''}
    t = table.bind(request=req('post', **selected, **{'-delete': ''}))
    assert 'Are you sure you want to delete these' in t.render_to_response().content.decode()

    t = table.bind(request=req('post', **selected, confirmed='confirmed', **{'-delete': ''}))
    response = t.render_to_response()

    assert response.status_code == 302, response.content.decode()
    assert not OrderedItem.objects.filter(pk=item.pk).exists()
    assert not OrderedItemTranslation.objects.filter(pk=translation.pk).exists()
    assert OrderedItem.objects.filter(pk=other_item.pk).exists()
    assert OrderedItemTranslation.objects.filter(pk=other_translation.pk).exists()


@pytest.mark.django_db
def test_bulk_delete_all_uses_original_rows():
    TFoo.objects.create(a=1, b='a')
    TFoo.objects.create(a=2, b='b')
    TFoo.objects.create(a=3, b='a')
    table = Table(
        rows=TFoo.objects.all().filter(b='a'),
        page_size=1,
        bulk__actions__delete__include=True,
    )

    t = table.bind(request=req('post', _all_pks_='1', **{'-delete': ''}))

    assert 'Are you sure you want to delete these' in t.render_to_response().content.decode()

    t = table.bind(request=req('post', _all_pks_='1', confirmed='confirmed', **{'-delete': ''}))
    response = t.render_to_response()

    assert response.status_code == 302, response.content.decode()
    # Deleting all should not have touched objects in TFoo that were not in rows.
    assert list(TFoo.objects.all().order_by('a').values_list('a', flat=True)) == [2]


@pytest.mark.django_db
def test_bulk_include_false():
    table = Table(
        auto__rows=TFoo.objects.all(),
        columns__a__bulk__include=True,
        bulk__include=False,
    ).bind(request=req('get'))

    assert table.bulk is None
    # we want to see that we can render the table with no crash
    table.__html__()


@pytest.mark.django_db
def test_bulk_delete_all_respects_query():
    TFoo.objects.create(a=1, b='a')
    TFoo.objects.create(a=2, b='b')
    TFoo.objects.create(a=3, b='a')
    table = Table(
        auto__model=TFoo,
        page_size=1,
        bulk__actions__delete__include=True,
        columns__b__filter__include=True,
    ).refine_done()
    t = table.bind(request=req('post', b='a', _all_pks_='1', **{'-delete': ''}))

    assert 'Are you sure you want to delete these' in t.render_to_response().content.decode()

    t = table.bind(request=req('post', b='a', _all_pks_='1', confirmed='confirmed', **{'-delete': ''}))
    response = t.render_to_response()

    assert response.status_code == 302, response.content.decode()
    # Deleting all should not have touched objects in TFoo that were filtered out.
    assert list(TFoo.objects.all().order_by('a').values_list('a', flat=True)) == [2]


def test_bulk_delete_post_handler_does_nothing_on_invalid_form():
    assert bulk_delete__post_handler(table=None, form=Struct(is_valid=lambda: False)) is None


@pytest.mark.django_db
def test_bulk_custom_action_on_list():
    class Row:
        def __init__(self, name):
            self.name = name

        def __eq__(self, other):
            return self.name == other.name

    selected = []

    def my_handler(table, **_):
        nonlocal selected
        selected = table.selection()

    table = Table(
        page_size=None,
        rows=[
            Row('Kaa'),
            Row('Nagini'),
            Row('Mrs. Plithiver'),
        ],
        columns__name=Column(),
        bulk__actions__my_handler=Action.submit(post_handler=my_handler),
    )
    verify_table_html(
        table=table.bind(request=req('get')),
        find__class="links",
        # language=html
        expected_html="""
            <div class="links">
                <button accesskey="s" name="-my_handler"> Submit </button>
            </div>
        """,
    )
    response = table.bind(request=req('post', pk_1='on', **{'-my_handler': ''})).render_to_response()
    assert response.status_code == 200, response.content.decode()
    assert selected == [Row(name='Nagini')]


@pytest.mark.django_db
def test_bulk_fields_empty_by_default():
    t = Table(
        auto__model=DefaultsInForms,
        columns__name__bulk__include=True,
        columns__number__bulk__include=True,
    ).bind()
    assert t.bulk.fields.name.initial is None
    assert t.bulk.fields.number.initial is None

    t = Table(
        auto__model=DefaultsInForms,
        columns__name__bulk__include=True,
        columns__number__bulk__include=True,
        columns__number__bulk__initial=11,
    ).bind()
    assert t.bulk.fields.name.initial is None
    assert t.bulk.fields.number.initial == 11


@pytest.mark.django_db
def test_bulk_form_when_not_needed():
    t = Table(
        auto__model=DefaultsInForms,
        bulk__actions__banana__include=False,
    ).bind()
    assert t.bulk is None


@pytest.mark.django_db
def test_invalid_syntax_query():
    class TestTable(Table):
        a = Column.number(sortable=False, filter__include=True)

    adv_query_param = TestTable(model=TFoo).bind(request=req('get')).query.get_advanced_query_param()

    verify_table_html(
        query={adv_query_param: '!!!'},
        table=TestTable(rows=TFoo.objects.all().order_by('pk')),
        find__class='iommi_query_error',
        # language=html
        expected_html='<div class="iommi_query_error"> Invalid syntax for query </div>',
    )


@pytest.mark.django_db
def test_valid_syntax_query_hides_error_div():
    class TestTable(Table):
        a = Column.number(sortable=False, filter__include=True)

    adv_query_param = TestTable(model=TFoo).bind(request=req('get')).query.get_advanced_query_param()

    verify_table_html(
        query={adv_query_param: ''},
        table=TestTable(rows=TFoo.objects.all().order_by('pk')),
        find__class='iommi_query_error',
        # language=html
        expected_html='<div class="iommi_query_error hidden"></div>',
    )


@pytest.mark.django_db
def test_freetext_searching():
    objects = [
        T2.objects.create(foo='q', bar='q'),
        T2.objects.create(foo='A', bar='q'),  # <- we should find this
        T2.objects.create(foo='q', bar='a'),  # <- ...and this
        T2.objects.create(foo='w', bar='w'),
    ]

    t = Table(
        auto__model=T2,
        columns=dict(
            foo__filter=dict(include=True, freetext=True),
            bar__filter=dict(include=True, freetext=True),
        ),
    ).bind(request=req('get', freetext_search='a'))

    assert not t.query.form.get_errors()
    t.__html__()
    assert set(t.visible_rows) == set(objects[1:-1])
    assert set(t.rows) == set(objects[1:-1])


@pytest.mark.django_db
def test_query_form_freetext():
    class TestTable(Table):
        b = Column(filter__include=True, filter__freetext=True)

    verify_table_html(
        table=TestTable(rows=TFoo.objects.all()[:1]),
        find__class="iommi_query_form_simple",
        # language=html
        expected_html="""
            <span class="iommi_query_form_simple">
                <div>
                    <label for="id_freetext_search">Search</label>
                    <input id="id_freetext_search" name="freetext_search" type="text" value="">
                </div>
            </span>
        """,
    )


@pytest.mark.django_db
def test_query_form_freetext__exclude_label():
    # As of right now this test does not pass!  But I claim it should.
    class TestTable(Table):
        b = Column(filter__include=True, filter__freetext=True)

        class Meta:
            query__form__fields__freetext_search__label__include = False

    verify_table_html(
        table=TestTable(rows=TFoo.objects.all()[:1]),
        find__class="iommi_query_form_simple",
        # language=html
        expected_html="""
            <span class="iommi_query_form_simple">
                <div>
                    <input id="id_freetext_search" name="freetext_search" type="text" value="">
                </div>
            </span>
        """,
    )


@pytest.mark.django_db
def test_query_form_foo__exclude_label():
    # As of right now this test does not pass!  But I claim it should.
    class TestTable(Table):
        b = Column(filter__include=True)

        class Meta:
            query__form__fields__b__label__include = False

    verify_table_html(
        table=TestTable(rows=TFoo.objects.all()[:1]),
        find__class="iommi_query_form_simple",
        # language=html
        expected_html="""
            <span class="iommi_query_form_simple">
                <div> <input id="id_b" name="b" type="text" value=""> </div>
            </span>
        """,
    )


@pytest.mark.django_db
def test_query_filtering():
    assert TFoo.objects.all().count() == 0

    foos = [
        TFoo.objects.create(a=1, b="foo"),
        TFoo.objects.create(a=2, b="foo"),
        TFoo.objects.create(a=3, b="bar"),
        TFoo.objects.create(a=4, b="bar"),
    ]

    class TestTable(Table):
        a = Column.number(
            sortable=False, filter__include=True
        )  # turn off sorting to not get the link with random query params
        b = Column.substring(filter__include=True)

        class Meta:
            sortable = False

    rows = TFoo.objects.all().order_by('pk')
    t = TestTable(rows=rows).refine_done()
    t2 = t.bind(request=req('get'))
    assert t2.query.filters.a.iommi_path == 'query/a'
    assert t2.query.form.fields.a.iommi_path == 'a'

    assert t2.query.filters.b.query_operator_for_field == ':'

    verify_table_html(
        table=t,
        query=dict(a='1'),
        find__name='tbody',
        # language=html
        expected_html=f"""
            <tbody>
                <tr data-pk="{foos[0].pk}">
                    <td class="rj"> 1 </td>
                    <td> foo </td>
                </tr>
            </table>
        """,
    )
    verify_table_html(
        table=t,
        query=dict(b='bar'),
        find__name='tbody',
        # language=html
        expected_html=f"""
            <tbody>
                <tr data-pk="{foos[2].pk}">
                    <td class="rj"> 3 </td>
                    <td> bar </td>
                </tr>
                <tr data-pk="{foos[3].pk}">
                    <td class="rj"> 4 </td>
                    <td> bar </td>
                </tr>
            </tbody>
        """,
    )
    verify_table_html(
        table=t,
        query={t2.query.get_advanced_query_param(): 'b="bar"'},
        find__name='tbody',
        # language=html
        expected_html=f"""
            <tbody>
                <tr data-pk="{foos[2].pk}">
                    <td class="rj"> 3 </td>
                    <td> bar </td>
                </tr>
                <tr data-pk="{foos[3].pk}">
                    <td class="rj"> 4 </td>
                    <td> bar </td>
                </tr>
            </tbody>
        """,
    )
    verify_table_html(
        table=t,
        query=dict(b='fo'),
        find__name='tbody',
        # language=html
        expected_html=f"""
            <tbody>
                <tr data-pk="{foos[0].pk}">
                    <td class="rj"> 1 </td>
                    <td> foo </td>
                </tr>
                <tr data-pk="{foos[1].pk}">
                    <td class="rj"> 2 </td>
                    <td> foo </td>
                </tr>
            </table>
        """,
    )


def test_cell_template(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        foo = Column(cell__template='test_cell_template.html')

    rows = [Struct(foo="sentinel")]

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr> <th class="first_column subheader"> Foo </th> </tr>
                </thead>
                <tbody>
                    <tr> Custom rendered: sentinel </tr>
                </tbody>
            </table>
        """,
    )


def test_no_cell_tag(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        foo = Column(cell__tag=None)

    rows = [Struct(foo="sentinel")]

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr> <th class="first_column subheader"> Foo </th> </tr>
                </thead>
                <tbody>
                    <tr> sentinel </tr>
                </tbody>
            </table>
        """,
    )


def test_no_row_tag(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        foo = Column()

        class Meta:
            row__tag = None

    rows = [Struct(foo="sentinel")]

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr> <th class="first_column subheader"> Foo </th> </tr>
                </thead>
                <tbody>
                    <td> sentinel </td>
                </tbody>
            </table>
        """,
    )


def test_cell_format_escape(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        foo = Column(cell__format=lambda request, value, **_: '<foo>')

    rows = [Struct(foo="foo")]

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr> <th class="first_column subheader"> Foo </th> </tr>
                </thead>
                <tbody>
                    <tr>
                        <td> &lt;foo&gt; </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


def test_cell_format_no_escape(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        foo = Column(cell__format=lambda value, **_: mark_safe('<foo/>'))

    rows = [Struct(foo="foo")]

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr> <th class="first_column subheader"> Foo </th> </tr>
                </thead>
                <tbody>
                    <tr> <td> <foo/> </td> </tr>
                </tbody>
            </table>
        """,
    )


@pytest.mark.django_db
def test_template_string(NoSortTable):  # noqa: N803
    TFoo.objects.create(a=1)

    class TestTable(NoSortTable):
        class Meta:
            model = TFoo
            actions_below=True
            actions_template = Template('What links \n')
            header__template = Template('What headers \n')
            query__template = Template('What filters ')

            row__template = Template('Oh, rows: {% for cell in cells %}{{ cell }}{% endfor %}')

        a = Column(
            cell__template=Template('Custom cell: {{ row.a }}'),
            filter__include=True,
        )

    verify_part_html(
        part=TestTable(
            actions__foo=Action(display_name='foo', attrs__href='bar'),
        ),
        # language=html
        expected_html="""
            What filters
            <div class="iommi-table-container" data-endpoint="/endpoints/tbody" data-iommi-id="">
                <div class="iommi-table-plus-paginator">
                    <table class="table" >
                        What headers
                        <tbody>
                            Oh, rows: Custom cell: 1
                        </tbody>
                    </table>
                </div>
            </div>
            What links
        """,
    )


def test_cell_template_string(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        foo = Column(
            cell__template=Template('Custom renderedXXXX: {{ row.foo }}'),
        )

    rows = [Struct(foo="sentinel")]

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr> <th class="first_column subheader"> Foo </th> </tr>
                </thead>
                <tbody>
                    <tr> Custom renderedXXXX: sentinel </tr>
                </tbody>
            </table>
        """,
    )


def test_row_template(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        foo = Column()
        bar = Column()

        class Meta:
            @staticmethod
            def row__template(table, **_):
                return 'test_table_row.html'

    rows = [Struct(foo="sentinel", bar="schmentinel")]

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr>
                      <th class="first_column subheader"> Foo </th>
                      <th class="first_column subheader"> Bar </th>
                    </tr>
                </thead>
                <tbody>

                 All columns:
                 <td> sentinel </td>
                 <td> schmentinel </td>

                 One by name:
                  <td> sentinel </td>
                </tbody>
            </table>
        """,
    )


def test_cell_lambda(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        sentinel1 = 'sentinel1'

        sentinel2 = Column(
            cell__value=lambda table, column, row, **_: '{} {} {}'.format(table.sentinel1, column._name, row.sentinel3)
        )

    rows = [Struct(sentinel3="sentinel3")]

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr> <th class="first_column subheader"> Sentinel2 </th> </tr>
                </thead>
                <tbody>
                    <tr> <td> sentinel1 sentinel2 sentinel3 </td> </tr>
                </tbody>
            </table>
        """,
    )


def test_auto_rowspan_and_render_twice(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        foo = Column(auto_rowspan=True)

    rows = [
        Struct(foo=1),
        Struct(foo=1),
        Struct(foo=2),
        Struct(foo=2),
    ]

    # language=html
    expected_html = """
        <table class="table" >
            <thead>
                <tr> <th class="first_column subheader"> Foo </th> </tr>
            </thead>
            <tbody>
                <tr> <td rowspan="2"> 1 </td> </tr>
                <tr> <td style="display: none"> 1 </td> </tr>
                <tr> <td rowspan="2"> 2 </td> </tr>
                <tr> <td style="display: none"> 2 </td> </tr>
            </tbody>
        </table>"""

    t = TestTable(rows=rows)
    t = t.bind(request=req('get'))
    verify_table_html(table=t, expected_html=expected_html)
    verify_table_html(table=t, expected_html=expected_html)


def test_auto_rowspan_fail_on_override():
    with pytest.raises(AssertionError) as e:
        Table(
            columns__foo=Column(
                auto_rowspan=True,
                cell__attrs__rowspan=17,
            )
        ).bind()

    assert str(e.value) == 'Explicitly set rowspan html attribute collides with auto_rowspan on column foo'


def test_render_table(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        foo = Column(display_name="TBar")

    rows = [Struct(foo="foo")]

    response = TestTable(rows=rows).bind(request=req('get')).render_to_response()
    assert isinstance(response, HttpResponse)
    assert b'<table' in response.content


@pytest.mark.django_db
@override_settings(TIME_ZONE="Europe/Prague")
def test_default_formatters(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        foo = Column()

    class SomeType:
        def __str__(self):
            return 'this should not end up in the table'  # pragma: no cover

    register_cell_formatter(SomeType, lambda value, **_: 'sentinel')

    assert TFoo.objects.all().count() == 0

    TFoo(a=1, b="3").save()
    TFoo(a=2, b="5").save()

    dt = datetime(2020, 1, 2, 3, 4, 5)
    assert datetime_formatter(timezone.make_aware(dt), format='DATETIME_FORMAT') == 'datetime: Jan. 2, 2020, 3:04 a.m.'
    assert datetime_formatter(dt, format='DATETIME_FORMAT') == 'datetime: Jan. 2, 2020, 3:04 a.m.'

    rows = [
        Struct(foo=1),
        Struct(foo=True),
        Struct(foo=False),
        Struct(foo=[1, 2, 3]),
        Struct(foo=SomeType()),
        Struct(foo=TFoo.objects.all()),
        Struct(foo=None),
        Struct(foo=dt),
        Struct(foo=date(2020, 1, 2)),
        Struct(foo=time(3, 4, 5)),
    ]

    verify_table_html(
        table=TestTable(rows=rows),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr> <th class="first_column subheader"> Foo </th> </tr>
                </thead>
                <tbody>
                    <tr> <td> 1 </td> </tr>
                    <tr> <td> Yes </td> </tr>
                    <tr> <td> No </td> </tr>
                    <tr> <td> 1, 2, 3 </td> </tr>
                    <tr> <td> sentinel </td> </tr>
                    <tr> <td> Foo(1, 3), Foo(2, 5) </td> </tr>
                    <tr> <td> </td> </tr>
                    <tr> <td> datetime: Jan. 2, 2020, 3:04 a.m. </td> </tr>
                    <tr> <td> date: Jan. 2, 2020 </td> </tr>
                    <tr> <td> time: 3:04 a.m. </td> </tr>
                </tbody>
            </table>
        """,
    )


def test_missing_choices():
    with pytest.raises(AssertionError, match='To use Column.choice, you must pass the choices list'):
        Column.choice().refine_done()

    with pytest.raises(AssertionError, match='To use Column.choice, you must pass the choices list'):
        Column.multi_choice().refine_done()

    with pytest.raises(AssertionError, match='To use Column.choice, you must pass the choices list'):
        Column.choice_queryset().refine_done()


@pytest.mark.django_db
def test_choice_queryset():
    assert TFoo.objects.all().count() == 0

    TFoo.objects.create(a=1)
    TFoo.objects.create(a=2)

    class FooTable(Table):
        foo = Column.choice_queryset(
            attr='a', filter__include=True, bulk__include=True, choices=lambda table, **_: TFoo.objects.filter(a=1)
        )

        class Meta:
            model = TFoo

    foo_table = FooTable(
        rows=TFoo.objects.all(),
    )
    foo_table = foo_table.bind(request=req('get'))

    assert repr(foo_table.columns['foo'].choices) == repr(TFoo.objects.filter(a=1))
    assert repr(foo_table.bulk.fields['foo'].choices) == repr(TFoo.objects.filter(a=1))
    assert repr(foo_table.query.form.fields['foo'].choices) == repr(TFoo.objects.filter(a=1))


@pytest.mark.django_db
def test_multi_choice_queryset():
    assert TFoo.objects.all().count() == 0

    TFoo.objects.create(a=1)
    TFoo.objects.create(a=2)
    TFoo.objects.create(a=3)
    TFoo.objects.create(a=4)

    class FooTable(Table):
        foo = Column.multi_choice_queryset(
            filter__include=True, bulk__include=True, choices=lambda table, **_: TFoo.objects.exclude(a=3).exclude(a=4)
        )

        class Meta:
            model = TFoo

    table = FooTable(rows=TFoo.objects.all())
    table = table.bind(request=req('get'))

    assert repr(table.columns['foo'].choices) == repr(TFoo.objects.exclude(a=3).exclude(a=4))
    assert repr(table.bulk.fields['foo'].choices) == repr(TFoo.objects.exclude(a=3).exclude(a=4))
    assert repr(table.query.form.fields['foo'].choices) == repr(TFoo.objects.exclude(a=3).exclude(a=4))


@pytest.mark.django_db
def test_query_namespace_inject():
    class FooException(Exception):
        pass

    def post_validation(**_):
        raise FooException()

    with pytest.raises(FooException):
        Table(
            rows=[],
            model=TFoo,
            columns__a=Column(_name='a', filter__include=True),
            query__form__post_validation=post_validation,
        ).bind(
            request=Struct(method='POST', POST={'-submit': '-'}, GET=Struct(urlencode=lambda: '')),
        )


def test_float():
    x = Column.float().refine_done()
    assert getattr_path(x, 'filter__call_target__attribute') == 'float'
    assert getattr_path(x, 'bulk__call_target__attribute') == 'float'


def test_integer():
    x = Column.integer().refine_done()
    assert getattr_path(x, 'filter__call_target__attribute') == 'integer'
    assert getattr_path(x, 'bulk__call_target__attribute') == 'integer'


def test_date():
    x = Column.date().refine_done()
    assert getattr_path(x, 'filter__call_target__attribute') == 'date'
    assert getattr_path(x, 'bulk__call_target__attribute') == 'date'


def test_datetime():
    x = Column.datetime().refine_done()
    assert getattr_path(x, 'filter__call_target__attribute') == 'datetime'
    assert getattr_path(x, 'bulk__call_target__attribute') == 'datetime'


def test_email():
    x = Column.email().refine_done()
    assert getattr_path(x, 'filter__call_target__attribute') == 'email'
    assert getattr_path(x, 'bulk__call_target__attribute') == 'email'


def test_extra():
    class TestTable(Table):
        foo = Column(extra__foo=1, extra__bar=2)

    assert TestTable(rows=[]).bind(request=None).columns.foo.extra.foo == 1
    assert TestTable(rows=[]).bind(request=None).columns.foo.extra.bar == 2


def test_row_extra():
    class TestTable(Table):
        result = Column(cell__value=lambda cells, **_: cells.extra_evaluated.foo)

        class Meta:
            row__extra__foo = 7

            @staticmethod
            def row__extra_evaluated__foo(table, row, **_):
                return row.a + row.b

    table = TestTable(rows=[Struct(a=5, b=7)]).bind(
        request=req('get'),
    )
    cells = list(table.cells_for_rows())[0]

    assert cells.extra.foo == 7
    assert cells.extra_evaluated.foo == 5 + 7
    assert cells['result'].value == 5 + 7


def test_row_extra_evaluated():
    def some_callable(row, **_):
        return row.a + row.b

    class TestTable(Table):
        result = Column(cell__value=lambda cells, **_: cells.extra_evaluated.foo)

        class Meta:
            row__extra__foo = some_callable
            row__extra_evaluated__foo = some_callable

    table = TestTable(
        rows=[Struct(a=5, b=7)],
    )
    table = table.bind(request=req('get'))
    cells = list(table.cells_for_rows())[0]
    assert cells.extra.foo is some_callable
    assert cells.extra_evaluated.foo == 5 + 7
    assert cells['result'].value == 5 + 7


@pytest.mark.django_db
def test_from_model():
    t = Table(
        auto__model=TFoo,
        columns__a__display_name='Some a',
        columns__a__extra__stuff='Some stuff',
    )
    t = t.bind(request=None)
    assert set(get_field_by_name(TFoo).keys()) == {'id', 'a', 'b', 'tbar_set'}
    assert set(t.iommi_namespace.get('columns').keys()) == {'select', 'id', 'a', 'b', 'tbar_set'}
    assert list(t.columns.keys()) == ['a', 'b']
    assert t.columns['a'].display_name == 'Some a'
    assert t.columns['a'].extra.stuff == 'Some stuff'


@pytest.mark.django_db
def test_from_model_foreign_key():
    t = Table(
        auto__model=TBar,
    ).bind(request=None)
    assert set(t.iommi_namespace.get('columns').keys()) == {'select', 'id', 'foo', 'c', 'tbar2_set'}
    assert list(t.columns.keys()) == ['foo', 'c']


@pytest.mark.django_db
def test_select_ordering():
    t = Table(
        auto__model=TBar,
        columns__select__include=True,
    ).bind(request=None)
    assert set(t.iommi_namespace.get('columns').keys()) == {'select', 'id', 'foo', 'c', 'tbar2_set'}
    assert list(t.columns.keys()) == ['select', 'foo', 'c']


@pytest.mark.django_db
def test_explicit_table_does_not_use_from_model():
    class TestTable(Table):
        foo = Column.choice_queryset(
            model=TFoo,
            choices=lambda table, **_: TFoo.objects.all(),
            filter__include=True,
            bulk__include=True,
        )

    t = TestTable().bind(request=None)
    assert list(t.iommi_namespace.get('columns').keys()) == ['select', 'foo']
    assert list(t.iommi_bound_members().columns._bound_members.keys()) == ['foo']


@pytest.mark.django_db
def test_from_model_implicit():
    t = Table(auto__rows=TBar.objects.all()).bind(request=None)
    assert set(t.iommi_namespace.get('columns').keys()) == {'select', 'id', 'foo', 'c', 'tbar2_set'}
    assert list(t.columns.keys()) == ['foo', 'c']


@pytest.mark.django_db
def test_from_model_implicit_not_break_sorting():
    t = Table(auto__model=TBar, rows=lambda table, **_: TBar.objects.all()).bind(request=None)
    assert isinstance(t.rows, QuerySet)


@override_settings(DEBUG=True)
@pytest.mark.django_db
def test_ajax_endpoint():
    f1 = TFoo.objects.create(a=17, b="Hej")
    f2 = TFoo.objects.create(a=42, b="Hopp")

    TBar(foo=f1, c=True).save()
    TBar(foo=f2, c=False).save()

    class TestTable(Table):
        foo = Column.choice_queryset(
            model=TFoo,
            choices=lambda table, **_: TFoo.objects.all(),
            filter__include=True,
            bulk__include=True,
        )

    # This test could also have been made with perform_ajax_dispatch directly, but it's nice to have a test that tests more of the code path
    result = request_with_middleware(
        Page(
            parts__table=TestTable(rows=TBar.objects.all()),
        ),
        req('get', **{'/parts/table/query/form/fields/foo/endpoints/choices': 'hopp'}),
    )
    assert json.loads(result.content) == {
        'results': [
            {'id': f2.pk, 'text': 'Foo(42, Hopp)'},
        ],
        'pagination': {'more': False},
        'page': 1,
    }


@pytest.mark.django_db
def test_ajax_endpoint_empty_response():
    class TestTable(Table):
        class Meta:
            @staticmethod
            def endpoints__foo__func(**_):
                return []

        bar = Column()

    actual = perform_ajax_dispatch(root=TestTable(rows=[]).bind(request=req('get')), path='/foo', value='')
    assert actual == []


def test_ajax_data_endpoint():
    class TestTable(Table):
        class Meta:
            @staticmethod
            def endpoints__data__func(table, **_):
                return [{cell.column._name: cell.value for cell in cells} for cells in table.cells_for_rows()]

        foo = Column()
        bar = Column()

    table = TestTable(
        rows=[
            Struct(foo=1, bar=2),
            Struct(foo=3, bar=4),
        ]
    )
    table = table.bind(request=req('get'))

    actual = perform_ajax_dispatch(root=table, path='/data', value='')
    expected = [dict(foo=1, bar=2), dict(foo=3, bar=4)]
    assert actual == expected


def test_ajax_endpoint_namespacing():
    class TestTable(Table):
        class Meta:
            @staticmethod
            def endpoints__bar__func(**_):
                return 17

        baz = Column()

    with pytest.raises(InvalidEndpointPathException):
        perform_ajax_dispatch(root=TestTable(rows=[]).bind(request=req('get')), path='/baz', value='')

    actual = perform_ajax_dispatch(root=TestTable(rows=[]).bind(request=req('get')), path='/bar', value='')
    assert 17 == actual


def test_table_iteration():
    class TestTable(Table):
        class Meta:
            rows = [Struct(foo='a', bar=1), Struct(foo='b', bar=2)]

        foo = Column()
        bar = Column(cell__value=lambda row, **_: row['bar'] + 1)

    table = TestTable().bind(request=req('get'))

    assert [
        {bound_cell.column._name: bound_cell.value for bound_cell in cells} for cells in table.cells_for_rows()
    ] == [
        dict(foo='a', bar=2),
        dict(foo='b', bar=3),
    ]


def test_ajax_custom_endpoint():
    class TestTable(Table):
        class Meta:
            @staticmethod
            def endpoints__foo__func(value, **_):
                return dict(baz=value)

        spam = Column()

    actual = perform_ajax_dispatch(root=TestTable(rows=[]).bind(request=req('get')), path='/foo', value='bar')
    assert actual == dict(baz='bar')


def test_ajax_custom_endpoint_via_post():
    class TestTable(Table):
        class Meta:
            @staticmethod
            def endpoints__foo__func(value, **_):
                return dict(baz=value)

            endpoints__foo__http_methods = {'POST'}

        spam = Column()

    result = request_with_middleware(
        Page(
            parts__table=TestTable(rows=[]),
        ),
        req('post', **{'/foo': 'bar'}),
    )
    assert json.loads(result.content) == {'baz': 'bar'}


def test_ajax_custom_endpoint_wrong_method():
    class TestTable(Table):
        class Meta:
            @staticmethod
            def endpoints__foo__func(value, **_):
                return dict(baz=value)

        spam = Column()

    response = TestTable(rows=[]).bind(request=req('post', **{'/foo': 'bar'})).render_to_response()

    assert response.status_code == 405


def test_table_extra_namespace():
    class TestTable(Table):
        class Meta:
            extra__foo = 17

        foo = Column()

    assert TestTable(rows=[]).bind(request=req('get')).extra.foo == 17


def test_defaults():
    class TestTable(Table):
        foo = Column()

    table = TestTable()
    table = table.bind(request=None)

    col = table.columns.foo
    assert table.query is None
    assert table.bulk is None
    assert not col.auto_rowspan
    assert not col.sort_default_desc
    assert col.sortable
    assert col.include


def test_yes_no_formatter():
    assert yes_no_formatter(None) == ''
    assert yes_no_formatter(True) == 'Yes'
    assert yes_no_formatter(1) == 'Yes'
    assert yes_no_formatter(False) == 'No'
    assert yes_no_formatter(0) == 'No'

    with pytest.raises(AssertionError) as e:
        yes_no_formatter({})

    assert str(e.value) == 'Unable to convert {} to Yes/No'


def test_repr():
    assert repr(Column(_name='foo')) == '<iommi.table.Column foo>'


@pytest.mark.django_db
def test_ordering():
    TFoo.objects.create(a=1, b='d')
    TFoo.objects.create(a=2, b='c')
    TFoo.objects.create(a=3, b='b')
    TFoo.objects.create(a=4, b='a')

    # no ordering
    t = Table(auto__model=TFoo)
    t = t.bind(request=req('get'))
    assert not t.sorted_rows.query.order_by

    # ordering from GET parameter
    t = Table(auto__model=TFoo)
    t = t.bind(request=req('get', order='a'))
    assert list(t.sorted_rows.query.order_by) == ['a', 'pk']

    # default ordering
    t = Table(auto__model=TFoo, default_sort_order='b')
    t = t.bind(request=req('get', order='b'))
    assert list(t.sorted_rows.query.order_by) == ['b', 'pk']


@pytest.mark.django_db
def test_ordering_appends_pk_when_model_ordering_is_not_unique():
    # Artist.Meta.ordering is ('name',), which is not unique. Without a pk
    # tiebreaker, adjacent pages can skip or repeat rows.
    t = Table(auto__model=Artist).bind(request=req('get'))
    assert list(t.sorted_rows.query.order_by) == ['name', 'pk']


@pytest.mark.django_db
def test_ordering_appends_pk_when_queryset_order_by_is_not_unique():
    t = Table(auto__model=TFoo, rows=TFoo.objects.order_by('a')).bind(request=req('get'))
    assert list(t.sorted_rows.query.order_by) == ['a', 'pk']


@pytest.mark.django_db
def test_ordering_does_not_duplicate_existing_pk_tiebreaker():
    t = Table(auto__model=TFoo, rows=TFoo.objects.order_by('a', 'pk')).bind(request=req('get'))
    assert list(t.sorted_rows.query.order_by) == ['a', 'pk']


@pytest.mark.django_db
def test_many_to_many():
    f1 = TFoo.objects.create(a=17, b="Hej")
    f2 = TFoo.objects.create(a=23, b="Hopp")

    baz = TBaz.objects.create()
    f1.tbaz_set.add(baz)
    f2.tbaz_set.add(baz)

    verify_table_html(
        table=Table(auto__model=TBaz),
        # language=html
        expected_html=f"""
            <table class="table" >
              <thead>
                  <tr> <th class="first_column subheader"> Foo </th> </tr>
              </thead>
              <tbody>
                  <tr data-pk="{baz.pk}"> <td> Foo(17, Hej), Foo(23, Hopp) </td> </tr>
              </tbody>
            </table>
        """,
    )


@pytest.mark.django_db
def test_preprocess_row():
    foo = TFoo.objects.create(a=1, b='d')

    def preprocess(row, **_):
        row.some_non_existent_property = 1
        return row

    class PreprocessedTable(Table):
        some_non_existent_property = Column()

        class Meta:
            preprocess_row = preprocess
            rows = TFoo.objects.all().order_by('pk')

    verify_table_html(
        table=PreprocessedTable(),
        # language=html
        expected_html=f"""
            <table class="table" >
                <thead>
                    <tr>
                        <th class="first_column subheader">
                            Some non existent property
                        </th>
                    </tr>
                </thead>
                <tbody>
                    <tr data-pk="{foo.pk}">
                        <td> 1 </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


@pytest.mark.django_db
def test_preprocess_row_parameters():
    p = Page(
        extra__x=17,
        parts__table=Table(
            rows=[Struct()],
            preprocess_row=lambda page, **_: Struct(y=page.extra.x),
        ),
    ).bind()
    assert [c.row for c in p.parts.table.cells_for_rows()] == [Struct(y=17)]


@pytest.mark.django_db
def test_yield_rows():
    f = TFoo.objects.create(a=3, b='d')

    def my_preprocess_rows(rows, **_):
        for row in rows:
            yield row
            yield Struct(a=row.a * 5)

    class MyTable(Table):
        a = Column()

        class Meta:
            preprocess_rows = my_preprocess_rows

    table = MyTable(rows=TFoo.objects.all())
    table = table.bind(request=None)
    results = list(table.cells_for_rows())
    assert len(results) == 2
    assert results[0].row == f
    assert results[1].row == Struct(a=15)


@pytest.mark.skip('This assert is broken currently, due to value_to_q being a function by default which is truthy')
@pytest.mark.django_db
def test_error_on_invalid_filter_setup():  # pragma: no cover
    class MyTable(Table):
        c = Column(attr=None, filter__include=True)

        class Meta:
            model = TFoo

    table = MyTable()
    with pytest.raises(AssertionError):
        table.bind(request=req('get'))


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

    class MyColumn(Column):
        @classmethod
        @with_defaults(
            filter__call_target__attribute='float',
            bulk__call_target__attribute='float',
        )
        def float(cls, **kwargs):
            was_called['MyColumn.float'] += 1
            return cls.number(**kwargs)

    class MyTable(Table):
        class Meta:
            member_class = MyColumn
            form_class = MyForm
            query_class = MyQuery

    MyTable(
        auto__rows=FromModelWithInheritanceTest.objects.all(),
        auto__model=FromModelWithInheritanceTest,
        columns__value__filter__include=True,
        columns__value__bulk__include=True,
    ).bind(
        request=req('get'),
    )

    assert was_called == {
        'MyField.float': 2,
        'MyVariable.float': 1,
        'MyColumn.float': 1,
    }


def test_column_merge():
    table = Table(
        columns__foo={},
        rows=[
            Struct(foo=1),
        ],
    )
    table = table.bind(request=None)
    assert len(table.columns) == 1
    assert table.columns.foo._name == 'foo'
    for row in table.cells_for_rows():
        assert row['foo'].value == 1


def test_hide_named_column():
    class MyTable(Table):
        foo = Column()

    table = MyTable(columns__foo__include=False, rows=[])
    table = table.bind(request=None)
    assert len(table.columns) == 0


def test_override_doesnt_stick():
    class MyTable(Table):
        foo = Column()

    table = MyTable(columns__foo__include=False, rows=[])
    table = table.bind(request=None)
    assert len(table.columns) == 0

    table2 = MyTable(rows=[])
    table2 = table2.bind(request=None)
    assert len(table2.columns) == 1


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_new_style_ajax_dispatch():
    foos = [
        TFoo.objects.create(a=1, b='A'),
        TFoo.objects.create(a=2, b='B'),
        TFoo.objects.create(a=3, b='C'),
    ]

    def get_response(request):
        del request
        return Table(auto__model=TBar, columns__foo__filter=dict(include=True, field__include=True))

    from iommi import middleware

    m = middleware(get_response)
    response = m(request=req('get', **{'/query/form/fields/foo/endpoints/choices': ''}))

    assert json.loads(response.content) == {
        'results': [
            {'id': foos[0].pk, 'text': 'Foo(1, A)'},
            {'id': foos[1].pk, 'text': 'Foo(2, B)'},
            {'id': foos[2].pk, 'text': 'Foo(3, C)'},
        ],
        'page': 1,
        'pagination': {'more': False},
    }


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_endpoint_path_of_nested_part():
    table = Table(
        auto__model=TBar,
        columns__foo__filter=dict(
            include=True,
            field__include=True,
        ),
    ).bind(request=None)
    target = find_target(path='/query/form/fields/foo/endpoints/choices', root=table)
    assert target.endpoint_path == '/choices'
    assert target.iommi_dunder_path == 'query__form__fields__foo__endpoints__choices'


@pytest.mark.django_db
def test_dunder_name_for_column():
    class FooTable(Table):
        class Meta:
            model = TBar

        foo = Column(filter__include=True)
        a = Column(attr='foo__a', filter__include=True)

    table = FooTable()
    table = table.bind(request=None)

    assert list(table.columns.keys()) == ['foo', 'a']
    assert list(table.query.filters.keys()) == ['foo', 'a']
    assert list(table.query.form.fields.keys()) == ['foo', 'a']


@pytest.mark.django_db
def test_render_column_attribute():
    class FooTable(Table):
        class Meta:
            model = TBar

        a = Column()
        b = Column(render_column=False)
        c = Column(render_column=lambda column, **_: False)
        d = Column(filter__include=True, include=False)

    t = FooTable()
    t = t.bind(request=None)

    assert not keys(t.query.filters)

    assert list(t.columns.keys()) == ['a', 'b', 'c']
    assert [k for k, v in items(t.columns) if v.render_column] == ['a']
    assert [h.display_name for h in t.header_levels[0]] == ['A']

    verify_table_html(
        table=FooTable(rows=[Struct(a=1)]),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr>
                        <th class="first_column subheader">
                            A
                        </th>
                    </tr>
                </thead>
                <tbody>
                    <tr> <td> 1 </td> </tr>
                </tbody>
            </table>
        """,
    )


@pytest.mark.parametrize('name, shortcut', get_shortcuts_by_name(Column).items())
def test_shortcuts_map_to_form_and_query(name, shortcut):
    whitelist = {
        'boolean_tristate',
        # this is special in the bulk case where you want a boolean_quadstate: don't change, clear, True, False. For now, we'll wait for someone to report this misfeature/bug :)
        'delete',
        'download',
        'edit',
        'foreign_key',  # delegates to related
        'icon',
        'link',
        'many_to_many',  # delegates to related_multiple
        'number',  # no equivalent in Field or Filter, there you have to choose integer or float
        'related_multiple',  # maps to many_to_many in Filter/Field
        'run',
        'select',
        'substring',
        'textarea',
    }
    if name in whitelist:
        return

    if (
        'call_target' in getattr(shortcut, '__iommi_with_defaults_kwargs', [])
        and shortcut.__iommi_with_defaults_kwargs.call_target.attribute in whitelist
    ):
        # shortcuts that in turn point to whitelisted ones are also whitelisted
        return

    assert Namespace(shortcut.__iommi_with_defaults_kwargs).filter.call_target.attribute == name
    assert Namespace(shortcut.__iommi_with_defaults_kwargs).bulk.call_target.attribute == name


@pytest.mark.django_db
def test_display_name_from_column_to_field():
    t = Table(
        auto__model=TFoo,
        columns__a__display_name='7',
        columns__a__filter__include=True,
    )
    t = t.bind(request=req('get'))
    assert t.query.form.fields.a.display_name == '7'


@pytest.mark.django_db
def test_bulk_namespaces_are_merged():
    t = Table(
        auto__model=TFoo,
        bulk__fields__a__initial=3,
        columns__a__bulk=dict(
            display_name='7',
            include=True,
        ),
    )
    t = t.bind(request=req('get'))
    assert t.bulk.fields.a.initial == 3
    assert t.bulk.fields.a.display_name == '7'


@pytest.mark.django_db
def test_bulk_namespaces_are_merged2():
    t = Table(
        auto__model=TFoo,
        bulk__fields__a__initial=3,
        columns__a__bulk__extra__fisk='fisk',
        columns__a__bulk__display_name='7',
        columns__a__bulk__include=True,
    )
    t = t.bind(request=req('get'))
    assert t.bulk.fields.a.initial == 3
    assert t.bulk.fields.a.extra.fisk == 'fisk'
    assert t.bulk.fields.a.display_name == '7'


@override_settings(IOMMI_DEBUG=True)
def test_data_iommi_path():
    class FooTable(Table):
        a = Column(group='foo')

    verify_table_html(
        table=FooTable(rows=[Struct(a=1)]),
        # language=html
        expected_html="""
            <table class="table"  data-iommi-path="" data-iommi-type="FooTable">
                <thead data-iommi-path="header" data-iommi-type="HeaderConfig">
                    <tr>
                        <th class="superheader" colspan="1" data-iommi-type="ColumnHeader"> foo </th>
                    </tr>
                    <tr>
                        <th class="first_column iommi_sort_header subheader" data-iommi-path="columns__a__header" data-iommi-type="ColumnHeader">
                            <a href="?order=a"> A </a>
                        </th>
                    </tr>
                </thead>
                <tbody data-iommi-path="tbody" data-iommi-type="Fragment">
                    <tr data-iommi-path="row" data-iommi-type="Cells">
                        <td data-iommi-path="columns__a__cell" data-iommi-type="Cell"> 1 </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


@pytest.mark.django_db
def test_csv_download_error_message_column():
    TFoo.objects.create(a=1, b='a')
    TFoo.objects.create(a=2, b='b')
    t = Table(
        auto__model=TFoo,
    ).bind(request=req('get', **{'/csv': ''}))
    with pytest.raises(AssertionError) as e:
        t.render_to_response()

    assert str(e.value) == (
        'To get CSV output you must specify at least one column with extra_evaluated__report_name, '
        'or set extra__report_columns_all=True on the table'
    )


@pytest.mark.django_db
def test_csv_download_error_message_filename():
    TFoo.objects.create(a=1, b='a')
    TFoo.objects.create(a=2, b='b')
    t = Table(
        auto__model=TFoo,
        columns__a__extra_evaluated__report_name='A',
    ).bind(request=req('get', **{'/csv': ''}))
    with pytest.raises(AssertionError) as e:
        t.render_to_response()

    assert str(e.value) == 'To get CSV output you must specify extra_evaluated__report_name on the table'


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_csv_download():
    CSVExportTestModel.objects.create(a=1, b='a', c=2.3)
    CSVExportTestModel.objects.create(a=2, b='b', c=5.0)
    t = Table(
        auto__model=CSVExportTestModel,
        columns__a__row_group__include=True,
        columns__a__extra_evaluated__report_name='A',
        columns__b__extra_evaluated__report_name='B',
        columns__c__extra_evaluated__report_name='C',
        columns__d__extra_evaluated__report_name='D',
        columns__danger__extra_evaluated__report_name='DANGER',
        extra_evaluated__report_name='foo',
    ).bind(request=req('get', **{'/csv': ''}))
    response = t.render_to_response()
    assert response['Content-Type'] == 'text/csv'
    assert response['Content-Disposition'] == "attachment; filename*=UTF-8''foo.csv"
    assert (
        response.getvalue().decode().replace('\r\n', '\n')
        == """\
A,B,C,D,DANGER
1,a,2.3,,\t=2+5+cmd|' /C calc'!A0
2,b,5.0,,\t=2+5+cmd|' /C calc'!A0
"""
    )


@pytest.mark.django_db
def test_csv_download_filename_with_spaces():
    t = Table(
        auto__model=CSVExportTestModel,
        columns__a__extra_evaluated__report_name='A',
        extra_evaluated__report_name='Försäljning C++ 1/2',
    ).bind(request=req('get', **{'/csv': ''}))
    response = t.render_to_response()
    assert response['Content-Disposition'] == (
        "attachment; filename*=UTF-8''F%C3%B6rs%C3%A4ljning%20C%2B%2B%201%2F2.csv"
    )


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_csv_download_report_columns_all():
    CSVExportTestModel.objects.create(a=1, b='a', c=2.3)
    CSVExportTestModel.objects.create(a=2, b='b', c=5.0)
    t = Table(
        auto__model=CSVExportTestModel,
        # explicit report_name still takes precedence over the column name
        columns__danger__extra_evaluated__report_name='DANGER',
        extra__report_columns_all=True,
        extra_evaluated__report_name='foo',
    ).bind(request=req('get', **{'/csv': ''}))
    response = t.render_to_response()
    assert response['Content-Type'] == 'text/csv'
    assert response['Content-Disposition'] == "attachment; filename*=UTF-8''foo.csv"
    assert (
        response.getvalue().decode().replace('\r\n', '\n')
        == """\
a,b,c,d,DANGER
1,a,2.3,,\t=2+5+cmd|' /C calc'!A0
2,b,5.0,,\t=2+5+cmd|' /C calc'!A0
"""
    )


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_csv_pagination():
    CSVExportTestModel.objects.create(a=1, b='a', c=2.3)
    CSVExportTestModel.objects.create(a=2, b='b', c=5.0)
    CSVExportTestModel.objects.create(a=3, b='c', c=7.0)
    t = Table(
        auto__model=CSVExportTestModel,
        columns__a__extra_evaluated__report_name='A',
        columns__b__extra_evaluated__report_name='B',
        columns__c__extra_evaluated__report_name='C',
        extra_evaluated__report_name='foo',
        page_size=2,
    ).bind(request=req('get', **{'/csv': ''}))
    response = t.render_to_response()
    assert (
        response.getvalue().decode().replace('\r\n', '\n')
        == """\
A,B,C
1,a,2.3
2,b,5.0
3,c,7.0
"""
    )


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_csv_writer_kwargs():
    CSVExportTestModel.objects.create(a=1, b='a', c=2.3)
    CSVExportTestModel.objects.create(a=2, b='b', c=5.0)
    CSVExportTestModel.objects.create(a=3, b='c', c=7.0)
    t = Table(
        auto__model=CSVExportTestModel,
        columns__a__extra_evaluated__report_name='A',
        columns__b__extra_evaluated__report_name='B',
        columns__c__extra_evaluated__report_name='C',
        extra_evaluated__report_name='foo',
        extra_evaluated__csv_writer_kwargs={'delimiter': ';'},
    ).bind(request=req('get', **{'/csv': ''}))
    response = t.render_to_response()
    assert (
        response.getvalue().decode().replace('\r\n', '\n')
        == """\
A;B;C
1;a;2.3
2;b;5.0
3;c;7.0
"""
    )


@pytest.mark.django_db
def test_query_from_indexes():
    t = Table(
        auto__model=QueryFromIndexesTestModel,
        query_from_indexes=True,
    ).bind(request=req('get'))
    assert list(t.query.filters.keys()) == ['b', 'c', 'd']
    assert list(t.query.form.fields.keys()) == ['b', 'c', 'd']


@pytest.mark.django_db
def test_table_as_view():
    render_to_response_path = (
        Table(
            auto__model=TFoo,
            query_from_indexes=True,
        )
        .bind(request=req('get'))
        .render_to_response()
        .content
    )

    as_view_path = Table(auto__model=TFoo, query_from_indexes=True).as_view()(request=req('get')).content
    assert render_to_response_path == as_view_path


@pytest.mark.django_db
def test_all_column_shortcuts():
    class MyFancyColumn(Column):
        class Meta:
            extra__fancy = True

    class MyFancyTable(Table):
        class Meta:
            member_class = MyFancyColumn

    all_shortcut_names = keys(
        get_members(
            cls=MyFancyColumn,
            member_class=Shortcut,
            is_member=is_shortcut,
        )
    )

    config = {f'columns__column_of_type_{t}__call_target__attribute': t for t in all_shortcut_names}

    type_specifics = Namespace(
        columns__column_of_type_choice__choices=[],
        columns__column_of_type_multi_choice__choices=[],
        columns__column_of_type_checkboxes__choices=[],
        columns__column_of_type_choice_queryset__choices=TFoo.objects.none(),
        columns__column_of_type_multi_choice_queryset__choices=TFoo.objects.none(),
        columns__column_of_type_many_to_many__model_field=TBaz.foo.field,
        columns__column_of_type_foreign_key__model_field=TBar.foo.field,
        columns__column_of_type_foreign_key_reverse__model_field=TFoo.tbar_set.field,
        columns__column_of_type_many_to_many_reverse__model_field=TFoo.tbar_set.field,
        columns__column_of_type_related__model_field=TBar.foo.field,
        columns__column_of_type_related_multiple__model_field=TFoo.tbar_set.field,
    )

    table = MyFancyTable(
        **config,
        **type_specifics,
    )
    table = table.bind(request=req('get'))

    for name, column in items(table.columns):
        assert column.extra.get('fancy'), name


@pytest.mark.django_db
def test_paginator_rendered():
    TFoo.objects.create(a=17, b="Hej")
    TFoo.objects.create(a=42, b="Hopp")

    table = Table(
        auto__model=TFoo,
        query_from_indexes=True,
        page_size=1,
    ).bind(request=req('get'))
    assert table.paginator.page_size == 1
    assert table.paginator.count == 2
    assert table.paginator.number_of_pages == 2
    assert table.paginator.is_paginated() is True
    content = table.render_to_response().content.decode()

    assert 'aria-label="Pages"' in content


@pytest.mark.parametrize('trigger', list(PaginatorTrigger))
@pytest.mark.parametrize('as_div', [False, True])
def test_incremental_pagination_chunks(trigger, as_div):
    rows = [Struct(pk=i, value=i) for i in range(1, 6)]
    factory = Table.div if as_div else Table

    def make_table():
        return factory(rows=rows, columns__value=Column(), page_size=2,
                       parts__page__trigger=trigger, parts__page__show_page_links=False)

    first = make_table().bind(request=req('get'))
    first_html = str(first)
    assert 'data-iommi-incremental-items' in first_html
    assert 'data-iommi-next-cursor="2"' in first_html
    assert 'data-iommi-incremental-page-link' not in first_html
    soup = BeautifulSoup(first_html, 'html.parser')
    assert soup.select_one('[data-iommi-incremental]')['data-iommi-incremental'] == trigger.value
    assert soup.select_one('[data-iommi-incremental-load-more]').has_attr('hidden') == (trigger == PaginatorTrigger.INFINITE_SCROLL)
    assert soup.select_one('[data-iommi-incremental-retry]').has_attr('hidden')
    assert soup.select_one('[data-iommi-incremental-sentinel]')
    assert soup.select_one('[data-iommi-incremental-status]')['data-iommi-loading-text']
    assert soup.select_one('[data-iommi-incremental-paginator]')['data-iommi-unsaved-warning']
    assert first_html.count('data-pk=') == 2

    second = make_table().bind(request=req('get', **{'/incremental_page': '2'})).render_to_response()
    second_data = json.loads(second.content)
    assert second_data['has_more'] is True
    assert second_data['next_cursor'] == '3'
    assert 'data-pk="3"' in second_data['html']
    assert 'data-pk="4"' in second_data['html']
    assert 'data-pk="2"' not in second_data['html']
    assert '<table' not in second_data['html']
    assert '<tbody' not in second_data['html']

    third = make_table().bind(request=req('get', **{'/incremental_page': '3'})).render_to_response()
    third_data = json.loads(third.content)
    assert third_data['has_more'] is False
    assert third_data['next_cursor'] is None
    assert 'data-pk="5"' in third_data['html']
    assert BeautifulSoup(third_data['paginator_html'], 'html.parser').select_one('[data-iommi-incremental]') is None


@pytest.mark.parametrize('style, expected_classes', [
    ('bootstrap5', {'btn', 'btn-secondary'}),
    ('bulma', {'button'}),
])
def test_incremental_pagination_buttons_use_style(style, expected_classes):
    with override_settings(IOMMI_DEFAULT_STYLE=style):
        table = Table(
            rows=[Struct(pk=i, value=i) for i in range(3)],
            columns__value=Column(),
            page_size=1,
            parts__page__trigger=PaginatorTrigger.LOAD_MORE,
            parts__page__load_more__attrs__class={'custom-load-more': True},
        ).bind(request=req('get'))
        soup = BeautifulSoup(str(table), 'html.parser')

    load_more = soup.select_one('[data-iommi-incremental-load-more]')
    retry = soup.select_one('[data-iommi-incremental-retry]')
    assert expected_classes <= set(load_more['class'])
    assert expected_classes <= set(retry['class'])
    assert 'custom-load-more' in load_more['class']
    assert load_more['type'] == retry['type'] == 'button'


@pytest.mark.parametrize(
    'trigger, show_page_links, expected_links',
    [
        (None, None, True),
        (PaginatorTrigger.LOAD_MORE, None, True),
        (PaginatorTrigger.INFINITE_SCROLL, None, False),
        (PaginatorTrigger.LOAD_MORE_THEN_INFINITE_SCROLL, None, False),
        (PaginatorTrigger.INFINITE_SCROLL, True, True),
        (PaginatorTrigger.LOAD_MORE, False, False),
    ],
)
def test_incremental_pagination_page_link_defaults(trigger, show_page_links, expected_links):
    page_link_kwargs = {} if show_page_links is None else {'parts__page__show_page_links': show_page_links}
    table = Table(
        rows=[Struct(pk=i, value=i) for i in range(3)],
        columns__value=Column(),
        page_size=1,
        parts__page__trigger=trigger,
        **page_link_kwargs,
    ).bind(request=req('get'))
    assert table.paginator.show_page_links is expected_links
    assert ('iommi_page_link' in str(table)) is expected_links


@pytest.mark.parametrize('infinite, expected_trigger, expected_links', [
    (False, PaginatorTrigger.LOAD_MORE, True),
    (True, PaginatorTrigger.INFINITE_SCROLL, False),
])
@pytest.mark.parametrize('custom_show_page_links', [False, True])
def test_incremental_pagination_callable_settings(infinite, expected_trigger, expected_links, custom_show_page_links):
    page_link_kwargs = (
        {'parts__page__show_page_links': lambda paginator, **_: paginator.trigger == PaginatorTrigger.LOAD_MORE}
        if custom_show_page_links else {}
    )
    table = Table(
        rows=[Struct(pk=i, value=i) for i in range(3)],
        columns__value=Column(),
        page_size=1,
        parts__page__trigger=lambda request, **_: (
            PaginatorTrigger.INFINITE_SCROLL if request.GET.get('infinite') else PaginatorTrigger.LOAD_MORE
        ),
        **page_link_kwargs,
    ).bind(request=req('get', **({'infinite': '1'} if infinite else {})))
    assert table.paginator.trigger == expected_trigger
    assert table.paginator.show_page_links is expected_links
    assert ('iommi_page_link' in str(table)) is expected_links


@pytest.mark.parametrize('cursor', ['', '0', '-1', 'foo', '100001'])
def test_incremental_pagination_invalid_cursor(cursor):
    table = Table(rows=[Struct(pk=1, value=1)], columns__value=Column(), page_size=1,
                  parts__page__trigger=PaginatorTrigger.LOAD_MORE)
    response = table.bind(request=req('get', **{'/incremental_page': cursor})).render_to_response()
    assert response.status_code == 400


@pytest.mark.django_db
@pytest.mark.parametrize('trigger, show_page_links', [
    (PaginatorTrigger.LOAD_MORE, False),
    (PaginatorTrigger.INFINITE_SCROLL, None),
    (PaginatorTrigger.LOAD_MORE_THEN_INFINITE_SCROLL, None),
])
def test_incremental_pagination_without_links_avoids_count_query(trigger, show_page_links):
    for i in range(5):
        TFoo.objects.create(a=i, b='x')
    table = Table(auto__model=TFoo, page_size=2, parts__page__trigger=trigger,
                  parts__page__show_page_links=show_page_links)
    with CaptureQueriesContext(connection) as queries:
        str(table.bind(request=req('get')))
    assert not any('COUNT(' in query['sql'].upper() for query in queries)
    with CaptureQueriesContext(connection) as queries:
        Table(auto__model=TFoo, page_size=2, parts__page__trigger=trigger,
              parts__page__show_page_links=show_page_links).bind(
                  request=req('get', **{'/incremental_page': '2'})).render_to_response()
    assert not any('COUNT(' in query['sql'].upper() for query in queries)


def test_incremental_page_links_refresh_without_endpoint_parameter():
    def make_table():
        return Table(rows=[Struct(pk=i, value=i) for i in range(1, 6)],
                     columns__value=Column(), page_size=2, parts__page__trigger=PaginatorTrigger.LOAD_MORE)

    first_html = str(make_table().bind(request=req('get')))
    assert 'iommi_page_link' in first_html
    assert 'data-iommi-incremental-page-link' in first_html
    second = make_table().bind(request=req('get', **{'/incremental_page': '2'})).render_to_response()
    paginator_html = json.loads(second.content)['paginator_html']
    assert 'aria-label="Page 2"' in paginator_html
    assert 'data-iommi-incremental-page-link' in paginator_html
    assert all('/incremental_page' not in link.get('href', '') for link in BeautifulSoup(paginator_html, 'html.parser').find_all('a'))


def test_incremental_pagination_two_tables_have_separate_endpoints():
    def make_page():
        return Page(parts__left=Table(rows=[Struct(pk=i, value=i) for i in range(3)],
                                      columns__value=Column(), page_size=1,
                                      parts__page__trigger=PaginatorTrigger.LOAD_MORE),
                    parts__right=Table(rows=[Struct(pk=i, value=i) for i in range(10, 13)],
                                       columns__value=Column(), page_size=1,
                                       parts__page__trigger=PaginatorTrigger.LOAD_MORE))

    html = str(make_page().bind(request=req('get')))
    endpoints = [x['data-iommi-incremental-endpoint'] for x in BeautifulSoup(html, 'html.parser').select('[data-iommi-incremental-endpoint]')]
    assert len(endpoints) == 2 and endpoints[0] != endpoints[1]
    response = make_page().bind(request=req('get', **{endpoints[0]: '2'})).render_to_response()
    data = json.loads(response.content)
    assert 'data-pk="1"' in data['html']
    assert 'data-pk="11"' not in data['html']


def test_incremental_endpoint_is_opt_in_and_get_only():
    rows = [Struct(pk=i, value=i) for i in range(3)]
    disabled = Table(rows=rows, columns__value=Column(), page_size=1).bind(request=req('get'))
    assert 'incremental_page' not in disabled.endpoints

    enabled = Table(rows=rows, columns__value=Column(), page_size=1,
                    parts__page__trigger=PaginatorTrigger.LOAD_MORE).bind(
                        request=req('POST', **{'/incremental_page': '2'}))
    assert enabled.render_to_response().status_code == 405


@pytest.mark.django_db
def test_incremental_endpoint_preserves_filter_and_equal_value_order():
    foo = [TFoo.objects.create(a=1, b='foo') for _ in range(3)]
    bar = TFoo.objects.create(a=2, b='bar')

    def make_table():
        return Table(auto__model=TFoo, rows=TFoo.objects.order_by('-a'),
                     columns__b__filter__include=True, page_size=2,
                     parts__page__trigger=PaginatorTrigger.LOAD_MORE, parts__page__show_page_links=False)

    bound = make_table().bind(request=req('get', b='foo'))
    assert [x.pk for x in bound.parts.page.rows] == [foo[0].pk, foo[1].pk]
    assert bound.paginator.has_more
    assert bound.sorted_and_filtered_rows.query.order_by == ('-a', 'pk')
    response = make_table().bind(request=req('get', b='foo', **{'/incremental_page': '2'})).render_to_response()
    data = json.loads(response.content)
    assert f'data-pk="{foo[2].pk}"' in data['html']
    assert f'data-pk="{foo[0].pk}"' not in data['html']
    assert f'data-pk="{foo[1].pk}"' not in data['html']
    assert f'data-pk="{bar.pk}"' not in data['html']
    assert data['has_more'] is False


def test_paginator_clamping():
    t = Table(page_size=1, rows=list(range(10)))
    assert t.bind(request=req('get', page='0')).paginator.page == 1
    assert t.bind(request=req('get', page='3')).paginator.page == 3
    assert t.bind(request=req('get', page='11')).paginator.page == 10


@pytest.mark.parametrize('page', ['', 'abc', '1.5'])
def test_paginator_ignores_a_page_that_is_not_a_number(page):
    t = Table(page_size=1, rows=list(range(10)))
    assert t.bind(request=req('get', page=page)).paginator.page == 1


@pytest.mark.django_db
def test_reinvoke():
    class MyTable(Table):
        class Meta:
            auto__model = TFoo

    class MyPage(Page):
        my_table = MyTable(columns__a__filter__include=True)

    assert 'a' in MyPage().bind(request=req('get')).parts.my_table.query.filters
    assert (
        'a'
        not in MyPage(parts__my_table__columns__a__filter__include=False)
        .bind(request=req('get'))
        .parts.my_table.query.filters
    )


@pytest.mark.django_db
def test_reinvoke_2():
    class MyTable(Table):
        class Meta:
            auto__model = TFoo
            columns__a__filter__include = True

    assert 'a' in MyTable().bind(request=req('get')).query.filters

    class MyPage(Page):
        my_table = MyTable()

        class Meta:
            parts__my_table__columns__a__filter__include = False

    assert 'a' not in MyPage().bind(request=req('get')).parts.my_table.query.filters
    assert (
        'a'
        in MyPage(parts__my_table__columns__a__filter__include=True)
        .bind(request=req('get'))
        .parts.my_table.query.filters
    )


def test_cell_value_is_none_if_attr_is_none():
    class MyTable(Table):
        foo = Column(attr=None)

    rows = [11]  # this would blow up if we tried to access pretty much any attribute from it

    t = MyTable(rows=rows).bind(request=req('get'))
    bound_rows = list(t.cells_for_rows())
    assert len(bound_rows) == 1
    cells = bound_rows[0]
    assert cells['foo'].value is None

    # Check some random stuff on Cells, Cell and ColumnHeader for coverage
    assert cells.__html__() == str(cells)
    cell = cells['foo']
    assert cell.iommi_evaluate_parameters() is cell._evaluate_parameters
    assert cell.get_request() is cells.get_request()
    assert cell.get_context() == cells.get_context()
    assert repr(cell) == '<Cell column=<iommi.table.Column foo> row=11>'
    assert repr(t.header_levels[0][0]) == '<Header: foo>'


@pytest.mark.django_db
def test_automatic_url():
    foo = AutomaticUrl.objects.create(a=7)
    AutomaticUrl2.objects.create(foo=foo)

    t = Table(auto__model=AutomaticUrl2).bind(request=req('get'))
    bound_rows = list(t.cells_for_rows())
    assert len(bound_rows) == 1
    cells = bound_rows[0]
    assert cells['foo'].__html__() == '<td><a href="url here!">the str of AutomaticUrl</a></td>'


def test_icon_value():
    class TestTable(Table):
        foo = Column.icon(
            extra__icon='foo',
            cell__value=lambda row, **_: row.foo,
        )
        bar = Column.icon(
            display_name='bar',
            cell__value=lambda row, **_: row.foo,
        )

    rows = [
        Struct(foo=False),
        Struct(foo=True),
    ]

    verify_table_html(
        table=TestTable(rows=rows),
        find__name='tbody',
        # language=html
        expected_html="""
            <tbody>
                <tr>
                    <td> </td>
                    <td> </td>
                </tr>
                <tr>
                    <td> <i class="fa fa-foo fa-lg"> </td>
                    <td> bar </td>
                </tr>
            </tbody>
        """,
    )


@pytest.mark.django_db
def test_no_dispatch_parameter_in_sorting_or_pagination_links():
    foos = [TFoo.objects.create(a=x, b="foo") for x in range(4)]

    class TestTable(Table):
        a = Column.number()

    verify_table_html(
        table=TestTable(rows=TFoo.objects.all().order_by('pk')),
        query={'page_size': 2, 'page': 1, 'query': 'b="foo"'},
        find__class='iommi-table-plus-paginator',
        # language=html
        expected_html=f"""
            <div class="iommi-table-plus-paginator">
                <table class="table" >
                    <thead>
                        <tr>
                            <th class="first_column iommi_sort_header subheader">
                                <a href="?page_size=2&amp;query=b%3D%22foo%22&amp;order=a"> A </a>
                            </th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr data-pk="{foos[0].pk}">
                            <td class="rj"> 0 </td>
                        </tr>
                        <tr data-pk="{foos[1].pk}">
                            <td class="rj"> 1 </td>
                        </tr>
                    </tbody>
                </table>
                <nav aria-label="Pages" data-iommi-page-parameter="page">
                    <ul>
                        <li> <a aria-label="Page 1" class="iommi_page_link" href="?page_size=2&amp;query=b%3D%22foo%22&amp;page=1"> 1 </a> </li>
                        <li> <a aria-label="Page 2" class="iommi_page_link" href="?page_size=2&amp;query=b%3D%22foo%22&amp;page=2"> 2 </a> </li>
                        <li> <a aria-label="Next Page" class="iommi_page_link" href="?page_size=2&amp;query=b%3D%22foo%22&amp;page=2"> &gt; </a> </li>
                    </ul>
                </nav>
            </div>
        """,
    )

    verify_table_html(
        table=TestTable(rows=TFoo.objects.all().order_by('pk')),
        query={'page_size': 2, 'page': 1, 'query': 'b="foo"', '/tbody': ''},
        find__class='iommi-table-plus-paginator',
        # language=html
        expected_html=f"""
            <div class="iommi-table-plus-paginator">
                <table class="table" >
                    <thead>
                        <tr>
                            <th class="first_column iommi_sort_header subheader">
                                <a href="?page_size=2&amp;query=b%3D%22foo%22&amp;order=a"> A </a>
                            </th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr data-pk="{foos[0].pk}">
                            <td class="rj"> 0 </td>
                        </tr>
                        <tr data-pk="{foos[1].pk}">
                            <td class="rj"> 1 </td>
                        </tr>
                    </tbody>
                </table>
                <nav aria-label="Pages" data-iommi-page-parameter="page">
                    <ul>
                        <li> <a aria-label="Page 1" class="iommi_page_link" href="?page_size=2&amp;query=b%3D%22foo%22&amp;page=1"> 1 </a> </li>
                        <li> <a aria-label="Page 2" class="iommi_page_link" href="?page_size=2&amp;query=b%3D%22foo%22&amp;page=2"> 2 </a> </li>
                        <li> <a aria-label="Next Page" class="iommi_page_link" href="?page_size=2&amp;query=b%3D%22foo%22&amp;page=2"> &gt; </a> </li>
                    </ul>
                </nav>
            </div>
        """,
    )


@pytest.mark.django_db
def test_evil_names():
    from tests.models import EvilNames

    Table(auto__model=EvilNames)


def test_sort_list():
    class TestTable(Table):
        foo = Column()
        bar = Column.number(sort_key=lambda **_: 'bar')

    rows = [
        Struct(foo='c', bar=3),
        Struct(foo='b', bar=2),
        Struct(foo='a', bar=1),
    ]

    verify_table_html(
        table=TestTable(rows=rows),
        query=dict(order='bar'),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr>
                        <th class="first_column iommi_sort_header subheader"> <a href="?order=foo"> Foo </a> </th>
                        <th class="ascending first_column iommi_sort_header sorted subheader"> <a href="?order=-bar"> Bar </a> </th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td> a </td>
                        <td class="rj"> 1 </td>
                    </tr>
                    <tr>
                        <td> b </td>
                        <td class="rj"> 2 </td>
                    </tr>
                    <tr>
                        <td> c </td>
                        <td class="rj"> 3 </td>
                    </tr>
                </tbody>
            </table>
        """,
    )

    # now reversed
    verify_table_html(
        table=TestTable(rows=rows),
        query=dict(order='-bar'),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr>
                        <th class="first_column iommi_sort_header subheader"> <a href="?order=foo"> Foo </a> </th>
                        <th class="descending first_column iommi_sort_header sorted subheader"> <a href="?order=bar"> Bar </a> </th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td> c </td>
                        <td class="rj"> 3 </td>
                    </tr>
                    <tr>
                        <td> b </td>
                        <td class="rj"> 2 </td>
                    </tr>
                    <tr>
                        <td> a </td>
                        <td class="rj"> 1 </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


def test_sort_with_name():
    class TestTable(Table):
        foo = Column()
        bar = Column.number(sort_key='bar')

    rows = [
        Struct(foo='c', bar=3),
        Struct(foo='b', bar=2),
        Struct(foo='a', bar=1),
    ]

    table = TestTable(rows=rows)
    verify_table_html(
        table=table,
        query={'order': 'bar'},
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr>
                        <th class="first_column iommi_sort_header subheader"> <a href="?order=foo"> Foo </a> </th>
                        <th class="ascending first_column iommi_sort_header sorted subheader"> <a href="?order=-bar"> Bar </a> </th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td> a </td>
                        <td class="rj"> 1 </td>
                    </tr>
                    <tr>
                        <td> b </td>
                        <td class="rj"> 2 </td>
                    </tr>
                    <tr>
                        <td> c </td>
                        <td class="rj"> 3 </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


def test_sort_list_with_none_values():
    class TestTable(Table):
        foo = Column()
        bar = Column.number(sort_key='bar')

    rows = [
        Struct(foo='c', bar=3),
        Struct(foo='b', bar=2),
        Struct(foo='a', bar=None),
        Struct(foo='a', bar=None),
    ]

    verify_table_html(
        table=TestTable(rows=rows),
        query=dict(order='bar'),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr>
                        <th class="first_column iommi_sort_header subheader"> <a href="?order=foo"> Foo </a> </th>
                        <th class="ascending first_column iommi_sort_header sorted subheader"> <a href="?order=-bar"> Bar </a> </th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td> a </td>
                        <td class="rj">  </td>
                    </tr>
                    <tr>
                        <td> a </td>
                        <td class="rj">  </td>
                    </tr>
                    <tr>
                        <td> b </td>
                        <td class="rj"> 2 </td>
                    </tr>
                    <tr>
                        <td> c </td>
                        <td class="rj"> 3 </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


def test_sort_list_bad_parameter():
    class TestTable(Table):
        foo = Column()
        bar = Column.number(sort_key='bar')

    rows = [
        Struct(foo='b', bar=2),
        Struct(foo='a', bar=1),
    ]

    verify_table_html(
        table=TestTable(rows=rows),
        query=dict(order='barfology'),
        # language=html
        expected_html="""
            <table class="table" >
                <thead>
                    <tr>
                        <th class="first_column iommi_sort_header subheader"> <a href="?order=foo"> Foo </a> </th>
                        <th class="first_column iommi_sort_header subheader"> <a href="?order=bar"> Bar </a> </th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td> b </td>
                        <td class="rj"> 2 </td>
                    </tr>
                    <tr>
                        <td> a </td>
                        <td class="rj"> 1 </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


@pytest.mark.django_db
def test_sort_django_table():
    foos = [
        TFoo.objects.create(a=4711, b="c"),
        TFoo.objects.create(a=17, b="a"),
        TFoo.objects.create(a=42, b="b"),
    ]

    class TestTable(Table):
        a = Column.number()
        b = Column()

    verify_table_html(
        table=TestTable(rows=TFoo.objects.all()),
        query=dict(order='a'),
        # language=html
        expected_html=f"""\
            <table class="table" >
                <thead>
                    <tr>
                        <th class="ascending first_column iommi_sort_header sorted subheader"> <a href="?order=-a"> A </a> </th>
                        <th class="first_column iommi_sort_header subheader"> <a href="?order=b"> B </a> </th>
                    </tr>
                </thead>
                <tbody>
                    <tr data-pk="{foos[1].pk}">
                        <td class="rj"> 17 </td>
                        <td> a </td>
                    </tr>
                    <tr data-pk="{foos[2].pk}">
                        <td class="rj"> 42 </td>
                        <td> b </td>
                    </tr>
                    <tr data-pk="{foos[0].pk}">
                        <td class="rj"> 4711 </td>
                        <td> c </td>
                    </tr>
                </tbody>
            </table>
        """,
    )

    # now reversed
    verify_table_html(
        table=TestTable(rows=TFoo.objects.all()),
        query=dict(order='-a'),
        # language=html
        expected_html=f"""\
            <table class="table" >
                 <thead>
                     <tr>
                         <th class="descending first_column iommi_sort_header sorted subheader"> <a href="?order=a"> A </a> </th>
                         <th class="first_column iommi_sort_header subheader"> <a href="?order=b"> B </a> </th>
                     </tr>
                 </thead>
                 <tbody>
                     <tr data-pk="{foos[0].pk}">
                         <td class="rj"> 4711 </td>
                         <td> c </td>
                     </tr>
                     <tr data-pk="{foos[2].pk}">
                         <td class="rj"> 42 </td>
                         <td> b </td>
                     </tr>
                     <tr data-pk="{foos[1].pk}">
                         <td class="rj"> 17 </td>
                         <td> a </td>
                     </tr>
                 </tbody>
            </table>
        """,
    )


def test_order_by_on_list_nested():
    rows = [
        Struct(foo=Struct(bar='c')),
        Struct(foo=Struct(bar='b')),
        Struct(foo=Struct(bar='a')),
    ]

    sorted_rows = ordered_by_on_list(rows, 'foo__bar', False)
    assert sorted_rows == list(reversed(rows))


def test_sort_default_desc_no_sort():
    class TestTable(Table):
        foo = Column()
        bar = Column(sort_default_desc=True)

    verify_table_html(
        table=TestTable(rows=[]),
        query=dict(),
        find__name='thead',
        # language=html
        expected_html="""
            <thead>
                <tr>
                    <th class="first_column iommi_sort_header subheader"> <a href="?order=foo"> Foo </a> </th>
                    <th class="first_column iommi_sort_header subheader"> <a href="?order=-bar"> Bar </a> </th>
                </tr>
            </thead>
        """,
    )


def test_sort_default_desc_other_col_sorted():
    class TestTable(Table):
        foo = Column()
        bar = Column(sort_default_desc=True)

    verify_table_html(
        table=TestTable(rows=[]),
        query=dict(order='foo'),
        find__name='thead',
        # language=html
        expected_html="""\
            <thead>
                <tr>
                    <th class="ascending first_column iommi_sort_header sorted subheader">
                        <a href="?order=-foo"> Foo </a>
                    </th>
                    <th class="first_column iommi_sort_header subheader">
                        <a href="?order=-bar"> Bar </a>
                    </th>
                </tr>
            </thead>
        """,
    )


def test_sort_default_desc_already_sorted():
    class TestTable(Table):
        foo = Column()
        bar = Column(sort_default_desc=True)

    verify_table_html(
        table=TestTable(rows=[]),
        query=dict(order='bar'),
        find__name='thead',
        # language=html
        expected_html="""
            <thead>
                <tr>
                    <th class="first_column iommi_sort_header subheader"> <a href="?order=foo"> Foo </a> </th>
                    <th class="ascending first_column iommi_sort_header sorted subheader"> <a href="?order=-bar"> Bar </a> </th>
                </tr>
            </thead>
        """,
    )


@pytest.mark.django_db
def test_sort_django_table_from_model():
    foos = [
        TFoo.objects.create(a=4711, b="c"),
        TFoo.objects.create(a=17, b="a"),
        TFoo.objects.create(a=42, b="b"),
    ]

    verify_table_html(
        table=Table(auto__rows=TFoo.objects.all()),
        query=dict(order='a'),
        # language=html
        expected_html=f"""
            <table class="table" >
                <thead>
                    <tr>
                        <th class="ascending first_column iommi_sort_header sorted subheader"> <a href="?order=-a"> A </a> </th>
                        <th class="first_column iommi_sort_header subheader"> <a href="?order=b"> B </a> </th>
                    </tr>
                </thead>
                <tbody>
                    <tr data-pk="{foos[1].pk}">
                        <td class="rj"> 17 </td>
                        <td> a </td>
                    </tr>
                    <tr data-pk="{foos[2].pk}">
                        <td class="rj"> 42 </td>
                        <td> b </td>
                    </tr>
                    <tr data-pk="{foos[0].pk}">
                        <td class="rj"> 4711 </td>
                         <td> c </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


@pytest.mark.django_db
def test_default_sort_key_on_foreign_key():
    table = Table(auto__model=SortKeyOnForeignKeyB).bind(request=req('get'))
    assert table.columns.remote.sort_key == 'remote__name'


def test_title_default_to_none():
    table = Table(rows=[]).bind(request=req('get'))
    assert table.title is None

    assert 'None' not in str(table)


@pytest.mark.skip('This assert is broken currently, due to value_to_q being a function by default which is truthy')
@pytest.mark.django_db
def test_error_when_inserting_field_into_query_form_with_no_attr():  # pragma: no cover
    with pytest.raises(AssertionError):
        Table(
            auto__model=TFoo,
            auto__include=[],
            query__filters__not_in_t_foo=Filter.choice(attr=None, choices=['Foo', 'Track']),
        ).bind(request=req('get'))


@pytest.mark.django_db
def test_inserting_field_into_query_form_with_no_attr_and_bypassing_check():
    # Does not raise
    Table(
        auto__model=TFoo,
        auto__include=[],
        query__filters__not_in_t_foo=Filter.choice(
            attr=None,
            choices=['Foo', 'Track'],
            is_valid_filter=lambda **_: (True, ''),
        ),
    ).bind(request=req('get'))


@pytest.mark.django_db
def test_insert_into_query_form_bypassing_query():
    t = Table(
        auto__model=TFoo,
        auto__include=[],
        query__form__fields__not_in_t_foo=Field.choice(choices=['Foo', 'Track']),
    ).bind(request=req('get'))

    assert 'not_in_t_foo' in keys(t.query.form.fields)


@pytest.mark.django_db
def test_insert_field_into_query_form():
    table = Table(
        auto__model=TFoo,
        query__form__fields__not_in_t_foo=Field.choice(choices=['Foo', 'Track']),
    ).bind(request=req('get'))

    assert 'not_in_t_foo' in keys(table.query.form.fields)


@pytest.mark.django_db
def test_auto_model_dunder_path():
    tfoo = TFoo.objects.create(a=1, b='2')
    tbar = TBar.objects.create(foo=tfoo, c=True)
    TBar2.objects.create(bar=tbar)

    table = Table(
        auto__model=TBar2,
        auto__include=['bar__foo'],
        # columns__bar_foo__bulk__include=True,
    ).bind(request=req('get'))

    assert 'bar_foo' in keys(table.columns)
    # Nested FK access should trigger select_related (#586)
    assert 'bar' in table.sorted_and_filtered_rows.query.select_related
    table.__html__()


@pytest.mark.django_db
def test_auto_model_dunder_path_1to1_reverse():
    foo = Foo.objects.create(foo=1)
    FieldFromModelOneToOneTest.objects.create(foo_one_to_one=foo, f_char="dunder_1to1")
    assert foo.fieldfrommodelonetoonetest.f_char == "dunder_1to1"
    table = Table(
        auto__model=Foo,
        auto__include=[
            "foo",
            "fieldfrommodelonetoonetest__f_char",
        ],
    ).bind(request=req('get'))
    assert "fieldfrommodelonetoonetest_f_char" in keys(table.columns)


@pytest.mark.django_db
def test_custom_related_query_name():
    foo = Foo.objects.create(foo=1)
    Qux.objects.create(foo=foo, lang='en', name='first english item')
    Qux.objects.create(foo=foo, lang='cs', name='první česká položka')
    foo2 = Foo.objects.create(foo=1)
    Qux.objects.create(foo=foo2, lang='en', name='second english item')
    Qux.objects.create(foo=foo2, lang='cs', name='druhá česká položka')

    table = Table(
        auto__model=Foo,
        auto__include=['qux__name'],
        rows=Foo.objects.prefetch_related('quxes').filter(qux__lang='en'),
        columns__qux_name__filter__include=True,
        columns__qux_name__filter__freetext=True,
    )

    bound_table1 = table.bind(request=req('get', freetext_search='first'))
    assert 'qux_name' in keys(bound_table1.columns)
    assert len(bound_table1.get_visible_rows()) == 1
    bound_table1.__html__()

    bound_table2 = table.bind(request=req('get', order='-qux_name'))
    assert 'qux_name' in keys(bound_table2.columns)
    assert len(bound_table2.get_visible_rows()) == 2
    assert bound_table2.get_visible_rows().first().qux.name == 'second english item'
    bound_table2.__html__()


@pytest.mark.django_db
def test_invalid_form_message():
    invalid_form_message = 'Seventh Star'
    table = Table(
        auto__model=TBar,
        columns__foo__filter__include=True,
        invalid_form_message=invalid_form_message,
    )
    table = table.bind(request=req('get', foo=11))  # 11 isn't in valid choices!
    assert invalid_form_message in table.__html__()


@pytest.mark.django_db
def test_invalid_form_message_callable():
    invalid_form_message = 'Seventh Star'
    table = Table(
        auto__model=TBar,
        columns__foo__filter__include=True,
        invalid_form_message=lambda user, **_: invalid_form_message,
    )
    table = table.bind(request=req('get', foo=11))  # 11 isn't in valid choices!
    assert invalid_form_message in table.__html__()


@pytest.mark.django_db
def test_empty_message():
    empty_message = 'Destruction of the empty spaces was my one and only crime'
    verify_table_html(
        table=Table(empty_message=empty_message, rows=[]),
        find__class='iommi-table-container',
        # language=html
        expected_html=f"""
            <div class='iommi-table-container' data-endpoint='/endpoints/tbody' data-iommi-id=''>
                {empty_message}
            </div>
        """,
    )


@pytest.mark.django_db
def test_empty_message_callable():
    empty_message = 'Destruction of the empty spaces was my one and only crime'
    verify_table_html(
        table=Table(empty_message=lambda user, **_: empty_message, rows=[]),
        find__class='iommi-table-container',
        # language=html
        expected_html=f"""
            <div class='iommi-table-container' data-endpoint='/endpoints/tbody' data-iommi-id=''>
                {empty_message}
            </div>
        """,
    )


def test_empty_empty_message():
    verify_table_html(
        table=Table(empty_message='', rows=[]),
        find__class='iommi-table-container',
        # language=html
        expected_html="""
            <div class='iommi-table-container' data-endpoint='/endpoints/tbody' data-iommi-id='' />
        """,
    )


@pytest.mark.django_db
def test_column_include_false_excludes_bulk_and_filter():
    class MyTable(Table):
        foo = Column(
            include=False,
            filter__include=True,
            bulk__include=True,
        )

        bar = Column(
            include=lambda **_: False,
            filter__include=True,
            bulk__include=True,
        )

        c = Column(
            filter__include=True,
            bulk__include=True,
        )

        class Meta:
            model = TBar

    t = MyTable().bind(request=req('get'))

    assert 'foo' not in t.columns
    assert 'bar' not in t.columns
    assert set(t.query.filters.keys()) == {'c'}
    assert set(t.query.form.fields.keys()) == {'c'}
    assert set(t.bulk.fields.keys()) == {'_all_pks_', 'c'}


@pytest.mark.django_db
def test_auto_model_include_pk():
    t = Table(
        auto__model=TBar,
        auto__include=['pk'],
    ).bind(request=req('get'))
    assert 'pk' in t.columns


def test_h_tag():
    class TestTable(Table):
        foo = Column()

    rows = [
        Struct(foo=False),
    ]

    verify_table_html(
        table=TestTable(rows=rows, h_tag=html.h1('foo', attrs__class__foo=True)),
        find__name='h1',
        # language=html
        expected_html="<h1 class='foo'> foo </h1>",
    )

    verify_table_html(
        table=TestTable(rows=rows, title='bar', h_tag__attrs__class__bar=True),
        find__name='h1',
        # language=html
        expected_html=" <h1 class='bar'> Bar </h1>",
    )


@pytest.mark.django_db
def test_lazy_rows(settings):
    settings.DEBUG = True
    set_sql_debug(SQL_DEBUG_LEVEL_ALL)
    q = TBar.objects.all()
    choices = [1, 2, 3]
    t = Table(
        model=TBar,
        rows=lambda **_: q,
        columns__foo=Column.choice(
            choices=choices,
            filter__include=True,
        ),
    ).bind()
    assert t.query.form.fields.foo.choices == choices
    assert q._result_cache is None, "No peeking!"


@pytest.mark.django_db
def test_lazy_paginator(settings):
    settings.DEBUG = True
    set_sql_debug(SQL_DEBUG_LEVEL_ALL)
    q = TBar.objects.all()
    choices = [1, 2, 3]
    t = Table(
        model=TBar,
        rows=lambda **_: q,
        columns__foo=Column.choice(
            choices=choices,
            filter__include=True,
        ),
    ).bind(request=req('get'))
    assert t.query.form.fields.foo.choices == choices
    assert 'page' not in t._bound_members.parts._bound_members, "No peeking!"
    t.__html__()
    assert t.visible_rows is not None
    assert 'page' in t._bound_members.parts._bound_members, "Did you not peek?"


@pytest.mark.django_db
def test_rows_should_not_cache():
    q = TBar.objects.all()
    assert q._result_cache is None, "Cache should be empty"
    Table(
        model=TBar,
        rows=lambda **_: q,
    ).bind(request=req('get')).render_to_response()
    assert q._result_cache is None, "Cache should be empty"


@pytest.mark.django_db
def test_choice_queryset_choices_should_not_cache():
    TFoo.objects.create(a=1)
    q = TFoo.objects.all()
    Table(
        auto__model=TFoo,
        columns__a=Column.choice_queryset(
            choices=q,
            filter__include=True,
            filter__field__template='iommi/form/choice.html',
            bulk__include=True,
            bulk__template='iommi/form/choice.html',
        ),
    ).bind(request=req('get')).render_to_response()
    assert q._result_cache is None, "Cache should be empty"


@pytest.mark.django_db
def test_auto_model_for_text_choices():
    class TestTable(Table):
        class Meta:
            auto__model = ChoicesModel

    verify_table_html(
        table=TestTable(rows=[]),
        find__name='tbody',
        expected_html="<tbody></tbody>",
    )


@pytest.mark.django_db
def test_auto_model_for_text_choices_with_choices_class():
    from tests.models import ChoicesClassModel

    ChoicesClassModel.objects.create(color='purple_thing-thing')

    class TestTable(Table):
        class Meta:
            auto__model = ChoicesClassModel

    verify_table_html(table=TestTable(), find__name='td', expected_html="<td>Purple</td>")


@pytest.mark.django_db
def test_table_foreign_key_column_name():
    t = Table(
        auto__model=TBar,
        auto__include=['foo'],
    ).bind(request=req('get'))
    assert t.columns.foo.display_name == 'Foo'


def test_filter_model_mixup():
    t = Table(auto__model=TBar, page_size=None).bind(request=req('get'))
    assert t.columns.foo.model == TFoo


@pytest.mark.django_db
def test_nest_table_inside_form_does_not_crash_due_to_nested_forms():
    # This used to crash
    Form(auto__instance=TFoo(), fields__a_table=Table(auto__model=TFoo)).bind(request=req('get'))


@pytest.mark.django_db
def test_tbody_refined():
    TFoo.objects.create(a=1, b='middle')
    t = Table(
        auto__model=TFoo,
        auto__include=['b'],
        tbody__children__before=Fragment('before', after=0),
        tbody__children__after=Fragment('after', after=LAST),
    ).bind(request=req('get'))
    rendered = t.__html__()
    assert rendered.index('before') < rendered.index('middle') < rendered.index('after')


def test_filter_model_mixup2():
    t = Table(auto__model=TBar, auto__include=['foo__a']).bind(request=req('get'))
    assert t.columns.foo_a.model == TFoo


def test_turn_off_entire_query():
    t = Table(auto__model=TBar, columns__foo__filter__include=True, query__include=False).bind(request=req('get'))
    assert t.query is None


@pytest.mark.django_db
def test_text_choices():
    from tests.models import ChoicesClassModel

    ChoicesClassModel(color='purple').save()
    ChoicesClassModel(color='orange').save()

    table = Table(
        auto__rows=ChoicesClassModel.objects.all(),
        columns__color__filter__include=True,
    )
    table = table.bind(request=req('get', color='orange'))

    assert table.get_visible_rows().get().color == 'orange'

    form = table.query.form
    field = form.fields.color
    assert field.choices == ['purple_thing-thing', 'orange']

    choice, label = list(ChoicesClassModel.ColorChoices.choices)[0]
    assert field.invoke_callback(field.choice_id_formatter, choice=choice) == choice
    assert field.invoke_callback(field.choice_display_name_formatter, choice=choice) == label
    assert field.choice_tuples == [
        (None, '', '---', False, 0),
        ('purple_thing-thing', 'purple_thing-thing', 'Purple', False, 1),
        ('orange', 'orange', 'Orange', True, 2),
    ]


@pytest.mark.django_db
def test_int_choices():
    from tests.models import IntChoicesModel

    IntChoicesModel(status=303).save()
    IntChoicesModel(status=301).save()
    IntChoicesModel(status=302).save()

    table = Table(
        auto__rows=IntChoicesModel.objects.all(),
        columns__status__filter__include=True,
    )
    table = table.bind(request=req('get', status='302'))

    assert table.get_visible_rows().get().status == 302

    form = table.query.form
    field = form.fields.status
    assert field.choices == [301, 302, 303]

    choice, label = list(IntChoicesModel.CHOICES)[0]
    assert field.invoke_callback(field.choice_id_formatter, choice=choice) == str(choice)
    assert field.invoke_callback(field.choice_display_name_formatter, choice=choice) == label
    assert field.choice_tuples == [
        (None, '', '---', False, 0),
        (301, '301', '301 Moved Permanently', False, 1),
        (302, '302', '302 Found', True, 2),
        (303, '303', '303 See Other', False, 3),
    ]


def test_auto_rowspan_twice():
    table = Table(rows=[Struct(a=1), Struct(a=1)], columns__a__auto_rowspan=True).refine_done()
    table.bind(request=req('get')).__html__()
    table.bind(request=req('get')).__html__()


@pytest.mark.django_db
def test_pagination_with_thousands_separator(settings):
    settings.USE_THOUSAND_SEPARATOR = True
    settings.USE_L10N = True

    for x in range(1_002):
        TFoo(a=x, b="foo").save()

    class TestTable(Table):
        a = Column.number()

    verify_table_html(
        table=TestTable(rows=TFoo.objects.all().order_by('pk')),
        query={'page_size': 1, 'page': 10001},
        find__name='nav',
        # language=html
        expected_html="""
            <nav aria-label="Pages" data-iommi-page-parameter="page">
                <ul>
                    <li> <a href="?page_size=1&amp;page=1" aria-label="First Page" class="iommi_page_link">&laquo;</a> </li>
                    <li> <a href="?page_size=1&amp;page=1001" aria-label="Previous Page" class="iommi_page_link">&lt;</a> </li>
                    <li> <a href="?page_size=1&amp;page=996" aria-label="Page 996" class="iommi_page_link">996</a> </li>
                    <li> <a href="?page_size=1&amp;page=997" aria-label="Page 997" class="iommi_page_link">997</a> </li>
                    <li> <a href="?page_size=1&amp;page=998" aria-label="Page 998" class="iommi_page_link">998</a> </li>
                    <li> <a href="?page_size=1&amp;page=999" aria-label="Page 999" class="iommi_page_link">999</a> </li>
                    <li> <a href="?page_size=1&amp;page=1000" aria-label="Page 1,000" class="iommi_page_link">1,000</a> </li>
                    <li> <a href="?page_size=1&amp;page=1001" aria-label="Page 1,001" class="iommi_page_link">1,001</a> </li>
                    <li> <a href="?page_size=1&amp;page=1002" aria-label="Page 1,002" class="iommi_page_link">1,002</a> </li>
                </ul>
            </nav>
        """,
    )


def test_insert_subtitle():
    class MyTable(Table):
        class Meta:
            title = 'title'
            outer__children__subtitle = html.h2('subtitle', after='h_tag')

    t = MyTable(rows=[]).bind().__html__()
    h1 = '<h1>Title</h1>'
    h2 = '<h2>subtitle</h2>'
    assert h1 in t
    assert h2 in t
    assert t.index(h1) < t.index(h2)


def test_custom_sorter():
    class MyTable(Table):
        class Meta:
            @staticmethod
            def sorter(rows, sort_key, descending, **_):
                assert sort_key == 'banana'
                assert descending is False

                rows.reverse()
                return rows

            default_sort_order = 'banana'

        banana = Column()

    table = MyTable(
        rows=[
            Struct(banana='yellow'),
            Struct(banana='green'),
        ],
    ).bind(request=req('get'))
    table.render_to_response()
    assert table.visible_rows == [
        Struct(banana='green'),
        Struct(banana='yellow'),
    ]


def test_custom_rows():
    class CustomRows:
        def __len__(self):
            return 8

        def __getitem__(self, key):
            assert key == slice(3, 6)
            return [
                Struct(banana='green'),
                Struct(banana='yellow'),
                Struct(banana='black'),
            ]

    class MyTable(Table):
        class Meta:
            page_size = 3
            rows = CustomRows()

            @staticmethod
            def sorter(rows, sort_key, descending, **_):
                assert sort_key == 'banana'
                assert descending is False
                return rows

        banana = Column()

    verify_table_html(
        table=MyTable(),
        query=dict(page=2, order='banana'),
        find__class="iommi-table-container",
        # language=html
        expected_html="""
            <div class="iommi-table-container" data-endpoint="/endpoints/tbody" data-iommi-id="">
                <div class="iommi-table-plus-paginator">
                    <table class="table" >
                        <thead>
                            <tr>
                                <th class="ascending first_column iommi_sort_header sorted subheader">
                                    <a href="?order=-banana"> Banana </a>
                                </th>
                            </tr>
                        </thead>
                        <tbody>
                            <tr> <td> green </td> </tr>
                            <tr> <td> yellow </td> </tr>
                            <tr> <td> black </td> </tr>
                        </tbody>
                    </table>
                    <nav aria-label="Pages" data-iommi-page-parameter="page">
                        <ul>
                            <li> <a aria-label="Previous Page" class="iommi_page_link" href="?order=banana&amp;page=1"> &lt; </li>
                            <li> <a aria-label="Page 1" class="iommi_page_link" href="?order=banana&amp;page=1"> 1 </a> </li>
                            <li> <a aria-label="Page 2" class="iommi_page_link" href="?order=banana&amp;page=2"> 2 </a> </li>
                            <li> <a aria-label="Page 3" class="iommi_page_link" href="?order=banana&amp;page=3"> 3 </a> </li>
                            <li> <a aria-label="Next Page" class="iommi_page_link" href="?order=banana&amp;page=3"> &gt; </a> </li>
                        </ul>
                    </nav>
                </div>
            </div>
        """,
    )


def test_reverse_mappings():
    form = Form(auto__model=Album).bind(request=req('get'))
    assert form.fields.artist.model_field is Album._meta.get_field('artist')
    assert form.fields.genres.model_field is Album._meta.get_field('genres')

    query = Query(auto__model=Album).bind(request=req('get'))
    assert query.filters.artist.model_field is Album._meta.get_field('artist')
    assert query.filters.genres.model_field is Album._meta.get_field('genres')

    t = Table(auto__model=Album).bind(request=req('get'))
    assert t.columns.artist.model_field is Album._meta.get_field('artist')
    # Fails:
    assert t.columns.genres.model_field is Album._meta.get_field('genres')


def assert_same_query(a, b):
    assert str(a.query) == str(b.query)


@pytest.mark.django_db
def test_choices_passed_down_through_shortcuts(big_discography):
    choices = Album.objects.filter(name__startswith='H')
    t = Table(
        model=Track,
        columns__album=Column.choice_queryset(
            choices=choices,
            filter__include=True,
        ),
    ).bind(request=req('get'))

    assert_same_query(t.columns.album.choices, choices)
    assert_same_query(t.query.filters.album.choices, choices)
    assert_same_query(t.query.form.fields.album.choices, choices)


@pytest.mark.django_db
def test_choices_passed_down_through_shortcuts_from_from_model(big_discography):
    choices = Album.objects.filter(name__startswith='H')
    t = Table(
        model=Track,
        columns__album=Column.from_model(
            model_field=Track.album.field,
            choices=choices,
            filter__include=True,
        ),
    ).bind(request=req('get'))

    assert_same_query(t.columns.album.choices, choices)
    assert_same_query(t.query.filters.album.choices, choices)
    assert_same_query(t.query.form.fields.album.choices, choices)


@pytest.mark.django_db
def test_choices_passed_down_through_shortcuts_from_from_model_declared(big_discography):
    choices = Album.objects.filter(name__startswith='H')

    class MyTable(Table):
        album = Column.from_model(
            model_field=Track.album.field,
            choices=choices,
            filter__include=True,
        )

    t = MyTable(model=Track).bind(request=req('get'))

    assert_same_query(t.columns.album.choices, choices)
    assert_same_query(t.query.filters.album.choices, choices)
    assert_same_query(t.query.form.fields.album.choices, choices)


@pytest.mark.django_db
def test_choices_passed_down_through_shortcuts_from_auto(big_discography):
    choices = Album.objects.filter(name__startswith='H')
    t = Table(
        auto__model=Track,
        auto__include=['album'],
        columns__album=dict(
            choices=choices,
            filter__include=True,
        ),
    ).bind(request=req('get'))

    assert_same_query(t.columns.album.choices, choices)
    assert_same_query(t.query.filters.album.choices, choices)
    assert_same_query(t.query.form.fields.album.choices, choices)


class MyTable(Table):
    class Meta:
        rows = Album.objects.none()

    goosfraba = Column(
        include=lambda request, **_: request.user.is_staff,
        filter__include=True,
    )


def test_filter_include1():
    view = MyTable().refine_done()
    assert list(view.bind(request=staff_req('get')).query.form.fields.keys()) == ['goosfraba']
    assert list(view.bind(request=user_req('get')).query.form.fields.keys()) == []


def test_filter_include2():
    view = MyTable().refine_done()
    assert list(view.bind(request=user_req('get')).query.form.fields.keys()) == []
    assert list(view.bind(request=staff_req('get')).query.form.fields.keys()) == ['goosfraba']


def test_filter_include_parts():
    view = MyTable().refine_done()
    assert list(view.bind(request=staff_req('get')).query.form.parts.keys()) == ['goosfraba']
    assert list(view.bind(request=user_req('get')).query.form.parts.keys()) == []


@pytest.mark.django_db
def test_table_tag_wrapper():
    foos = [TFoo.objects.create(a=x, b="foo") for x in range(4)]

    class TestTable(Table):
        a = Column.number()

    verify_table_html(
        table=TestTable(
            rows=TFoo.objects.all().order_by('pk'),
            table_tag_wrapper=dict(tag='div', attrs__class__foo=True),
        ),
        query={'page_size': 2, 'page': 1, 'query': 'b="foo"'},
        find__class='iommi-table-plus-paginator',
        # language=html
        expected_html=f"""
            <div class="iommi-table-plus-paginator">
                <div class="foo">
                    <table class="table" >
                        <thead>
                            <tr>
                                <th class="first_column iommi_sort_header subheader">
                                    <a href="?page_size=2&amp;query=b%3D%22foo%22&amp;order=a"> A </a>
                                </th>
                            </tr>
                        </thead>
                        <tbody>
                            <tr data-pk="{foos[0].pk}">
                                <td class="rj"> 0 </td>
                            </tr>
                            <tr data-pk="{foos[1].pk}">
                                <td class="rj"> 1 </td>
                            </tr>
                        </tbody>
                    </table>
                </div>
                <nav aria-label="Pages" data-iommi-page-parameter="page">
                    <ul>
                        <li> <a aria-label="Page 1" class="iommi_page_link" href="?page_size=2&amp;query=b%3D%22foo%22&amp;page=1"> 1 </a> </li>
                        <li> <a aria-label="Page 2" class="iommi_page_link" href="?page_size=2&amp;query=b%3D%22foo%22&amp;page=2"> 2 </a> </li>
                        <li> <a aria-label="Next Page" class="iommi_page_link" href="?page_size=2&amp;query=b%3D%22foo%22&amp;page=2"> &gt; </a> </li>
                    </ul>
                </nav>
            </div>
        """,
    )


@pytest.mark.django_db
def test_late_column_include_removal_trip_up_filter_choices():
    t = Table(
        model=Album,
        rows=Album.objects.none(),
        columns__artist=Column.choice_queryset(
            include=lambda **_: False,
            choices=Artist.objects.all(),
            filter__include=True,  # This tried to read the choices from the non-included column
        ),
    )
    verify_table_html(
        table=t,
        # language=HTML
        expected_html='''
            <table class="table" >
                <thead> <tr/> </thead>
                <tbody/>
            </table>
        ''',
    )


def test_tbody_endpoint():
    class TestTable(Table):
        class Meta:
            rows = [Struct(foo="foo", bar="bar")]
            container__children__top_thing = html.div('top', after=0)
            container__children__bottom_thing = html.div('bottom')

        foo = Column()
        bar = Column()

    # language=html
    expected_container_content = '''
        <div> top </div>
        <div class="iommi-table-plus-paginator">
            <table class="table">
                <thead>
                    <tr>
                        <th class="first_column iommi_sort_header subheader"> <a href="?order=foo"> Foo </a> </th>
                        <th class="first_column iommi_sort_header subheader"> <a href="?order=bar"> Bar </a> </th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td> foo </td>
                        <td> bar </td>
                    </tr>
                </tbody>
            </table>
        </div>
        <div> bottom </div>
    '''

    verify_table_html(
        table=TestTable(),
        find=dict(class_='iommi-table-container'),
        # language=html
        expected_html=f"""
            <div class="iommi-table-container" data-endpoint="/endpoints/tbody" data-iommi-id="">
                {expected_container_content}
            </div>
        """,
    )

    new_html = perform_ajax_dispatch(root=TestTable().bind(request=req('get')), path='/endpoints/tbody', value='')[
        'html'
    ]
    verify_html(
        actual_html=new_html,
        expected_html=expected_container_content,
    )


@pytest.mark.django_db
def test_default_sort_order_django_table_from_model():
    foos = [
        TFoo.objects.create(a=4711, b="c"),
        TFoo.objects.create(a=17, b="a"),
        TFoo.objects.create(a=42, b="b"),
    ]

    verify_table_html(
        table=Table(auto__rows=TFoo.objects.all(), default_sort_order="-a"),
        # language=html
        expected_html=f"""
            <table class="table" >
                <thead>
                    <tr>
                        <th class="descending first_column iommi_sort_header sorted subheader"> <a href="?order=a"> A </a> </th>
                        <th class="first_column iommi_sort_header subheader"> <a href="?order=b"> B </a> </th>
                    </tr>
                </thead>
                <tbody>
                    <tr data-pk="{foos[0].pk}">
                        <td class="rj"> 4711 </td>
                         <td> c </td>
                    </tr>
                    <tr data-pk="{foos[2].pk}">
                        <td class="rj"> 42 </td>
                        <td> b </td>
                    </tr>
                    <tr data-pk="{foos[1].pk}">
                        <td class="rj"> 17 </td>
                        <td> a </td>
                    </tr>
                </tbody>
            </table>
        """,
    )


@pytest.mark.django_db
def test_invalid_query_results_in_no_rows():
    TFoo.objects.create(a=4711, b="c")
    TFoo.objects.create(a=17, b="a")
    TFoo.objects.create(a=42, b="b")

    t = Table(
        auto__model=TFoo,
        columns__a__filter__include=True,
        columns__a__filter__field__include=True,
    )

    t_b = t.bind(request=req('get', a='not a number'))
    assert t_b.query.form.get_errors() == {'fields': {'a': {"Could not convert string to int: not a number"}}}
    assert not t_b.rows

    t_b = t.bind(request=req('get', **{'-query/query': 'a="not a number"'}))
    assert (
        t_b.query.query_error
        == """Invalid value for filter "a": Could not convert string to int: not a number"""
    )
    assert not t_b.rows


@pytest.mark.django_db
def test_data_retrieval_method(really_big_discography, django_assert_num_queries):
    class ArtistsTable(Table):
        albums = Column(cell__format=lambda row, **_: ', '.join([str(x) for x in row.albums.all()]))

        class Meta:
            rows = Artist.objects.all()

    with django_assert_num_queries(9):
        ArtistsTable().bind(request=req('get')).__html__()

    with django_assert_num_queries(3):
        ArtistsTable().refine(columns__albums__data_retrieval_method=DataRetrievalMethods.prefetch).bind(request=req('get')).__html__()

    with django_assert_num_queries(3):
        ArtistsTable().refine(columns__albums__data_retrieval_method='prefetch').bind(request=req('get')).__html__()


@pytest.mark.django_db
def test_annotate_on_broken_filters():
    t = Table(
        auto__model=TFoo,
        preprocess_rows=lambda rows, **_: rows.annotate(foo=F('a')),
    ).bind(
        request=req(
            'get',
            **{'-query/query': 'banana'},
        )
    )
    verify_table_html(
        table=t,
        find__name='tbody',
        # language=html
        expected_html="""
            <tbody>
            </tbody>
        """,
    )


def test_auto_rowspan_and_render_twice_generator(NoSortTable):  # noqa: N803
    class TestTable(NoSortTable):
        foo = Column(auto_rowspan=True)

    rows = [
        Struct(foo=1),
        Struct(foo=1),
        Struct(foo=2),
        Struct(foo=2),
    ]

    # language=html
    expected_html = """
        <table class="table" >
            <thead>
                <tr> <th class="first_column subheader"> Foo </th> </tr>
            </thead>
            <tbody>
                <tr> <td rowspan="2"> 1 </td> </tr>
                <tr> <td style="display: none"> 1 </td> </tr>
                <tr> <td rowspan="2"> 2 </td> </tr>
                <tr> <td style="display: none"> 2 </td> </tr>
            </tbody>
        </table>"""

    t = TestTable(rows=(x for x in rows))
    t = t.bind(request=req('get'))
    verify_table_html(table=t, expected_html=expected_html)
    verify_table_html(table=t, expected_html=expected_html)


def test_table_explicit_query():
    Table(
        rows=[],
        query=Query(
            filter=lambda rows, **_: rows,
        ),
    ).bind(request=req('get'))


def test_table_list_custom_query():
    Table(
        rows=[],
        query__filter=lambda rows, **_: rows,
        query__filters__foo=Filter(),
    ).bind(request=req('get'))



def test_table_headers_pick_up_sorting_from_queryset():
    t = Table(
        auto__model=Album,
        rows=Album.objects.order_by('year'),
    ).bind(request=req('get'))

    assert t.current_sort_order == 'year'


def test_table_headers_pick_up_sorting_from_model():
    assert Album._meta.ordering == ('name',)
    t = Table(
        auto__model=Album,
        rows=Album.objects.all(),
    ).bind(request=req('get'))

    assert t.current_sort_order == 'name'


@pytest.mark.django_db
def test_auto_rowspan_two_columns():
    assert not T1.objects.exists()
    T1.objects.create(pk=1, foo='a', bar='b')
    T1.objects.create(pk=2, foo='a', bar='b')
    T1.objects.create(pk=3, foo='a', bar='b')
    T1.objects.create(pk=4, foo='b', bar='a')
    T1.objects.create(pk=5, foo='b', bar='a')
    T1.objects.create(pk=6, foo='b', bar='b')

    verify_table_html(
        table=Table(
            auto__model=T1,
            columns=dict(
                foo__auto_rowspan=True,
                bar__auto_rowspan=True,
            )
        ),
        find='tbody',
        expected_html='''
        <tbody>
            <tr data-pk="1"> <td rowspan="3">             a     </td> <td rowspan="3">              b    </td> </tr>
            <tr data-pk="2"> <td style="display: none">   a     </td> <td style="display: none">    b    </td> </tr>
            <tr data-pk="3"> <td style="display: none">   a     </td> <td style="display: none">    b    </td> </tr>
            <tr data-pk="4"> <td rowspan="3">             b     </td> <td rowspan="2">              a    </td> </tr>
            <tr data-pk="5"> <td style="display: none">   b     </td> <td style="display: none">    a    </td> </tr>
            <tr data-pk="6"> <td style="display: none">   b     </td> <td rowspan="1">              b    </td> </tr>
        </tbody>
        '''
    )


@pytest.mark.django_db
def test_disallow_sorting_on_non_sortable_columns_that_have_valid_attr():
    T1.objects.create(pk=1, foo='a', bar='b')

    def preprocess_rows(rows, **_):
        for row in rows:
            row.synthetic = 1
        return rows

    t = Table(
        auto__model=T1,
        preprocess_rows=preprocess_rows,
        columns__synthetic=Column(),
    )

    # This should not crash
    t = t.bind(request=req('get', **{'order': 'synthetic'}))

    assert not t.columns.synthetic.sortable


@pytest.mark.django_db
def test_allow_sorting_on_annotated_column():
    T1.objects.create(pk=1, foo='a', bar='b')

    t = Table(
        auto__rows=T1.objects.all().annotate(annotated=Sum('pk')),
        columns__annotated=Column(
            sortable=True,
        ),
    )

    # This should not crash
    t = t.bind(request=req('get', **{'order': 'annotated'}))

    assert t.columns.annotated.sortable


@pytest.mark.skip('Validation is only done on the first level, not on nested levels for now')
@pytest.mark.django_db
def test_disallow_sorting_on_non_sortable_columns_that_have_valid_attr__nested():
    Bar.objects.create(pk=1, foo=Foo.objects.create(foo='1'))

    def preprocess_rows(rows, **_):
        for row in rows:
            row.foo.synthetic = 1
        return rows

    t = Table(
        auto__model=Bar,
        preprocess_rows=preprocess_rows,
        columns__synthetic=Column(attr='foo__synthetic'),
    )

    # This should not crash
    t = t.bind(request=req('get', **{'order': 'foo__synthetic'}))

    assert not t.columns.synthetic.sortable


@pytest.mark.django_db
def test_csv_download_escapes_all_formula_injection_prefixes_and_sets_last_modified():
    import re as _re

    for danger in ('+cmd', '-cmd', '@cmd', '=cmd'):
        CSVExportTestModel.objects.create(a=1, b='x', c=1.0, danger=danger)

    t = Table(
        auto__model=CSVExportTestModel,
        columns__a__extra_evaluated__report_name='A',
        columns__b__extra_evaluated__report_name='B',
        columns__c__extra_evaluated__report_name='C',
        columns__d__extra_evaluated__report_name='D',
        columns__danger__extra_evaluated__report_name='DANGER',
        extra_evaluated__report_name='foo',
    ).bind(request=req('get', **{'/csv': ''}))
    response = t.render_to_response()
    csv = response.getvalue().decode()

    # Every spreadsheet-formula prefix (+, -, @, =) must be neutralised with a leading tab.
    assert '\t+cmd' in csv
    assert '\t-cmd' in csv
    assert '\t@cmd' in csv
    assert '\t=cmd' in csv

    assert _re.match(
        r'^[A-Z][a-z]{2}, \d{2} [A-Z][a-z]{2} \d{4} \d{2}:\d{2}:\d{2} GMT$',
        response['Last-Modified'],
    )


@pytest.mark.django_db
def test_csv_download_whitelisted_column_is_not_escaped():
    CSVExportTestModel.objects.create(a=1, b='x', c=1.0, danger='=cmd')

    t = Table(
        auto__model=CSVExportTestModel,
        columns__a__extra_evaluated__report_name='A',
        columns__b__extra_evaluated__report_name='B',
        columns__c__extra_evaluated__report_name='C',
        columns__d__extra_evaluated__report_name='D',
        columns__danger__extra_evaluated__report_name='DANGER',
        columns__danger__extra__csv_whitelist=True,
        extra_evaluated__report_name='foo',
    ).bind(request=req('get', **{'/csv': ''}))
    csv = t.render_to_response().getvalue().decode()

    # A column marked csv_whitelist is trusted, so its value keeps the leading '=' un-escaped.
    assert '=cmd' in csv
    assert '\t=cmd' not in csv


@pytest.mark.django_db
def test_csv_download_uses_report_value_override():
    CSVExportTestModel.objects.create(a=1, b='x', c=1.0)

    t = Table(
        auto__model=CSVExportTestModel,
        columns__a__extra_evaluated__report_name='A',
        columns__a__extra_evaluated__report_value=lambda **_: 'CUSTOM_A',
        columns__b__extra_evaluated__report_name='B',
        columns__c__extra_evaluated__report_name='C',
        columns__d__extra_evaluated__report_name='D',
        columns__danger__extra_evaluated__report_name='DANGER',
        extra_evaluated__report_name='foo',
    ).bind(request=req('get', **{'/csv': ''}))
    csv = t.render_to_response().getvalue().decode()

    assert 'CUSTOM_A' in csv


def test_header_escapes_display_name_and_group():
    table = Table(
        columns__a=Column(display_name='<script>name</script>'),
        columns__b=Column(group='<script>group</script>'),
        rows=[Struct(a=1, b=2)],
    )
    html = table.bind(request=req('get')).__html__()

    assert '&lt;script&gt;name&lt;/script&gt;' in html
    assert '&lt;script&gt;group&lt;/script&gt;' in html
    assert '<script>' not in html


def test_header_keeps_display_name_and_group_that_are_marked_as_safe():
    table = Table(
        columns__a=Column(display_name=mark_safe('<i class="name"></i>')),
        columns__b=Column(group=mark_safe('<i class="group"></i>')),
        rows=[Struct(a=1, b=2)],
    )
    html = table.bind(request=req('get')).__html__()

    assert '<i class="name"></i>' in html
    assert '<i class="group"></i>' in html


def _incremental_table(**kwargs):
    return Table(
        **{
            'rows': [Struct(pk=i, value=i) for i in range(1, 7)],
            'columns__value': Column(),
            'page_size': 2,
            'parts__page__trigger': PaginatorTrigger.LOAD_MORE,
            'parts__page__show_page_links': False,
            **kwargs,
        }
    )


def _incremental_request(cursor, start=None, **extra):
    data = {'/incremental_page': cursor, **extra}
    if start is not None:
        data['page_incremental_start'] = start
    return req('get', **data)


@pytest.mark.parametrize('show_page_links', [False, True])
@pytest.mark.parametrize(
    'cursor, start, expected_pks, expected_has_more',
    [
        ('2', None, [3, 4], True),
        ('3', None, [5, 6], False),
        ('2', '2', [3, 4], True),
        ('3', '2', [5, 6], False),
    ],
)
def test_incremental_endpoint_valid_cursor(show_page_links, cursor, start, expected_pks, expected_has_more):
    table = _incremental_table(parts__page__show_page_links=show_page_links).bind(
        request=_incremental_request(cursor, start)
    )
    response = table.render_to_response()
    assert response.status_code == 200
    data = json.loads(response.content)
    assert data['has_more'] is expected_has_more
    assert data['next_cursor'] == (str(int(cursor) + 1) if expected_has_more else None)
    assert [x.pk for x in table.paginator.rows] == expected_pks
    assert table.paginator.has_more is expected_has_more
    assert table.paginator.page == int(cursor)
    assert table.paginator.start_page == int(start or '1')
    assert [int(x['data-pk']) for x in BeautifulSoup(data['html'], 'html.parser').select('[data-pk]')] == expected_pks


@pytest.mark.parametrize('show_page_links', [False, True])
@pytest.mark.parametrize(
    'cursor, start, expected',
    [
        ('1', None, 'Invalid cursor'),
        ('02', None, 'Invalid cursor'),
        ('x', None, 'Invalid cursor'),
        ('1234567', None, 'Invalid cursor'),
        # past the last row
        ('4', None, 'Invalid cursor'),
        ('2', '0', 'Invalid start page'),
        ('3', '02', 'Invalid start page'),
        ('2', 'x', 'Invalid start page'),
        ('2', '١', 'Invalid start page'),
        ('2', '3', 'Invalid start page'),
        ('2', '1234567', 'Invalid start page'),
    ],
)
def test_incremental_endpoint_invalid_input(show_page_links, cursor, start, expected):
    table = _incremental_table(parts__page__show_page_links=show_page_links)
    response = table.bind(request=_incremental_request(cursor, start)).render_to_response()
    assert response.status_code == 400
    assert response.content.decode() == expected


def test_incremental_endpoint_invalid_when_trigger_evaluates_to_none():
    table = _incremental_table(parts__page__trigger=lambda **_: None)
    response = table.bind(request=_incremental_request('2')).render_to_response()
    assert response.status_code == 400
    assert response.content.decode() == 'Invalid cursor'


@pytest.mark.parametrize(
    'page_size, cursor, start, expected_status',
    [
        (1, '100000', '100000', 200),
        (1, '100001', None, 400),
        (1, '1', None, 400),
        # (cursor - 1) * page_size may not be more than 10 000 000
        (1000, '10001', None, 200),
        (1000, '10002', None, 400),
        (909091, '11', None, 200),
        (909091, '12', None, 400),
    ],
)
def test_incremental_endpoint_cursor_limits(page_size, cursor, start, expected_status):
    calls = []

    def slice(bottom, top, page_size, table, rows, **_):
        calls.append((bottom, top, page_size))
        return [Struct(pk=bottom + 1, value=0)]

    table = _incremental_table(
        page_size=page_size,
        max_page_size=page_size,
        parts__page__slice=slice,
    ).bind(request=_incremental_request(cursor, start))
    assert table.paginator.page == 1  # binds the paginator, which slices the first page
    calls.clear()

    response = table.render_to_response()
    assert response.status_code == expected_status
    if expected_status == 200:
        bottom = (int(cursor) - 1) * page_size
        assert calls == [(bottom, bottom + page_size + 1, page_size)]
    else:
        assert response.content.decode() == 'Invalid cursor'
        assert calls == []


@pytest.mark.parametrize(
    'cursor, expected_page_numbers, expected_show_first, expected_show_last, expected_has_more',
    [
        ('2', list(range(1, 14)), False, True, True),
        ('10', list(range(4, 17)), True, True, True),
        ('20', list(range(14, 21)), True, False, False),
    ],
)
def test_incremental_endpoint_updates_paginator_context(
    cursor, expected_page_numbers, expected_show_first, expected_show_last, expected_has_more
):
    table = Table(
        rows=[Struct(pk=i, value=i) for i in range(1, 21)],
        columns__value=Column(),
        page_size=1,
        parts__page__trigger=PaginatorTrigger.LOAD_MORE,
    ).bind(request=_incremental_request(cursor, '2', foo='bar', page='5'))
    table.render_to_response()

    page = int(cursor)
    context = table.paginator.context
    assert {
        k: context[k]
        for k in [
            'page',
            'has_next',
            'has_previous',
            'next',
            'previous',
            'extra',
            'page_numbers',
            'show_first',
            'show_last',
        ]
    } == dict(
        page=page,
        has_next=expected_has_more,
        has_previous=True,
        next=page + 1 if expected_has_more else None,
        previous=page - 1,
        extra='foo=bar&',
        page_numbers=expected_page_numbers,
        show_first=expected_show_first,
        show_last=expected_show_last,
    )


def test_incremental_endpoint_without_extra_parameters():
    table = _incremental_table().bind(request=_incremental_request('2'))
    table.render_to_response()
    assert table.paginator.context['extra'] == ''


def test_incremental_query_key():
    from iommi.table import incremental_query_key

    data = {
        '/incremental_page': '2',
        'page': '3',
        'page_incremental_start': '2',
        'page_size': '5',
        'b': ['2', '1'],
        'a': '1',
        't/x': '1',
    }

    root = Table(rows=[], columns__value=Column(), page_size=1).bind(request=req('get', **data))
    assert incremental_query_key(root) == [
        ('a', ['1']),
        ('b', ['2', '1']),
        ('page_size', ['5']),
        ('t/x', ['1']),
    ]

    page = Page(
        parts__t=Table(rows=[], columns__value=Column(), page_size=1),
    ).bind(request=req('get', **data))
    nested = page.parts.t
    assert nested.iommi_path == 't'
    assert nested.paginator.iommi_path == 'page'
    assert incremental_query_key(nested) == [
        ('page_size', ['5']),
        ('t/x', ['1']),
    ]

    assert incremental_query_key(Table(rows=[], columns__value=Column(), page_size=1).bind()) == []


@pytest.mark.django_db
@pytest.mark.parametrize(
    'make_rows, expected_order_by',
    [
        # Meta.ordering = ('name',)
        (lambda: Artist.objects.all(), ('name', 'pk')),
        (lambda: Artist.objects.order_by('-name'), ('-name', '-pk')),
        (lambda: Artist.objects.order_by('name', '-pk'), ('name', '-pk')),
        # .order_by() drops the Meta ordering
        (lambda: Artist.objects.order_by(), ('pk',)),
    ],
)
def test_incremental_pagination_adds_pk_tie_breaker(make_rows, expected_order_by):
    # An unknown sort column makes table sorting bail out before it adds its own pk
    # tie-breaker, so the incremental paginator has to make the ordering stable itself
    table = Table(
        auto__model=Artist,
        rows=make_rows(),
        page_size=2,
        parts__page__trigger=PaginatorTrigger.LOAD_MORE,
    ).bind(request=req('get', order='does_not_exist'))
    assert table.paginator.rows is not None
    assert table.sorted_and_filtered_rows.query.order_by == expected_order_by


@pytest.mark.parametrize('max_page_size', [0, '10'])
def test_max_page_size_must_be_a_positive_int(max_page_size):
    table = Table(rows=[1, 2], page_size=1, max_page_size=max_page_size).bind(request=req('get'))
    with pytest.raises(AssertionError) as e:
        table.paginator

    assert str(e.value) == 'max_page_size must evaluate to a positive integer'


@pytest.mark.parametrize('page_size', [0, None])
def test_incremental_pagination_requires_a_positive_page_size(page_size):
    table = Table(
        rows=[1, 2],
        page_size=page_size,
        parts__page__trigger=PaginatorTrigger.LOAD_MORE,
    ).bind(request=req('get'))
    with pytest.raises(AssertionError) as e:
        table.paginator

    assert str(e.value) == 'Incremental pagination requires a positive page_size'


def test_paginator_without_page_size():
    table = Table(rows=[1, 2], page_size=None).bind(request=req('get'))
    assert table.paginator.count is None
    assert table.paginator.number_of_pages == 1
    assert table.paginator.__html__() == ''


def test_incremental_pagination_slice_arguments():
    calls = []

    def slice(bottom, top, page_size, table, rows, **_):
        calls.append((bottom, top, page_size))
        return rows[bottom:top]

    table = _incremental_table(parts__page__slice=slice).bind(request=req('get', page='2'))
    assert [x.pk for x in table.paginator.rows] == [3, 4]
    assert table.paginator.has_more is True
    assert calls == [(2, 5, 2)]


@pytest.mark.parametrize(
    'page, expected_pks, expected_has_more, expected_is_paginated',
    [
        ('1', [1, 2], True, True),
        ('3', [5, 6], False, True),
        # page links aren't counted, so a page far beyond the end is just empty
        ('8', [], False, True),
    ],
)
def test_incremental_pagination_without_page_links(page, expected_pks, expected_has_more, expected_is_paginated):
    table = _incremental_table().bind(request=req('get', page=page))
    paginator = table.paginator
    assert paginator.number_of_pages is None
    assert [x.pk for x in paginator.rows] == expected_pks
    assert paginator.count == len(expected_pks)
    assert paginator.has_more is expected_has_more
    assert paginator.is_paginated() is expected_is_paginated
    assert paginator.context['page_numbers'] == []
    assert paginator.context['show_last'] is False


@pytest.mark.parametrize(
    'rows, expected_is_paginated',
    [
        ([Struct(pk=1, value=1), Struct(pk=2, value=2)], False),
        ([Struct(pk=1, value=1), Struct(pk=2, value=2), Struct(pk=3, value=3)], True),
    ],
)
def test_incremental_pagination_is_paginated_on_first_page(rows, expected_is_paginated):
    table = _incremental_table(rows=rows).bind(request=req('get'))
    assert table.paginator.is_paginated() is expected_is_paginated


def test_incremental_pagination_is_paginated_on_last_page():
    table = _incremental_table(rows=[Struct(pk=i, value=i) for i in range(1, 4)]).bind(request=req('get', page='2'))
    assert table.paginator.has_more is False
    assert table.paginator.is_paginated() is True


def test_incremental_pagination_without_page_links_empty_message():
    non_empty = _incremental_table(empty_message='EMPTY').bind(request=req('get'))
    assert 'EMPTY' not in non_empty.__html__()

    empty = _incremental_table(rows=[], empty_message='EMPTY').bind(request=req('get'))
    assert 'EMPTY' in empty.__html__()


@pytest.mark.parametrize(
    'page, expected_page_numbers, expected_show_first, expected_show_last',
    [
        ('1', list(range(1, 14)), False, True),
        ('10', list(range(4, 17)), True, True),
        ('20', list(range(14, 21)), True, False),
    ],
)
def test_paginator_context(page, expected_page_numbers, expected_show_first, expected_show_last):
    table = Table(
        rows=[Struct(pk=i, value=i) for i in range(1, 21)],
        columns__value=Column(),
        page_size=1,
    ).bind(request=req('get', page=page))
    context = table.paginator.context
    assert {
        k: context[k]
        for k in ['page', 'page_size', 'pages', 'hits', 'extra', 'page_numbers', 'show_first', 'show_last']
    } == dict(
        page=int(page),
        page_size=1,
        pages=20,
        hits=20,
        extra='',
        page_numbers=expected_page_numbers,
        show_first=expected_show_first,
        show_last=expected_show_last,
    )


def test_paginator_min_page_size_merges_small_last_page():
    table = Table(
        rows=[Struct(pk=i, value=i) for i in range(1, 6)],
        columns__value=Column(),
        page_size=2,
        parts__page__min_page_size=2,
    ).bind(request=req('get', page='2'))
    assert table.paginator.number_of_pages == 2
    assert [x.pk for x in table.paginator.rows] == [3, 4, 5]


def test_paginator_single_page_rows():
    rows = [Struct(pk=1, value=1)]
    table = Table(rows=rows, columns__value=Column(), page_size=10).bind(request=req('get'))
    assert table.paginator.number_of_pages == 1
    assert table.paginator.rows is rows


def test_paginator_callable_attrs_and_tags():
    table = Table(
        rows=[Struct(pk=i, value=i) for i in range(1, 4)],
        columns__value=Column(),
        page_size=1,
        parts__page__container__tag=lambda paginator, **_: 'ol',
        parts__page__container__attrs__class__my_container=lambda paginator, **_: True,
        parts__page__item__attrs__class__my_item=lambda paginator, **_: True,
        parts__page__active_item__tag=lambda paginator, **_: 'span',
        parts__page__active_item__attrs__class__my_active_item=lambda paginator, **_: True,
        parts__page__link__attrs__class__my_link=lambda paginator, **_: True,
        parts__page__active_link__attrs__class__my_active_link=lambda paginator, **_: True,
    ).bind(request=req('get', page='2'))
    soup = BeautifulSoup(table.paginator.__html__(), 'html.parser')
    container = soup.select_one('ol')
    assert container['class'] == ['my_container']
    items = container.find_all(recursive=False)
    assert [(x.name, x.get('class')) for x in items] == [
        ('li', ['my_item']),
        ('span', ['my_item']),
        ('span', ['my_active_item', 'my_item']),
        ('span', ['my_item']),
        ('li', ['my_item']),
    ]
    assert [{'my_link', 'my_active_link'} & set(x.a['class']) for x in items] == [
        {'my_link'},
        {'my_link'},
        {'my_active_link', 'my_link'},
        {'my_link'},
        {'my_link'},
    ]


def test_paginator_link_tags_are_evaluated():
    table = Table(
        rows=[Struct(pk=i, value=i) for i in range(1, 4)],
        columns__value=Column(),
        page_size=1,
        parts__page__link__tag=lambda paginator, **_: 'a',
        parts__page__active_link__tag=lambda paginator, **_: 'b',
    ).bind(request=req('get'))
    assert table.paginator.link.tag == 'a'
    assert table.paginator.active_link.tag == 'b'


def test_incremental_pagination_marks_every_page_link():
    table = Table(
        rows=[Struct(pk=i, value=i) for i in range(1, 4)],
        columns__value=Column(),
        page_size=1,
        parts__page__trigger=PaginatorTrigger.LOAD_MORE,
    ).bind(request=req('get', page='2'))
    links = BeautifulSoup(table.paginator.__html__(), 'html.parser').select('a[aria-label]')
    assert [x['aria-label'] for x in links] == ['Previous Page', 'Page 1', 'Page 2', 'Page 3', 'Next Page']
    assert all(x.has_attr('data-iommi-incremental-page-link') for x in links)


def test_incremental_pagination_buttons_use_table_style():
    table = Table(
        iommi_style='bulma',
        rows=[Struct(pk=i, value=i) for i in range(3)],
        columns__value=Column(),
        page_size=1,
        parts__page__trigger=PaginatorTrigger.LOAD_MORE,
    ).bind(request=req('get'))
    soup = BeautifulSoup(str(table), 'html.parser')
    assert 'button' in soup.select_one('[data-iommi-incremental-load-more]')['class']
    assert 'button' in soup.select_one('[data-iommi-incremental-retry]')['class']


def test_incremental_paginator_html():
    table = _incremental_table().bind(request=req('get'))
    assert table.paginator.__html__() == (
        '<div class="iommi-incremental-paginator" data-iommi-incremental-paginator'
        ' data-iommi-unsaved-warning="Discard unsaved table edits?">\n'
        '<div class="iommi-incremental-pagination"\n'
        '     data-iommi-incremental="load_more"\n'
        '     data-iommi-incremental-endpoint="/incremental_page"\n'
        '     data-iommi-page-parameter="page"\n'
        '     data-iommi-start-page="1"\n'
        '     data-iommi-next-cursor="2">\n'
        '    <button class="iommi-incremental-load-more" data-iommi-incremental-load-more type="button">Load more</button>\n'
        '    <button class="iommi-incremental-retry" data-iommi-incremental-retry hidden type="button">Retry</button>\n'
        '    <div class="iommi-incremental-sentinel" data-iommi-incremental-sentinel aria-hidden="true"'
        ' style="min-height: 1px;"></div>\n'
        '    <span class="iommi-incremental-status" data-iommi-incremental-status role="status" aria-live="polite"\n'
        '          data-iommi-loading-text="Loading…"\n'
        '          data-iommi-error-text="Loading failed. Please retry."></span>\n'
        '</div>\n'
        '</div>'
    )

    last_page = _incremental_table().bind(request=req('get', page='3'))
    assert last_page.paginator.__html__() == (
        '<div class="iommi-incremental-paginator" data-iommi-incremental-paginator'
        ' data-iommi-unsaved-warning="Discard unsaved table edits?"></div>'
    )

    single_page_with_links = _incremental_table(rows=[Struct(pk=1, value=1)], parts__page__show_page_links=True).bind(
        request=req('get')
    )
    assert single_page_with_links.paginator.__html__() == (
        '<div class="iommi-incremental-paginator" data-iommi-incremental-paginator'
        ' data-iommi-unsaved-warning="Discard unsaved table edits?"></div>'
    )


@pytest.mark.django_db
@pytest.mark.parametrize('referer, expected_location', [(None, '/'), ('/the/referrer/?x=1', '/the/referrer/?x=1')])
def test_bulk_edit_skips_empty_fields_and_fields_without_attr(referer, expected_location):
    foos = [TFoo.objects.create(a=i, b='') for i in range(1, 3)]
    calls = []

    def post_bulk_edit(pks, updates, **_):
        calls.append((sorted(pks), updates))

    request = req('post', _all_pks_='1', nothing='x', **{'bulk/a': '', 'bulk/b': 'changed', '-bulk/submit': ''})
    if referer is not None:
        request.META['HTTP_REFERER'] = referer

    table = Table(
        auto__model=TFoo,
        columns__a__bulk__include=True,
        columns__b__bulk__include=True,
        bulk__fields__nothing=Field(attr=None, after=0),
        post_bulk_edit=post_bulk_edit,
    ).bind(request=request)
    assert list(table.bulk.fields.keys())[:3] == ['nothing', 'a', 'b']
    assert table.bulk.fields.nothing.value == 'x'

    response = table.render_to_response()
    assert response.status_code == 302
    assert response['Location'] == expected_location
    assert calls == [([x.pk for x in foos], dict(b='changed'))]
    assert [(x.a, x.b) for x in TFoo.objects.order_by('pk')] == [(1, 'changed'), (2, 'changed')]


@pytest.mark.django_db
def test_bulk_delete_confirmation_page():
    foos = [TFoo.objects.create(a=i, b='x') for i in range(1, 3)]
    table = Table(auto__model=TFoo, bulk__actions__delete__include=True).refine_done()

    response = table.bind(request=req('post', _all_pks_='1', **{'-delete': ''})).render_to_response()
    soup = BeautifulSoup(response.content.decode(), 'html.parser')
    assert soup.find('h1').text == 'Are you sure you want to delete these 2 items?'
    assert [(x['name'], x.has_attr('checked')) for x in soup.select('input.checkbox')] == [
        (f'pk_{x.pk}', True) for x in foos
    ]
    assert soup.find('input', {'name': 'select'}).parent['style'] == 'display: none'
    assert (
        str(soup.find('input', {'name': 'confirmed'}))
        == '<input id="id_confirmed" name="confirmed" type="hidden" value="confirmed"/>'
    )
    assert [str(x) for x in soup.find_all('button')] == [
        '<button accesskey="s" name="-delete">Yes, delete all!</button>'
    ]
    assert TFoo.objects.count() == 2


@pytest.mark.django_db
@pytest.mark.parametrize('referer, expected_location', [(None, '/'), ('/the/referrer/?x=1', '/the/referrer/?x=1')])
def test_bulk_delete_confirmed_redirects_to_referer(referer, expected_location):
    TFoo.objects.create(a=1, b='x')
    request = req('post', _all_pks_='1', confirmed='confirmed', **{'-delete': ''})
    if referer is not None:
        request.META['HTTP_REFERER'] = referer

    response = Table(auto__model=TFoo, bulk__actions__delete__include=True).bind(request=request).render_to_response()
    assert response.status_code == 302
    assert response['Location'] == expected_location
    assert TFoo.objects.count() == 0


def test_table_auto_and_explicit_model_is_an_error():
    with pytest.raises(AssertionError) as e:
        Table(auto__model=TFoo, model=TFoo).refine_done()

    assert str(e.value) == (
        "You can't use the auto feature and explicitly pass model. "
        "Either pass auto__model, or we will set the model for you from auto__rows"
    )


@pytest.mark.django_db
def test_table_auto_exclude_and_default_included():
    assert list(Table(auto__model=TFoo, auto__exclude=['b']).bind(request=req('get')).columns.keys()) == ['a']

    table = Table(auto__model=TFoo, auto__default_included=False, columns__b__include=True).bind(request=req('get'))
    assert list(table.columns.keys()) == ['b']


@pytest.mark.django_db
def test_bulk_all_pks_field():
    TFoo.objects.create(a=1, b='x')
    table = Table(auto__model=TFoo, columns__a__bulk__include=True).bind(request=req('get'))
    soup = BeautifulSoup(table.__html__(), 'html.parser')
    assert (
        str(soup.find('input', {'name': '_all_pks_'}))
        == '<input class="all_pks" id="id__all_pks_" name="_all_pks_" type="hidden" value="0"/>'
    )


@pytest.mark.django_db
def test_bulk_field_from_column_uses_column_attr_and_display_name():
    table = Table(
        auto__model=TFoo,
        columns__foo=Column(attr='b', display_name='Foo bar', bulk__include=True),
    ).bind(request=req('get'))
    assert table.bulk.fields.foo.attr == 'b'
    assert table.bulk.fields.foo.display_name == 'Foo bar'


def test_table_parts_from_dict():
    table = Table(rows=[], columns__a=Column(), parts__extra__children__text='hello from a part').bind(
        request=req('get')
    )
    assert isinstance(table.parts.extra, Fragment)
    assert table.parts.extra.__html__() == 'hello from a part'


@pytest.mark.django_db
def test_nested_relation_columns_are_fetched_together_with_the_rows():
    from tests.models import FieldFromModelOneToOneTest

    table = Table(
        rows=Track.objects.all(),
        # a column with an attr that isn't a model field doesn't stop the following columns
        columns__not_a_field=Column(attr='not_a_field__x', cell__value=lambda **_: 'x', sortable=False),
        columns__artist_name=Column(attr='album__artist__name'),
    ).bind(request=req('get'))
    assert table.sorted_and_filtered_rows._prefetch_related_lookups == ('album__artist',)
    assert table.sorted_and_filtered_rows.query.select_related is False

    table = Table(
        rows=FieldFromModelOneToOneTest.objects.all(),
        columns__foo=Column(attr='foo_one_to_one__foo'),
    ).bind(request=req('get'))
    assert table.sorted_and_filtered_rows._prefetch_related_lookups == ()
    assert table.sorted_and_filtered_rows.query.select_related == {'foo_one_to_one': {}}


def test_nested_table_sort_parameter():
    page = Page(
        parts__t=Table(rows=[Struct(value=i) for i in [2, 3, 1]], columns__value=Column()),
    ).bind(request=req('get', **{'t/order': '-value'}))
    assert [x.value for x in page.parts.t.sorted_rows] == [3, 2, 1]


@pytest.mark.django_db
def test_sorting_does_not_add_pk_after_descending_pk():
    table = Table(auto__model=TFoo, rows=TFoo.objects.order_by('a', '-pk')).bind(request=req('get'))
    assert table.sorted_rows.query.order_by == ('a', '-pk')


def test_incremental_pagination_marks_tbody():
    table = _incremental_table().bind(request=req('get'))
    tbody = BeautifulSoup(table.__html__(), 'html.parser').select_one('tbody')
    assert tbody.has_attr('data-iommi-incremental-items')


@pytest.mark.django_db
def test_csv_last_modified_is_now_in_utc():
    from datetime import UTC, datetime
    from email.utils import parsedate_to_datetime

    TFoo.objects.create(a=1, b='x')
    table = Table(
        auto__model=TFoo,
        columns__a__extra_evaluated__report_name='a',
        extra_evaluated__report_name='foo',
    ).bind(request=req('get', **{'/csv': ''}))
    response = table.render_to_response()
    last_modified = parsedate_to_datetime(response['Last-Modified'])
    assert abs((datetime.now(UTC) - last_modified).total_seconds()) < 60


def test_preprocess_row_must_return_the_row():
    table = Table(rows=[Struct(value=1)], columns__value=Column(), preprocess_row=lambda row, **_: None).bind(
        request=req('get')
    )
    with pytest.raises(AssertionError) as e:
        table.__html__()

    assert str(e.value) == 'preprocess_row must return the row'


def test_row_layout_only_for_div_tables():
    from iommi.panel import Panel

    with pytest.raises(AssertionError) as e:
        Table(rows=[], columns__value=Column(), row__layout=Panel.div(dict(value=Panel.cell()))).refine_done()

    assert str(e.value) == 'row.layout can be used only for Table.div()'


def test_row_layout_and_template_cannot_be_combined():
    from iommi.panel import Panel

    table = Table.div(
        rows=[Struct(value=1)],
        columns__value=Column(),
        row__layout=Panel.div(dict(value=Panel.cell())),
        row__template=Template('x'),
    ).bind(request=req('get'))
    with pytest.raises(AssertionError) as e:
        table.__html__()

    assert str(e.value) == 'row.layout cannot be used together with row.template'


def test_row_layout_must_have_all_columns():
    from iommi.panel import Panel

    table = Table.div(
        rows=[Struct(a=1, b=2, c=3)],
        columns__a=Column(),
        columns__b=Column(),
        columns__c=Column(),
        row__layout=Panel.div(dict(a=Panel.cell())),
    ).bind(request=req('get'))
    from django.core.exceptions import ImproperlyConfigured

    with pytest.raises(ImproperlyConfigured) as e:
        table.__html__()

    assert str(e.value) == (
        'Some columns are missing in Table.row.layout as Panel.cell. '
        'Either add them or exclude them.\n'
        'Missing columns:\n'
        'b,\n'
        'c'
    )


@pytest.mark.django_db
def test_bulk_delete_button():
    TFoo.objects.create(a=1, b='x')
    table = Table(auto__model=TFoo, bulk__actions__delete__include=True).bind(request=req('get'))
    delete = table.bulk.actions.delete
    assert delete.iommi_shortcut_stack == ['delete', 'submit', 'button']
    assert [str(x) for x in BeautifulSoup(table.__html__(), 'html.parser').find_all('button')] == [
        '<button accesskey="s" name="-delete">Bulk delete</button>'
    ]


def test_builtin_bulk_actions_require_a_queryset():
    with pytest.raises(AssertionError) as e:
        Table(
            rows=[Struct(a=1)],
            columns__a=Column(bulk__include=True),
            bulk__actions__foo=Action.button(),
        ).refine_done()

    assert str(e.value) == 'The builtin bulk actions only work on querysets.'
