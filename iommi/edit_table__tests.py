import html
import json
import tempfile
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models.fields.files import FieldFile
from django.test import override_settings

from docs.models import (
    Album,
    Artist,
    FavoriteArtist,
)
from iommi.declarative.namespace import Namespace
from iommi.edit_table import (
    EditColumn,
    EditTable,
)
from iommi.form import (
    Field,
    Form,
    save_nested_forms,
)
from iommi.struct import Struct
from iommi.table import (
    Column,
    PaginatorTrigger,
)
from tests.helpers import (
    do_post,
    req,
    verify_html,
    verify_part_html,
    verify_table_html,
)
from tests.models import (
    AttachmentModel,
    OrderedItem,
    OrderedItemTranslation,
    TBar,
    TBaz,
    TFoo,
)


def test_no_longer_experimental():
    with pytest.raises(
        Exception,
        match='EditTable/EditColumn has moved out of iommi.experimental. '
        'Update imports and remove the .experimental part.',
    ):
        # noinspection PyUnresolvedReferences
        import iommi.experimental.edit_table  # noqa


def test_edit_table_rendering():
    edit_table = EditTable(
        sortable=False,
        columns=dict(
            editable_thing=EditColumn(
                field=Namespace(call_target=Field),
            ),
            readonly_thing=EditColumn(),
        ),
        rows=[
            Struct(pk=1, editable_thing='foo', readonly_thing='bar'),
            Struct(pk=2, editable_thing='baz', readonly_thing='buzz'),
        ],
    )
    verify_table_html(
        table=edit_table.bind(request=req('get')),
        find__method='post',
        # language=html
        expected_html="""
            <form action="" enctype="multipart/form-data" method="post">
                <div class="iommi-table-plus-paginator">
                    <table class="table" data-new-row-endpoint="/new_row" data-next-virtual-pk="-1">
                        <thead>
                            <tr>
                                <th class="first_column subheader"> Editable thing </th>
                                <th class="first_column subheader"> Readonly thing </th>
                            </tr>
                        </thead>
                        <tbody data-iommi-is-tbody>
                            <tr data-iommi-edit-table-row data-pk="1">
                                <td> <div><input id="id_editable_thing__1" name="editable_thing/1" type="text" value="foo"/></div> </td>
                                <td> bar </td>
                            </tr>
                            <tr data-iommi-edit-table-row data-pk="2">
                                <td> <div><input id="id_editable_thing__2" name="editable_thing/2" type="text" value="baz"/></div> </td>
                                <td> buzz </td>
                            </tr>
                        </tbody>
                    </table>
                </div>
                <div class="links">
                    <button accesskey="s" name="-save"> Save </button>
                    <button data-iommi-edit-table-add-row-button="" data-iommi-id-of-table="" type="button"> Add row </button>
                </div>
            </form>
        """,
    )


def test_edit_table_class_limits_page_size():
    table = EditTable(
        rows=[Struct(pk=1, value='x')],
        columns__value=EditColumn(),
        page_size=500,
    ).bind(request=req('get', page_size=600))

    assert table.paginator.page_size == 200


@pytest.mark.django_db
def test_edit_table_nested():
    form = Form(
        fields__edit_table=EditTable(
            sortable=False,
            columns=dict(
                editable_thing=EditColumn(
                    field=Namespace(call_target=Field),
                ),
                readonly_thing=EditColumn(),
            ),
            rows=[
                Struct(pk=1, editable_thing='foo', readonly_thing='bar'),
                Struct(pk=2, editable_thing='baz', readonly_thing='buzz'),
            ],
        ),
    )

    html = form.bind(request=req('get')).__html__()
    assert html.count('<form') == 1


@pytest.mark.django_db
def test_edit_table_post():
    rows = [
        Struct(
            pk=1,
            editable_thing='foo',
            readonly_thing='bar',
            save=lambda **_: None,
        ),
        Struct(
            pk=2,
            editable_thing='baz',
            readonly_thing='buzz',
            save=lambda **_: None,
        ),
    ]

    post_save_was_called = False

    def post_save(**_):
        nonlocal post_save_was_called
        post_save_was_called = True

    edit_table = EditTable(
        columns=dict(
            editable_thing=EditColumn(
                field=Namespace(
                    call_target=Field,
                    is_valid=lambda parsed_data, **_: (parsed_data != 'invalid', 'error-string'),
                ),
            ),
            readonly_thing=EditColumn(),
        ),
        rows=rows,
        extra__post_save=post_save,
    )

    # Check validation errors
    bound = edit_table.bind(
        request=req(
            'POST',
            **{
                'editable_thing/1': 'invalid',
                'editable_thing/2': 'fusk',
                '-save': '',
            },
        )
    )
    response = bound.render_to_response()
    assert response.status_code == 200
    assert 'error-string' in response.content.decode()

    # No rows should be modified
    assert rows[0].editable_thing == 'foo'
    assert rows[1].editable_thing == 'baz'

    # Now edit for real
    bound = edit_table.bind(
        request=req(
            'POST',
            **{
                'editable_thing/1': 'fisk',
                'editable_thing/2': 'fusk',
                '-save': '',
            },
        )
    )
    response = bound.render_to_response()
    assert response.status_code == 302

    assert rows[0].editable_thing == 'fisk'
    assert rows[1].editable_thing == 'fusk'

    assert post_save_was_called


@pytest.mark.django_db
def test_incremental_edit_table_saves_loaded_rows_and_rejects_unloaded_ids():
    rows = [TFoo.objects.create(a=i, b='x') for i in range(1, 6)]

    def make_table():
        return EditTable(
            auto__model=TFoo,
            columns__a__field__include=True,
            page_size=2,
            parts__page__trigger=PaginatorTrigger.LOAD_MORE,
            parts__page__show_page_links=False,
        )

    first = make_table().bind(request=req('get'))
    assert str(first).count('name="columns/a/') == 2
    second = make_table().bind(request=req('get', **{'/incremental_page': '2'})).render_to_response()
    second_data = json.loads(second.content)
    assert f'name="columns/a/{rows[2].pk}"' in second_data['html']
    assert f'name="columns/a/{rows[3].pk}"' in second_data['html']
    token = BeautifulSoup(second_data['paginator_html'], 'html.parser').find('input', {'name': 'incremental_pages'})['value']
    tampered = make_table().bind(request=req('POST', **{
        'incremental_pages': token + 'x',
        f'columns/a/{rows[4].pk}': '99',
        '-save': '',
    })).render_to_response()
    assert tampered.status_code == 400

    invalid = make_table().bind(request=req('POST', **{
        'incremental_pages': token,
        f'columns/a/{rows[0].pk}': '11',
        f'columns/a/{rows[1].pk}': '12',
        f'columns/a/{rows[2].pk}': 'not a number',
        f'columns/a/{rows[3].pk}': '14',
        f'columns/a/{rows[4].pk}': '99',
        '-save': '',
    })).render_to_response()
    assert invalid.status_code == 200
    assert f'name="columns/a/{rows[2].pk}"' in invalid.content.decode()
    assert 'not a number' in invalid.content.decode()
    assert TFoo.objects.get(pk=rows[0].pk).a == 1
    retry_token = BeautifulSoup(invalid.content, 'html.parser').find('input', {'name': 'incremental_pages'})['value']

    valid = make_table().bind(request=req('POST', **{
        'incremental_pages': retry_token,
        f'columns/a/{rows[0].pk}': '11',
        f'columns/a/{rows[1].pk}': '12',
        f'columns/a/{rows[2].pk}': '13',
        f'columns/a/{rows[3].pk}': '14',
        f'columns/a/{rows[4].pk}': '99',
        '-save': '',
    })).render_to_response()
    assert valid.status_code == 302
    assert list(TFoo.objects.order_by('pk').values_list('a', flat=True)) == [11, 12, 13, 14, 5]


@pytest.mark.django_db
@pytest.mark.parametrize('trigger', [None, *list(PaginatorTrigger)])
def test_edit_table_delete_mapped_related_rows_is_page_limited(trigger):
    visible_item = OrderedItem.objects.create(sort_order=1)
    visible = OrderedItemTranslation.objects.create(item=visible_item, title='visible')
    visible_second = OrderedItemTranslation.objects.create(
        item=OrderedItem.objects.create(sort_order=2), title='visible 2'
    )
    other_language = OrderedItemTranslation.objects.create(item=visible_item, title='other language')
    non_visible_item = OrderedItem.objects.create(sort_order=3)
    non_visible = OrderedItemTranslation.objects.create(item=non_visible_item, title='non-visible')

    class MappedEditTable(EditTable):
        def get_delete_queryset(self, prefix='pk_'):
            source = super().get_delete_queryset(prefix=prefix)
            return OrderedItem.objects.filter(pk__in=source.values_list('item_id', flat=True))

    def make_table():
        return MappedEditTable(
            auto__model=OrderedItemTranslation,
            auto__include=['title', 'item__sort_order'],
            columns__title__field__include=True,
            columns__item_sort_order__field__include=True,
            columns__delete=EditColumn.delete(),
            page_size=2,
            parts__page__trigger=trigger,
            parts__page__show_page_links=False,
        )

    initial = make_table().bind(request=req('get'))
    token_input = BeautifulSoup(str(initial), 'html.parser').find('input', {'name': 'incremental_pages'})
    post_data = {
        f'pk_delete_{visible.pk}': '',
        f'pk_delete_{non_visible.pk}': '',
        f'columns/title/{visible.pk}': visible.title,
        f'columns/item_sort_order/{visible.pk}': str(visible_item.sort_order),
        f'columns/title/{visible_second.pk}': visible_second.title,
        f'columns/item_sort_order/{visible_second.pk}': str(visible_second.item.sort_order),
        '-save': '',
    }
    if token_input is not None:
        post_data['incremental_pages'] = token_input['value']
    response = make_table().bind(request=req('POST', **post_data)).render_to_response()

    assert response.status_code == 302
    assert not OrderedItem.objects.filter(pk=visible_item.pk).exists()
    assert not OrderedItemTranslation.objects.filter(pk__in=[visible.pk, other_language.pk]).exists()
    assert OrderedItem.objects.filter(pk=non_visible_item.pk).exists()
    assert OrderedItemTranslation.objects.filter(pk=non_visible.pk).exists()


@pytest.mark.django_db
def test_edit_table_related_objects():
    baz = TBaz.objects.create()
    foo = TFoo.objects.create(a=1)
    baz.foo.set([foo, TFoo.objects.create(a=2)])

    edit_table = EditTable(
        rows=TBaz.objects.all(),
        columns__foo=EditColumn(
            field=dict(
                call_target=Field.many_to_many,
                model_field=TBaz.foo.field,
            )
        ),
    )

    bound = edit_table.bind(
        request=req(
            'POST',
            **{
                f'columns/foo/{baz.pk}': str(foo.pk),
                '-save': '',
            },
        )
    )
    response = bound.render_to_response()
    assert response.status_code == 302
    assert list(baz.foo.all()) == [foo]


def test_edit_table_definition():
    class MyEditTable(EditTable):
        foo = EditColumn(field=None)
        bar = EditColumn(field=Field())
        baz = EditColumn(field=dict(call_target=Field))
        vanilla = Column()

    my_edit_table = MyEditTable(
        columns=dict(
            bing=EditColumn(field=None),
            bang=EditColumn(field=Field()),
            bong=EditColumn(field=dict(call_target=Field)),
        )
    ).bind()

    assert list(my_edit_table.columns) == [
        'foo',
        'bar',
        'baz',
        'vanilla',
        'bing',
        'bang',
        'bong',
    ]

    assert set(my_edit_table.edit_form.fields) == {
        'bar',
        'baz',
        'bang',
        'bong',
    }


def test_edit_table_from_model():
    table = EditTable(
        auto__model=TFoo,
        columns__a__field__include=True,
        columns__b__field__include=False,
    )
    assert list(table.bind().edit_form.fields) == ['a']


def test_edit_table_from_model_implicit_exclude():
    table = EditTable(
        auto__model=TFoo,
        columns__a__field__include=True,
    )
    assert list(table.bind().edit_form.fields) == ['a']


@pytest.mark.django_db
def test_edit_table_auto_rows():
    table = EditTable(
        auto__rows=TFoo.objects.all(),
        columns__a__field__include=True,
    )
    assert list(table.bind().edit_form.fields) == ['a']


@pytest.mark.django_db
def test_edit_table_post_create():
    foo_pk = TFoo.objects.create(a=1, b='asd').pk
    edit_table = EditTable(auto__model=TBar).refine_done()

    # language=html
    verify_html(
        actual_html=json.loads(
            edit_table.bind(request=req('get', **{'/new_row': ''})).render_to_response().content
        )['html'],
        # language=html
        expected_html='''
            <tr data-iommi-edit-table-row data-pk="#sentinel#">
                <td>
                    <div style="min-width: 200px"><select class="select2_enhance" id="id_columns__foo__#sentinel#" name="columns/foo/#sentinel#" data-placeholder="" data-choices-endpoint="/create_form/foo/choices"></select></div>
                </td>
                <td>
                    <div><input id="id_columns__c__#sentinel#" name="columns/c/#sentinel#" type="checkbox"></div>
                </td>
            </tr>
        ''',
    )

    assert not TBar.objects.exists()

    edit_table = edit_table.bind(
        request=req(
            'POST',
            **{
                'columns/foo/-1': f'{foo_pk}',
                'columns/c/-1': 'true',
                '-save': '',
            },
        )
    )
    assert not edit_table.get_errors()
    response = edit_table.render_to_response()
    assert response.status_code == 302

    obj = TBar.objects.get()
    assert obj.pk >= 0
    assert obj.foo.pk == foo_pk
    assert obj.c is True


@pytest.mark.django_db
@pytest.mark.parametrize('empty', [False, True])
def test_edit_table_new_reorderable_row_uses_max_sort_order(fav_artists, empty):
    FavoriteArtist.objects.create(
        user=fav_artists[0].user,
        artist=Artist.objects.create(name='Beyond the Realms of Death'),
        comment='later page',
        sort_order=20,
    )
    edit_table = EditTable(
        auto__model=FavoriteArtist,
        rows=FavoriteArtist.objects.none() if empty else FavoriteArtist.objects.all(),
        auto__include=['artist__name', 'comment', 'sort_order'],
        columns__comment__field__include=True,
        reorderable=True,
        page_size=1,
        sortable=False,
    ).refine_done()

    response = edit_table.bind(request=req('get', **{'/new_row': ''})).render_to_response()
    new_row = BeautifulSoup(json.loads(response.content)['html'], 'html.parser')

    assert new_row.select_one('[data-reordering-value]')['value'] == ('0' if empty else '21')


@pytest.mark.django_db
@pytest.mark.parametrize('empty', [False, True])
@pytest.mark.parametrize('renamed', [False, True])
def test_edit_table_new_row_with_related_sort_order(empty, renamed):
    for sort_order in [2, 20]:
        OrderedItemTranslation.objects.create(item=OrderedItem.objects.create(sort_order=sort_order))
    # An item outside the table's queryset must not affect the new row's value.
    OrderedItem.objects.create(sort_order=99)
    rows = OrderedItemTranslation.objects.all()
    if empty:
        rows = rows.none()
    column_name = 'position' if renamed else 'item_sort_order'
    columns = {}
    if renamed:
        columns[column_name] = EditColumn.from_model(
            model=OrderedItemTranslation,
            model_field_name='item__sort_order',
        )
    edit_table = EditTable(
        auto__model=OrderedItemTranslation,
        rows=rows,
        auto__include=['title'] if renamed else ['title', 'item__sort_order'],
        columns=columns,
        page_size=1,
        sortable=False,
    ).bind(request=req('get', **{'/new_row': ''}))

    assert edit_table.reorderable
    assert edit_table.columns[column_name].model_field_name == 'sort_order'
    assert edit_table.columns[column_name].attr == 'item__sort_order'
    response = edit_table.render_to_response()
    new_row = BeautifulSoup(json.loads(response.content)['html'], 'html.parser')

    ordering_input = new_row.select_one('[data-reordering-value]')
    assert ordering_input['name'] == f'columns/{column_name}/#sentinel#'
    assert ordering_input['value'] == ('0' if empty else '21')
    assert OrderedItem.objects.count() == 3
    assert OrderedItemTranslation.objects.count() == 2


@pytest.mark.django_db
def test_edit_table_saves_related_sort_order():
    translations = [
        OrderedItemTranslation.objects.create(item=OrderedItem.objects.create(sort_order=sort_order))
        for sort_order in [2, 20]
    ]
    edit_table = EditTable(
        auto__model=OrderedItemTranslation,
        auto__include=['item__sort_order'],
        sortable=False,
    )
    rendered = BeautifulSoup(edit_table.bind(request=req('get')).__html__(), 'html.parser')
    assert [field['value'] for field in rendered.select('[data-reordering-value]')] == ['2', '20']

    response = edit_table.bind(request=req('post', **{
        f'columns/item_sort_order/{translations[0].pk}': '1',
        f'columns/item_sort_order/{translations[1].pk}': '0',
        '-save': '',
    })).render_to_response()

    assert response.status_code == 302
    assert list(OrderedItem.objects.order_by('pk').values_list('sort_order', flat=True)) == [1, 0]


@pytest.mark.django_db
def test_edit_table_paginated_reorderable_add_row_shifts_subsequent_rows():
    from django.contrib.auth.models import User

    user = User.objects.create(username='alice')
    other_user = User.objects.create(username='bob')
    artists = [Artist.objects.create(name=f'Artist {i}') for i in range(1, 14)]
    favs = [
        FavoriteArtist.objects.create(
            user=user,
            artist=artists[i - 1],
            comment=f'row {i}',
            sort_order=i,
        )
        for i in range(1, 13)
    ]
    other_fav = FavoriteArtist.objects.create(
        user=other_user,
        artist=artists[0],
        comment='other user',
        sort_order=7,
    )

    edit_table = EditTable(
        auto__model=FavoriteArtist,
        rows=FavoriteArtist.objects.filter(user=user),
        auto__include=['artist', 'comment', 'sort_order'],
        columns__artist__field__include=True,
        columns__comment__field__include=True,
        create_form__extra__new_instance=lambda **_: FavoriteArtist(user=user),
        page_size=3,
        sortable=False,
    )

    # Page 2 has rows 4, 5, 6 (sort_order 4, 5, 6). Add a new row at the end of page 2 (sort_order=7).
    response = edit_table.bind(
        request=req(
            'post',
            url='/?page=2',
            **{
                f'columns/artist/{favs[3].pk}': str(favs[3].artist.pk),
                f'columns/comment/{favs[3].pk}': 'row 4',
                f'columns/sort_order/{favs[3].pk}': '4',
                f'columns/artist/{favs[4].pk}': str(favs[4].artist.pk),
                f'columns/comment/{favs[4].pk}': 'row 5',
                f'columns/sort_order/{favs[4].pk}': '5',
                f'columns/artist/{favs[5].pk}': str(favs[5].artist.pk),
                f'columns/comment/{favs[5].pk}': 'row 6',
                f'columns/sort_order/{favs[5].pk}': '6',
                'columns/artist/-1': str(artists[12].pk),
                'columns/comment/-1': 'new row',
                'columns/sort_order/-1': '7',
                '-save': '',
            },
        )
    ).render_to_response()

    assert response.status_code == 302
    ordered = list(
        FavoriteArtist.objects.filter(user=user).order_by('sort_order', 'pk').values_list('comment', 'sort_order')
    )
    assert ordered == [
        ('row 1', 1),
        ('row 2', 2),
        ('row 3', 3),
        ('row 4', 4),
        ('row 5', 5),
        ('row 6', 6),
        ('new row', 7),
        ('row 7', 8),
        ('row 8', 9),
        ('row 9', 10),
        ('row 10', 11),
        ('row 11', 12),
        ('row 12', 13),
    ]
    other_fav.refresh_from_db()
    assert other_fav.sort_order == 7


@pytest.mark.django_db
def test_edit_table_paginated_reorderable_multiple_new_rows_and_reordered():
    from django.contrib.auth.models import User

    user = User.objects.create(username='alice')
    artists = [Artist.objects.create(name=f'Artist {i}') for i in range(1, 15)]
    favs = [
        FavoriteArtist.objects.create(
            user=user,
            artist=artists[i - 1],
            comment=f'row {i}',
            sort_order=i,
        )
        for i in range(1, 13)
    ]

    edit_table = EditTable(
        auto__model=FavoriteArtist,
        rows=FavoriteArtist.objects.filter(user=user),
        auto__include=['artist', 'comment', 'sort_order'],
        columns__artist__field__include=True,
        columns__comment__field__include=True,
        create_form__extra__new_instance=lambda **_: FavoriteArtist(user=user),
        page_size=3,
        sortable=False,
    )

    # Page 2 has rows 4, 5, 6. Add 2 new rows and reorder them with existing rows on page 2:
    # new1 (4), row 4 (5), new2 (6), row 5 (7), row 6 (8).
    response = edit_table.bind(
        request=req(
            'post',
            url='/?page=2',
            **{
                'columns/artist/-1': str(artists[12].pk),
                'columns/comment/-1': 'new 1',
                'columns/sort_order/-1': '4',
                f'columns/artist/{favs[3].pk}': str(favs[3].artist.pk),
                f'columns/comment/{favs[3].pk}': 'row 4',
                f'columns/sort_order/{favs[3].pk}': '5',
                'columns/artist/-2': str(artists[13].pk),
                'columns/comment/-2': 'new 2',
                'columns/sort_order/-2': '6',
                f'columns/artist/{favs[4].pk}': str(favs[4].artist.pk),
                f'columns/comment/{favs[4].pk}': 'row 5',
                f'columns/sort_order/{favs[4].pk}': '7',
                f'columns/artist/{favs[5].pk}': str(favs[5].artist.pk),
                f'columns/comment/{favs[5].pk}': 'row 6',
                f'columns/sort_order/{favs[5].pk}': '8',
                '-save': '',
            },
        )
    ).render_to_response()

    assert response.status_code == 302
    ordered = list(
        FavoriteArtist.objects.filter(user=user).order_by('sort_order', 'pk').values_list('comment', 'sort_order')
    )
    assert ordered == [
        ('row 1', 1),
        ('row 2', 2),
        ('row 3', 3),
        ('new 1', 4),
        ('row 4', 5),
        ('new 2', 6),
        ('row 5', 7),
        ('row 6', 8),
        ('row 7', 9),
        ('row 8', 10),
        ('row 9', 11),
        ('row 10', 12),
        ('row 11', 13),
        ('row 12', 14),
    ]


@pytest.mark.django_db
def test_edit_table_paginated_reorderable_gap_and_last_page():
    # Page 1: [1, 2], Page 2: [3, 4], Page 3: [6, 7] (gap at 5)
    items = [OrderedItem.objects.create(sort_order=s) for s in [1, 2, 3, 4, 6, 7]]
    edit_table = EditTable(
        auto__model=OrderedItem,
        auto__include=['sort_order'],
        page_size=2,
        sortable=False,
    )

    # Adding 2 rows on page 2 (5, 6) collides only at 6 -> page 3 shifts by +1 (to 7, 8).
    response = edit_table.bind(
        request=req(
            'post',
            url='/?page=2',
            **{
                f'columns/sort_order/{items[2].pk}': '3',
                f'columns/sort_order/{items[3].pk}': '4',
                'columns/sort_order/-1': '5',
                'columns/sort_order/-2': '6',
                '-save': '',
            },
        )
    ).render_to_response()

    assert response.status_code == 302
    assert list(OrderedItem.objects.order_by('sort_order', 'pk').values_list('sort_order', flat=True)) == [
        1,
        2,
        3,
        4,
        5,
        6,
        7,
        8,
    ]
    items[4].refresh_from_db()
    items[5].refresh_from_db()
    assert [items[4].sort_order, items[5].sort_order] == [7, 8]


@pytest.mark.django_db
def test_edit_table_paginated_reorderable_delete_and_add_row():
    items = [OrderedItem.objects.create(sort_order=s) for s in [1, 2, 3, 4, 5, 6]]
    edit_table = EditTable(
        auto__model=OrderedItem,
        auto__include=['sort_order'],
        columns__delete=EditColumn.delete(),
        page_size=2,
        sortable=False,
    )

    # Page 2 has items[2] (3) and items[3] (4). Delete items[2] and add a new row at 5.
    response = edit_table.bind(
        request=req(
            'post',
            url='/?page=2',
            **{
                f'pk_delete_{items[2].pk}': '',
                f'columns/sort_order/{items[2].pk}': '3',
                f'columns/sort_order/{items[3].pk}': '4',
                'columns/sort_order/-1': '5',
                '-save': '',
            },
        )
    ).render_to_response()

    assert response.status_code == 302
    assert list(OrderedItem.objects.order_by('sort_order', 'pk').values_list('sort_order', flat=True)) == [
        1,
        2,
        4,
        5,
        6,
        7,
    ]


@pytest.mark.django_db
def test_edit_table_paginated_reorderable_related_sort_order_shifts_subsequent_rows():
    translations = [
        OrderedItemTranslation.objects.create(
            item=OrderedItem.objects.create(sort_order=s),
            title=f'row {s}',
        )
        for s in range(1, 7)
    ]
    outside_item = OrderedItem.objects.create(sort_order=5)

    edit_table = EditTable(
        auto__model=OrderedItemTranslation,
        auto__include=['title', 'item__sort_order'],
        columns__title__field__include=True,
        page_size=2,
        sortable=False,
    )

    # Page 2 has translations[2] (3) and translations[3] (4).
    # Updating translations[3] to 5 collides with page 3 (5, 6), shifting page 3 to (6, 7).
    response = edit_table.bind(
        request=req(
            'post',
            url='/?page=2',
            **{
                f'columns/title/{translations[2].pk}': 'row 3',
                f'columns/item_sort_order/{translations[2].pk}': '4',
                f'columns/title/{translations[3].pk}': 'row 4',
                f'columns/item_sort_order/{translations[3].pk}': '5',
                '-save': '',
            },
        )
    ).render_to_response()

    assert response.status_code == 302
    assert list(
        OrderedItemTranslation.objects.order_by('item__sort_order', 'pk').values_list('title', 'item__sort_order')
    ) == [
        ('row 1', 1),
        ('row 2', 2),
        ('row 3', 4),
        ('row 4', 5),
        ('row 5', 6),
        ('row 6', 7),
    ]
    outside_item.refresh_from_db()
    assert outside_item.sort_order == 5


@pytest.mark.django_db
def test_edit_table_new_row_delete_checkbox_uses_sentinel_pk():
    edit_table = EditTable(
        auto__model=TFoo,
        columns__a__field__include=True,
        columns__delete=EditColumn.delete(),
    ).refine_done()

    html = json.loads(
        edit_table.bind(request=req('get', **{'/new_row': ''})).render_to_response().content
    )['html']

    assert 'name="pk_delete_#sentinel#"' in html
    assert 'id="id_pk_delete_#sentinel#"' in html
    assert 'for="id_pk_delete_#sentinel#"' in html
    assert 'pk_delete_0' not in html


@pytest.mark.django_db
def test_edit_table_post_create_hardcoded():
    foo = TFoo.objects.create(a=1, b='asd')
    edit_table = EditTable(
        auto__model=TFoo,
        columns__a__field__include=True,
        columns__b=EditColumn.hardcoded(field__parsed_data=lambda **_: 'hardcoded'),
    ).refine_done()
    assert edit_table.bind().edit_actions.save.iommi_path == 'save'

    edit_table = edit_table.bind(
        request=req(
            'POST',
            **{
                # edit
                f'columns/a/{foo.pk}': '2',
                f'columns/b/{foo.pk}': 'hardcoded column should be ignored',
                # create
                'columns/a/-2': '4',
                'columns/b/-2': 'hardcoded column should be ignored',
                'columns/a/-1': '3',
                'columns/b/-1': 'hardcoded column should be ignored',
                '-save': '',
            },
        )
    )
    assert not edit_table.get_errors()
    response = edit_table.render_to_response()
    assert response.status_code == 302

    assert [dict(a=x.a, b=x.b) for x in TFoo.objects.all().order_by('pk')] == [
        dict(a=2, b='asd'),
        dict(a=3, b='hardcoded'),
        dict(a=4, b='hardcoded'),
    ]


@pytest.mark.django_db
def test_edit_table_post_delete():
    tfoo = TFoo.objects.create(a=1, b='asd')
    edit_table = EditTable(auto__model=TFoo, columns__delete=EditColumn.delete()).refine_done()

    response = edit_table.bind(request=req('GET')).render_to_response()
    assert f'name="pk_delete_{tfoo.pk}"' in response.content.decode()

    response = edit_table.bind(
        request=req(
            'POST',
            **{
                f'pk_delete_{tfoo.pk}': '',
                '-save': '',
            },
        )
    ).render_to_response()
    assert response.status_code == 302

    assert TFoo.objects.all().count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize(
    'kwargs',
    [
        dict(),
        dict(columns__delete=EditColumn.delete(include=False)),
        dict(columns__delete=EditColumn.delete(include=lambda **_: False)),
        # A link to a delete view, which is not the delete of the table
        dict(columns__delete=Column.delete()),
    ],
)
def test_edit_table_post_delete_is_ignored_without_a_delete_column(kwargs):
    tfoo = TFoo.objects.create(a=1, b='asd')

    response = (
        EditTable(auto__model=TFoo, columns__a__field__include=True, **kwargs)
        .bind(
            request=req(
                'POST',
                **{
                    f'columns/a/{tfoo.pk}': '1',
                    f'pk_delete_{tfoo.pk}': '',
                    '_all_pks_': '1',
                    '-save': '',
                },
            )
        )
        .render_to_response()
    )
    assert response.status_code == 302

    assert TFoo.objects.filter(pk=tfoo.pk).exists()


@pytest.mark.django_db
@pytest.mark.parametrize('include', [False, lambda **_: False])
def test_edit_table_post_create_is_ignored_without_the_add_row_action(include):
    edit_table = EditTable(
        auto__model=TFoo,
        columns__a__field__include=True,
        columns__b__field__include=True,
        edit_actions__add_row__include=include,
    )

    response = edit_table.bind(
        request=req(
            'POST',
            **{
                'columns/a/-1': '1',
                'columns/b/-1': 'new',
                '-save': '',
            },
        )
    ).render_to_response()
    assert response.status_code == 302

    assert not TFoo.objects.exists()


@pytest.mark.django_db
def test_edit_table_without_create_form():
    tfoo = TFoo.objects.create(a=1, b='asd')

    def edit_table():
        return EditTable(auto__model=TFoo, columns__a__field__include=True, create_form=None)

    html = edit_table().bind(request=req('GET')).__html__()
    assert f'name="columns/a/{tfoo.pk}"' in html
    assert 'data-iommi-edit-table-add-row-button' not in html
    assert 'data-new-row-endpoint' not in html

    with pytest.raises(AssertionError, match="No bound value for 'new_row'"):
        edit_table().bind(request=req('GET', **{'/new_row': ''})).render_to_response()

    # Existing rows are saved, and a new row in what is posted is ignored
    response = edit_table().bind(
        request=req(
            'POST',
            **{
                f'columns/a/{tfoo.pk}': '2',
                'columns/a/-1': '3',
                '-save': '',
            },
        )
    ).render_to_response()
    assert response.status_code == 302
    assert list(TFoo.objects.values_list('a', flat=True)) == [2]

    response = edit_table().bind(request=req('POST', **{f'columns/a/{tfoo.pk}': 'x', '-save': ''})).render_to_response()
    assert response.status_code == 200
    assert 'Could not convert string to int: x' in response.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize('editable', [False, lambda **_: False])
def test_edit_table_post_is_ignored_for_a_non_editable_edit_form(editable):
    tfoo = TFoo.objects.create(a=1, b='asd')

    def edit_table():
        return EditTable(auto__model=TFoo, columns__a__field__include=True, edit_form__editable=editable)

    html = edit_table().bind(request=req('GET')).__html__()
    assert f'<input disabled id="id_columns__a__{tfoo.pk}" name="columns/a/{tfoo.pk}" type="text" value="1">' in html, html

    response = edit_table().bind(request=req('POST', **{f'columns/a/{tfoo.pk}': '2', '-save': ''})).render_to_response()
    assert response.status_code == 302

    assert TFoo.objects.get().a == 1


def test_edit_table_delete_checkbox_for_list_rows_uses_row_index():
    edit_table = EditTable(
        rows=[Struct(pk=10), Struct(pk=20)],
        columns__delete=EditColumn.delete(),
    )

    html = edit_table.bind(request=req('get')).__html__()

    assert 'name="pk_delete_0"' in html
    assert 'id="id_pk_delete_0"' in html
    assert 'name="pk_delete_1"' in html
    assert 'id="id_pk_delete_1"' in html


@pytest.mark.django_db
def test_edit_table_delete_new_row_and_existing_row():
    existing_foo = TFoo.objects.create(a=1, b='existing')
    another_foo = TFoo.objects.create(a=2, b='another')
    third__foo = TFoo.objects.create(a=3, b='third')

    edit_table = EditTable(
        auto__model=TFoo,
        columns__a__field__include=True,
        columns__b__field__include=True,
        columns__delete=EditColumn.delete(),
    ).refine_done()

    response = edit_table.bind(
        request=req(
            'POST',
            **{
                # First new row data (to be deleted)
                'columns/a/-1': '99',
                'columns/b/-1': 'new row to delete',
                'pk_delete_-1': '',

                # Second new row data (to be kept)
                'columns/a/-2': '88',
                'columns/b/-2': 'new row to keep',

                # Mark existing row for deletion
                f'pk_delete_{existing_foo.pk}': '',
                f'columns/a/{existing_foo.pk}': str(existing_foo.a),
                f'columns/b/{existing_foo.pk}': existing_foo.b,

                # Mark existing row for deletion, but pass some changes too
                f'pk_delete_{third__foo.pk}': '',
                f'columns/a/{third__foo.pk}': str(third__foo.a),
                f'columns/b/{third__foo.pk}': 'third but changed',

                # Data for the other existing row (unchanged)
                f'columns/a/{another_foo.pk}': str(another_foo.a),
                f'columns/b/{another_foo.pk}': another_foo.b,
                '-save': '',
            },
        )
    ).render_to_response()

    assert response.status_code == 302
    assert not TFoo.objects.filter(pk=existing_foo.pk).exists()
    assert TFoo.objects.filter(pk=another_foo.pk).exists()
    assert not TFoo.objects.filter(pk=third__foo.pk).exists()
    new_row = TFoo.objects.filter(a=88, b='new row to keep').first()
    assert new_row is not None
    assert not TFoo.objects.filter(a=99, b='new row to delete').exists()
    assert TFoo.objects.count() == 2


@pytest.mark.django_db
def test_edit_table_post_row_group(small_discography):
    edit_table = EditTable(
        auto__model=Album,
        columns__artist=dict(
            row_group__include=True,
            render_column=False,
        ),
        columns__year__field__include=True,
    )

    bound = edit_table.bind(
        request=req(
            'POST',
            **{
                f'columns/year/{small_discography[0].pk}': '5',
                f'columns/year/{small_discography[1].pk}': '7',
                '-save': '',
            },
        )
    )
    response = bound.render_to_response()
    assert not edit_table.get_errors()
    assert response.status_code == 302, response.content.decode()
    assert Album.objects.get(pk=small_discography[0].pk).year == 5
    assert Album.objects.get(pk=small_discography[1].pk).year == 7


@pytest.mark.django_db
def test_non_editable():
    TFoo(pk=123, a=1, b='asd').save()
    TFoo(pk=456, a=2, b='fgh').save()

    table = EditTable(
        auto__model=TFoo,
        columns__b__field=dict(
            include=True,
            editable=lambda instance, form, **_: instance and instance.pk == 123,
        ),
    )

    verify_table_html(
        table=table,
        find=dict(name='tbody'),
        # language=html
        expected_html='''
            <tbody data-iommi-is-tbody>
                <tr data-iommi-edit-table-row data-pk="123">
                    <td class="rj"> 1 </td>
                    <td> <div><input id="id_columns__b__123" name="columns/b/123" type="text" value="asd"/></div> </td>
                </tr>
                <tr data-iommi-edit-table-row data-pk="456">
                    <td class="rj"> 2 </td>
                    <td> <div><input disabled="" id="id_columns__b__456" name="columns/b/456" type="text" value="fgh"/></div> </td>
                </tr>
            </tbody>
        ''',
    )

    edit_table = table.bind(
        request=req(
            'POST',
            **{
                'columns/a/123': '30',
                'columns/a/456': '40',
                'columns/b/123': 'banana',
                'columns/b/456': 'orange',
                '-save': '',
            },
        )
    )
    assert not edit_table.get_errors()
    response = edit_table.render_to_response()
    assert response.status_code == 302
    assert TFoo.objects.get(pk=123).a == 1
    assert TFoo.objects.get(pk=456).a == 2
    assert TFoo.objects.get(pk=123).b == 'banana'
    assert TFoo.objects.get(pk=456).b == 'fgh'


@pytest.mark.django_db
def test_cells_bind_the_inputs_of_the_declared_field():
    TFoo(pk=123, a=1, b='asd').save()
    TFoo(pk=456, a=2, b='fgh').save()

    table = EditTable(
        auto__model=TFoo,
        columns__b__field=dict(
            include=True,
            editable=lambda instance, **_: instance and instance.pk == 123,
        ),
    ).bind(request=req('get'))
    table.__html__()

    field = table.edit_form.fields.b
    declared_field = field._declared
    # The last row isn't editable, so its cell bound the non editable input
    assert field.input._declared is declared_field.non_editable_input
    assert not declared_field.input._is_bound
    assert not declared_field.non_editable_input._is_bound


@pytest.mark.django_db
def test_non_rendered():
    TFoo(pk=321, a=1, b='asd').save()
    TFoo(pk=654, a=2, b='fgh').save()

    table = EditTable(
        auto__model=TFoo,
        columns__a__field=Field.non_rendered(
            initial=lambda instance, **_: 10 if instance and instance.pk == 321 else 20,
        ),
        columns__a__render_column=False,
        columns__b__field__include=True,
    )

    verify_table_html(
        table=table,
        find=dict(name='tbody'),
        # language=html
        expected_html='''
            <tbody data-iommi-is-tbody>
                <tr data-iommi-edit-table-row data-pk="321">
                    <td> <div><input id="id_columns__b__321" name="columns/b/321" type="text" value="asd"/></div> </td>
                </tr>
                <tr data-iommi-edit-table-row data-pk="654">
                    <td> <div><input id="id_columns__b__654" name="columns/b/654" type="text" value="fgh"/></div> </td>
                </tr>
            </tbody>
        ''',
    )

    edit_table = table.bind(
        request=req(
            'POST',
            **{
                'columns/a/321': '30',
                'columns/a/654': '40',
                'columns/b/321': 'banana',
                'columns/b/654': 'orange',
                '-save': '',
            },
        )
    )
    assert not edit_table.get_errors()
    edit_table.render_to_response()
    assert TFoo.objects.get(pk=321).a == 10
    assert TFoo.objects.get(pk=654).a == 20
    assert TFoo.objects.get(pk=321).b == 'banana'
    assert TFoo.objects.get(pk=654).b == 'orange'


@pytest.mark.django_db
def test_edit_table__auto__rows_1(small_discography):

    edit_table = EditTable(
        auto__rows=Album.objects.all(),
        columns__year__field__include=True,
    )
    edit_table.bind(request=req('get'))


@pytest.mark.django_db
def test_edit_table__auto__rows_2(small_discography):
    edit_table = EditTable(
        auto__rows=Artist.objects.all(),
        auto__include=['name'],
        columns__year__field__include=True,
    )
    edit_table.bind(request=req('get'))

# TODO: attr=None on a column crashes


@pytest.mark.django_db
def test_edit_table_multiple_new_rows_validation_errors_preserved():
    edit_table = EditTable(
        auto__model=Album,
        columns__name__field__include=True,
        columns__name__field__required=True,
        columns__artist__field__include=True,
        columns__year__field__include=True,
        columns__delete=EditColumn.delete(),
    )

    bound_table = edit_table.bind(
        request=req(
            'POST',
            **{
                # First new row - invalid (missing name)
                'columns/name/-1': '',
                'columns/artist/-1': '3',
                'columns/year/-1': '2023',
                # Second new row - valid
                'columns/name/-2': 'Valid Album',
                'columns/artist/-2': '5',
                'columns/year/-2': '2024',
                # Third new row - invalid (missing name)
                'columns/name/-3': '',
                'columns/artist/-3': '3',
                'columns/year/-3': '2025',
                '-save': '',
            }
        )
    )

    response = bound_table.render_to_response()
    assert response.status_code == 200
    assert bound_table.create_errors
    assert not bound_table.is_valid()

    html = response.content.decode()

    # All 3 new rows should still be displayed
    assert 'value="2023"' in html
    assert 'value="2024"' in html
    assert 'value="2025"' in html
    assert 'value="Valid Album"' in html
    assert html.count('This field is required') == 2

    # Virtual rows restored after validation errors must retain their own
    # delete checkbox paths instead of sharing a row-index-based ID.
    for pk in (-1, -2, -3):
        assert html.count(f'name="pk_delete_{pk}"') == 1
        assert html.count(f'id="id_pk_delete_{pk}"') == 1
        assert html.count(f'for="id_pk_delete_{pk}"') == 1
    assert 'pk_delete_0' not in html

    # Verify row order is preserved
    pos_2023 = html.find('value="2023"')
    pos_2024 = html.find('value="2024"')
    pos_2025 = html.find('value="2025"')
    assert pos_2023 < pos_2024 < pos_2025

    assert 'data-next-virtual-pk="-4"' in html
    assert Album.objects.count() == 0


@pytest.mark.django_db
def test_edit_table_create_object_callbacks():
    invoked = []

    def new_instance(form, **_):
        invoked.append('new_instance')
        return form.model()

    edit_table = EditTable(
        auto__model=TFoo,
        columns__a__field__include=True,
        columns__b__field__include=True,
        create_form__extra__new_instance=new_instance,
    ).refine_done()

    edit_table.bind(
        request=req(
            'POST',
            **{
                # create
                'columns/a/-1': '3',
                'columns/b/-1': 'foo bar baz',
                '-save': '',
            },
        )
    ).render_to_response()

    assert 'new_instance' in invoked


@pytest.mark.django_db
def test_lazy_tbody_on_fail():
    dark_funeral = Artist.objects.create(name='Dark Funeral')
    album_2016 = Album.objects.create(name='Where Shadows Forever Reign', artist=dark_funeral, year=2016)

    class ArtistForm(Form):
        class Meta:
            auto__instance = dark_funeral
            auto__include = ['name']
            fields__name__required = True

    class AlbumsEditTable(EditTable):
        class Meta:
            auto__model = Album
            auto__include = ['name', 'artist', 'year']
            columns__name__field__include = True
            columns__name__field__required = True
            columns__year__field__include = True
            columns__artist__field = Field.non_rendered(initial=dark_funeral)
            columns__artist__render_column = False

    class ParentForm(Form):
        artist = ArtistForm.edit()
        albums = AlbumsEditTable()

        class Meta:
            actions__submit__post_handler = save_nested_forms

    def parent_form_save_test(abort_on_fail):
        parent_form = ParentForm(extra_evaluated__nested_forms_abort_save_on_fail=abort_on_fail).refine_done()
        parent_form = do_post(
            parent_form,
            **{
                # existing objects
                'name': dark_funeral.name if not abort_on_fail else '',
                f'albums/name/{album_2016.pk}': album_2016.name if abort_on_fail else '',
                f'albums/year/{album_2016.pk}': album_2016.year,
                # create new
                'albums/name/-1': 'We Are the Apocalypse',
                'albums/year/-1': 2021,
                'albums/name/-2': 'Angelus Exuro pro Eternus' if abort_on_fail else '',
                'albums/year/-2': 2009,
            },
        )

        assert not abort_on_fail or parent_form.nested_forms.artist.get_errors(), parent_form.nested_forms.artist.get_errors()

        parent_form.render_to_response()

        # edit_errors and create_errors are None before render_to_response(),
        # because they get checked in edit_table__post_handler
        assert abort_on_fail or parent_form.nested_forms.albums.edit_errors
        assert abort_on_fail or parent_form.nested_forms.albums.create_errors

        return parent_form

    _form = parent_form_save_test(abort_on_fail=True)
    verify_part_html(
        part=_form,
        # language=HTML
        expected_html=f"""
            <form action="" enctype="multipart/form-data" method="post">
                <input name="_iommi_default_action" type="hidden" value="-submit"/>
                <div action="" enctype="multipart/form-data" method="post">
                    <h1>Edit artist</h1>
                    <div><label for="id_name">Name</label><input id="id_name" name="name" type="text" value=""><ul><li>This field is required</li></ul></div>
                </div>

                <h1>Albums</h1>
                <div class="iommi-table-container" data-endpoint="/albums/tbody" data-iommi-id="albums">
                    <div action="" enctype="multipart/form-data" method="post">
                        <div class="iommi-table-plus-paginator">
                            <table class="table" data-new-row-endpoint="/new_row" data-next-virtual-pk="-3">
                                <thead>
                                    <tr>
                                        <th class="ascending first_column iommi_sort_header sorted subheader"><a href="?albums%2Forder=-name">Name</a></th>
                                        <th class="first_column iommi_sort_header subheader"><a href="?albums%2Forder=year">Year</a></th>
                                    </tr>
                                </thead>
                                <tbody data-iommi-is-tbody>
                                    <tr data-iommi-edit-table-row data-pk="{album_2016.pk}">
                                        <td><div><input id="id_albums__name__{album_2016.pk}" name="albums/name/{album_2016.pk}" type="text" value="Where Shadows Forever Reign"></div></td>
                                        <td class="rj"><div><input id="id_albums__year__{album_2016.pk}" name="albums/year/{album_2016.pk}" type="text" value="2016"></div></td>
                                    </tr>
                                    <tr data-iommi-edit-table-row data-pk="-1">
                                        <td><div><input id="id_albums__name__-1" name="albums/name/-1" type="text" value="We Are the Apocalypse"></div></td>
                                        <td class="rj"><div><input id="id_albums__year__-1" name="albums/year/-1" type="text" value="2021"></div></td>
                                    </tr>
                                    <tr data-iommi-edit-table-row data-pk="-2">
                                        <td><div><input id="id_albums__name__-2" name="albums/name/-2" type="text" value="Angelus Exuro pro Eternus"></div></td>
                                        <td class="rj"><div><input id="id_albums__year__-2" name="albums/year/-2" type="text" value="2009"></div></td>
                                    </tr>
                                </tbody>
                            </table>
                        </div>
                        <div class="links">
                            <button data-iommi-edit-table-add-row-button data-iommi-id-of-table="albums" type="button">Add row</button>
                        </div>
                    </div>
                </div>
                <div class="links">
                        <button accesskey="s" name="-submit">Submit</button>
                </div>
            </form>
        """,
    )

    _form = parent_form_save_test(abort_on_fail=False)
    verify_part_html(
        part=_form,
        # language=HTML
        expected_html=f"""
            <form action="" enctype="multipart/form-data" method="post">
                <input name="_iommi_default_action" type="hidden" value="-submit"/>
                <div action="" enctype="multipart/form-data" method="post">
                    <h1>Edit artist</h1>
                    <div><label for="id_name">Name</label><input id="id_name" name="name" type="text" value="Dark Funeral"/></div>
                </div>
                <h1>Albums</h1>
                <div class="iommi-table-container" data-endpoint="/albums/tbody" data-iommi-id="albums">
                    <div action="" enctype="multipart/form-data" method="post">
                        <div class="iommi-table-plus-paginator">
                            <table class="table" data-new-row-endpoint="/new_row" data-next-virtual-pk="-3">
                                <thead>
                                    <tr>
                                        <th class="ascending first_column iommi_sort_header sorted subheader"><a href="?albums%2Forder=-name">Name</a></th>
                                        <th class="first_column iommi_sort_header subheader"><a href="?albums%2Forder=year">Year</a></th>
                                    </tr>
                                </thead>
                                <tbody data-iommi-is-tbody>
                                    <tr data-iommi-edit-table-row data-pk="{album_2016.pk}">
                                        <td>
                                            <div>
                                                <input id="id_albums__name__{album_2016.pk}" name="albums/name/{album_2016.pk}" type="text" value=""/>
                                                <ul>
                                                    <li>This field is required</li>
                                                </ul>
                                            </div>
                                        </td>
                                        <td class="rj"><div><input id="id_albums__year__{album_2016.pk}" name="albums/year/{album_2016.pk}" type="text" value="2016"/></div></td>
                                    </tr>
                                    <tr data-iommi-edit-table-row data-pk="-1">
                                        <td><div><input id="id_albums__name__-1" name="albums/name/-1" type="text" value="We Are the Apocalypse"/></div></td>
                                        <td class="rj"><div><input id="id_albums__year__-1" name="albums/year/-1" type="text" value="2021"/></div></td>
                                    </tr>
                                    <tr data-iommi-edit-table-row data-pk="-2">
                                        <td>
                                            <div>
                                                <input id="id_albums__name__-2" name="albums/name/-2" type="text" value=""/>
                                                <ul>
                                                    <li>This field is required</li>
                                                </ul>
                                            </div>
                                        </td>
                                        <td class="rj"><div><input id="id_albums__year__-2" name="albums/year/-2" type="text" value="2009"/></div></td>
                                    </tr>
                                </tbody>
                            </table>
                        </div>
                        <div class="links">
                            <button data-iommi-edit-table-add-row-button="" data-iommi-id-of-table="albums" type="button">Add row</button>
                        </div>
                    </div>
                </div>
                <div class="links">
                    <button accesskey="s" name="-submit">Submit</button>
                </div>
            </form>
        """,
    )


@pytest.mark.skip(reason='https://github.com/iommirocks/iommi/issues/673')
@pytest.mark.django_db
def test_required_field_in_edit_table_does_not_invalidate_parent_form():
    # https://github.com/iommirocks/iommi/issues/673
    #
    # When an EditTable column field is required (or has a validator), the
    # edit_form/create_form fields get validated during bind. Because the actual
    # per-row data lives under paths like `albums/name/<pk>` and not under the bare
    # field name, the field value is None at bind time, so the required validator
    # fires and marks edit_form/create_form as invalid. That `_valid=False` then
    # propagates up so that `parent_form.is_valid()` returns False even though all
    # the submitted data is valid (and EditTable.is_valid() itself is True).
    dark_funeral = Artist.objects.create(name='Dark Funeral')
    album = Album.objects.create(name='Where Shadows Forever Reign', artist=dark_funeral, year=2016)

    class AlbumsEditTable(EditTable):
        class Meta:
            auto__model = Album
            auto__include = ['name', 'year']
            columns__name__field__include = True
            columns__name__field__required = True
            columns__year__field__include = True

    class ParentForm(Form):
        albums = AlbumsEditTable()

        class Meta:
            actions__submit__post_handler = save_nested_forms

    parent_form = ParentForm().bind(
        request=req(
            'post',
            **{
                # Valid data for the existing row
                f'albums/name/{album.pk}': 'Where Shadows Forever Reign',
                f'albums/year/{album.pk}': '2016',
                '-submit': '',
            },
        )
    )

    edit_table = parent_form.nested_forms.albums

    # The EditTable itself reports valid (no edit/create errors from the post handler)...
    assert edit_table.is_valid()

    # ...but the bug is that the required field made the parent form invalid.
    assert parent_form.is_valid(), parent_form.nested_forms.albums.edit_form.get_errors()


@pytest.mark.django_db
def test_orderable_edit_table(fav_artists):
    class FavoriteArtists(EditTable):
        class Meta:
            auto__model = FavoriteArtist
            auto__include = ['artist__name', 'comment', 'sort_order']
            columns__comment__field__include = True
            sortable = False

    verify_table_html(
        table=FavoriteArtists().bind(request=req('get')),
        # language=html
        expected_html=f"""
            <table class="table" data-new-row-endpoint="/new_row" data-next-virtual-pk="-1">
                <thead>
                    <tr>
                        <th class="first_column subheader">Name</th>
                        <th class="first_column subheader">Comment</th>
                        <th class="first_column subheader">Sort order</th>
                    </tr>
                </thead>
                <tbody data-iommi-is-tbody data-iommi-reorderable data-iommi-reorderable-field-selector="[data-reordering-value]" data-iommi-reorderable-handle-selector="[data-iommi-reordering-handle]">
                    <tr data-iommi-edit-table-row data-pk="{fav_artists[0].pk}">
                        <td>Black Sabbath</td>
                        <td><div><input id="id_columns__comment__{fav_artists[0].pk}" name="columns/comment/{fav_artists[0].pk}" type="text" value="Love it!"></div></td>
                        <td class="reordering-handle-cell" data-iommi-reordering-handle="" title="Drag and drop to reorder"><input data-reordering-value id="id_columns__sort_order__{fav_artists[0].pk}" name="columns/sort_order/{fav_artists[0].pk}" type="hidden" value="0"></td>
                    </tr>
                    <tr data-iommi-edit-table-row data-pk="{fav_artists[1].pk}">
                        <td>Ozzy Osbourne</td>
                        <td><div><input id="id_columns__comment__{fav_artists[1].pk}" name="columns/comment/{fav_artists[1].pk}" type="text" value="I love this too!"></div></td>
                        <td class="reordering-handle-cell" data-iommi-reordering-handle="" title="Drag and drop to reorder"><input data-reordering-value id="id_columns__sort_order__{fav_artists[1].pk}" name="columns/sort_order/{fav_artists[1].pk}" type="hidden" value="1"></td>
                    </tr>
                    <tr data-iommi-edit-table-row data-pk="{fav_artists[2].pk}">
                        <td>Damnation</td>
                        <td><div><input id="id_columns__comment__{fav_artists[2].pk}" name="columns/comment/{fav_artists[2].pk}" type="text" value="And this as well"></div></td>
                        <td class="reordering-handle-cell" data-iommi-reordering-handle="" title="Drag and drop to reorder"><input data-reordering-value id="id_columns__sort_order__{fav_artists[2].pk}" name="columns/sort_order/{fav_artists[2].pk}" type="hidden" value="2"></td>
                    </tr>
                </tbody>
            </table>
        """,
    )


@pytest.mark.django_db
def test_orderable_edit_table_sortablejs_options(fav_artists):
    sortablejs_options = {
        "multiDrag": True,  # Enable multi-drag
        "selectedClass": 'selected',  # The class applied to the selected items
        "fallbackTolerance": 3,  # So that we can select items on mobile
    }
    class FavoriteArtists(EditTable):
        class Meta:
            auto__model = FavoriteArtist
            auto__include = ['artist__name', 'comment', 'sort_order']
            columns__comment__field__include = True
            reorderable = sortablejs_options
            sortable = False

    verify_table_html(
        table=FavoriteArtists().bind(request=req('get')),
        # language=html
        expected_html=f"""
            <table class="table" data-new-row-endpoint="/new_row" data-next-virtual-pk="-1">
                <thead>
                    <tr>
                        <th class="first_column subheader">Name</th>
                        <th class="first_column subheader">Comment</th>
                        <th class="first_column subheader">Sort order</th>
                    </tr>
                </thead>
                <tbody data-iommi-is-tbody data-iommi-reorderable="{html.escape(json.dumps(sortablejs_options, separators=(',', ':')))}" data-iommi-reorderable-field-selector="[data-reordering-value]" data-iommi-reorderable-handle-selector="[data-iommi-reordering-handle]">
                    <tr data-iommi-edit-table-row data-pk="{fav_artists[0].pk}">
                        <td>Black Sabbath</td>
                        <td><div><input id="id_columns__comment__{fav_artists[0].pk}" name="columns/comment/{fav_artists[0].pk}" type="text" value="Love it!"></div></td>
                        <td class="reordering-handle-cell" data-iommi-reordering-handle="" title="Drag and drop to reorder"><input data-reordering-value id="id_columns__sort_order__{fav_artists[0].pk}" name="columns/sort_order/{fav_artists[0].pk}" type="hidden" value="0"></td>
                    </tr>
                    <tr data-iommi-edit-table-row data-pk="{fav_artists[1].pk}">
                        <td>Ozzy Osbourne</td>
                        <td><div><input id="id_columns__comment__{fav_artists[1].pk}" name="columns/comment/{fav_artists[1].pk}" type="text" value="I love this too!"></div></td>
                        <td class="reordering-handle-cell" data-iommi-reordering-handle="" title="Drag and drop to reorder"><input data-reordering-value id="id_columns__sort_order__{fav_artists[1].pk}" name="columns/sort_order/{fav_artists[1].pk}" type="hidden" value="1"></td>
                    </tr>
                    <tr data-iommi-edit-table-row data-pk="{fav_artists[2].pk}">
                        <td>Damnation</td>
                        <td><div><input id="id_columns__comment__{fav_artists[2].pk}" name="columns/comment/{fav_artists[2].pk}" type="text" value="And this as well"></div></td>
                        <td class="reordering-handle-cell" data-iommi-reordering-handle="" title="Drag and drop to reorder"><input data-reordering-value id="id_columns__sort_order__{fav_artists[2].pk}" name="columns/sort_order/{fav_artists[2].pk}" type="hidden" value="2"></td>
                    </tr>
                </tbody>
            </table>
        """,
    )


@pytest.mark.django_db
def test_orderable_edit_table_reorder_handle():
    obj1 = TFoo.objects.create(a=1, b='test_reorder_handle')
    obj2 = TFoo.objects.create(a=2, b='test_reorder_handle')

    class MyEditTable(EditTable):
        class Meta:
            auto__model = TFoo
            rows = TFoo.objects.filter(b='test_reorder_handle')
            auto__include = ['a', 'b']
            columns__a = EditColumn.reorder_handle()
            sortable = False

    verify_table_html(
        table=MyEditTable().bind(request=req('get')),
        # language=html
        expected_html=f"""
            <table class="table" data-new-row-endpoint="/new_row" data-next-virtual-pk="-1">
                <thead>
                    <tr>
                        <th class="first_column subheader">B</th>
                        <th class="first_column subheader">A</th>
                    </tr>
                </thead>
                <tbody data-iommi-is-tbody data-iommi-reorderable data-iommi-reorderable-field-selector="[data-reordering-value]" data-iommi-reorderable-handle-selector="[data-iommi-reordering-handle]">
                    <tr data-iommi-edit-table-row data-pk="{obj1.pk}">
                        <td>test_reorder_handle</td>
                        <td class="reordering-handle-cell" data-iommi-reordering-handle="" title="Drag and drop to reorder"><input data-reordering-value id="id_columns__a__{obj1.pk}" name="columns/a/{obj1.pk}" type="hidden" value="1"></td>
                    </tr>
                    <tr data-iommi-edit-table-row data-pk="{obj2.pk}">
                        <td>test_reorder_handle</td>
                        <td class="reordering-handle-cell" data-iommi-reordering-handle="" title="Drag and drop to reorder"><input data-reordering-value id="id_columns__a__{obj2.pk}" name="columns/a/{obj2.pk}" type="hidden" value="2"></td>
                    </tr>
                </tbody>
            </table>
        """,
    )


@pytest.mark.django_db
def test_orderable_sortable_edit_table(fav_artists):
    """
    when sorted by any column, the reordering turns off
    """
    class FavoriteArtists(EditTable):
        class Meta:
            auto__model = FavoriteArtist
            auto__include = ['artist__name', 'comment', 'sort_order']
            columns__comment__field__include = True

    fav_artists_data = FavoriteArtist.objects.order_by('artist__name')

    verify_table_html(
        table=FavoriteArtists().bind(request=req('get', order='artist_name')),
        # language=html
        expected_html=f"""
            <table class="table" data-new-row-endpoint="/new_row" data-next-virtual-pk="-1">
                <thead>
                    <tr>
                        <th class="ascending first_column iommi_sort_header sorted subheader">
                            <a href="?order=-artist_name">Name</a>
                        </th>
                        <th class="first_column iommi_sort_header subheader">
                            <a href="?order=comment">Comment</a>
                        </th>
                    </tr>
                </thead>
                <tbody data-iommi-is-tbody>
                    <tr data-iommi-edit-table-row data-pk="{fav_artists_data[0].pk}">
                        <td>{fav_artists_data[0].artist.name}</td>
                        <td><div><input id="id_columns__comment__{fav_artists_data[0].pk}" name="columns/comment/{fav_artists_data[0].pk}" type="text" value="{fav_artists_data[0].comment}"></div></td>
                    </tr>
                    <tr data-iommi-edit-table-row data-pk="{fav_artists_data[1].pk}">
                        <td>{fav_artists_data[1].artist.name}</td>
                        <td><div><input id="id_columns__comment__{fav_artists_data[1].pk}" name="columns/comment/{fav_artists_data[1].pk}" type="text" value="{fav_artists_data[1].comment}"></div></td>
                    </tr>
                    <tr data-iommi-edit-table-row data-pk="{fav_artists_data[2].pk}">
                        <td>{fav_artists_data[2].artist.name}</td>
                        <td><div><input id="id_columns__comment__{fav_artists_data[2].pk}" name="columns/comment/{fav_artists_data[2].pk}" type="text" value="{fav_artists_data[2].comment}"></div></td>
                    </tr>
                </tbody>
            </table>
        """,
    )


@pytest.mark.django_db
def test_edit_table_dropfile_rendering():
    attachment = AttachmentModel.objects.create()

    edit_table = EditTable(
        auto__model=AttachmentModel,
        auto__include=['file'],
        columns__file__field__include=True,
        columns__file__field__call_target__attribute='dropfile',
    )

    verify_table_html(
        table=edit_table.bind(request=req('get')),
        find__name='form',
        # language=html
        expected_html=f"""
            <form action="" enctype="multipart/form-data" method="post">
                <div class="iommi-table-plus-paginator">
                    <table class="table" data-new-row-endpoint="/new_row" data-next-virtual-pk="-1">
                        <thead>
                            <tr>
                                <th class="first_column iommi_sort_header subheader">
                                    <a href="?order=file">File</a>
                                </th>
                            </tr>
                        </thead>
                        <tbody data-iommi-is-tbody="">
                            <tr data-iommi-edit-table-row="" data-pk="{attachment.pk}">
                                <td>
                                    <div class="file_field" data-iommi-extended-file-field="" data-iommi-extended-file-loading-icon="/static/images/iommi-icons/spinner.svg" data-iommi-extended-file-thumb-height="100" data-iommi-extended-file-thumb-width="100" data-iommi-extended-file-with-thumbs="">
                                        <div class="file_input_wrapper" data-iommi-extended-file-input-wrapper="">
                                            <label class="file_drop_zone" data-iommi-extended-file-drop-zone="">
                                                Drop file here, or click to upload.
                                                <input id="id_columns__file__{attachment.pk}" name="columns/file/{attachment.pk}" type="file" value=""/>
                                            </label>
                                        </div>
                                        <div class="file_items" data-iommi-extended-file-items-wrapper=""></div>
                                        <template data-iommi-extended-file-item-template="">
                                            <div class="file_field_item" data-iommi-extended-file-item="">
                                                <span class="file_icon file_icon--{{file_type}}">
                                                    <span class="file_thumb" data-iommi-extended-file-thumb="" style="--iommi-image-thumb-bg: url('{{file_blob}}')"></span>
                                                </span>
                                                <span class="file_name">{{file_name}}</span>
                                                <span class="file_size">{{file_size}}</span>
                                                <button class="btn_file_delete" data-iommi-delete-confirm-text="Do you really want to delete this file?" data-iommi-extended-file-delete="" title="Delete" type="button">
                                                    <span></span>
                                                </button>
                                            </div>
                                        </template>
                                    </div>
                                </td>
                            </tr>
                        </tbody>
                    </table>
                </div>
                <div class="links">
                    <button accesskey="s" name="-save">Save</button>
                    <button data-iommi-edit-table-add-row-button="" data-iommi-id-of-table="" type="button">Add row</button>
                </div>
            </form>
        """,
    )


@pytest.mark.django_db
@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
def test_dropfile_crud():
    # The MEDIA_ROOT above is created once at import time and is therefore shared across
    # repeated in-process pytest sessions (e.g. mutmut's stats/clean/per-mutant runs).
    # Clear any leftover upload so Django doesn't suffix the saved file name, which the
    # assertions below depend on being exactly 'test.txt'.
    from django.conf import settings

    for leftover in Path(settings.MEDIA_ROOT).iterdir():
        if leftover.is_file():
            leftover.unlink()

    # create/upload:
    uploaded_file = SimpleUploadedFile(
        "test.txt",
        b"hello iommi",
        content_type="text/plain"
    )

    class FileEditTable(EditTable):
        class Meta:
            auto__model = AttachmentModel
            auto__include = ['file']
            columns__file__field__include = True
            columns__file__field__call_target__attribute = 'dropfile'

    edit_table = FileEditTable().bind(
        request=req(
            'post',
            **{
                'columns/file/-1': uploaded_file,
                '-save': '',
            },
        )
    )

    edit_table.render_to_response()
    assert edit_table.is_valid()

    attachment = AttachmentModel.objects.get()

    assert attachment is not None
    assert attachment.file.name == 'test.txt'

    # edit table rendering:
    attachment.refresh_from_db()

    verify_table_html(
        table=FileEditTable().bind(request=req('get')),
        find__name='form',
        # language=HTML
        expected_html=f"""
            <form action="" enctype="multipart/form-data" method="post">
                <div class="iommi-table-plus-paginator">
                    <table class="table" data-new-row-endpoint="/new_row" data-next-virtual-pk="-1">
                        <thead>
                            <tr>
                                <th class="first_column iommi_sort_header subheader">
                                    <a href="?order=file">File</a>
                                </th>
                            </tr>
                        </thead>
                        <tbody data-iommi-is-tbody="">
                            <tr data-iommi-edit-table-row="" data-pk="{attachment.pk}">
                                <td>
                                    <div class="file_field" data-iommi-extended-file-field="" data-iommi-extended-file-loading-icon="/static/images/iommi-icons/spinner.svg" data-iommi-extended-file-thumb-height="100" data-iommi-extended-file-thumb-width="100" data-iommi-extended-file-with-thumbs="">
                                        <div class="file_input_wrapper hidden" data-iommi-extended-file-input-wrapper="">
                                            <label class="file_drop_zone" data-iommi-extended-file-drop-zone="">
                                                Drop file here, or click to upload.
                                                <input id="id_columns__file__{attachment.pk}" name="columns/file/{attachment.pk}" type="file" value="test.txt"/>
                                            </label>
                                        </div>
                                        <div class="file_items" data-iommi-extended-file-items-wrapper="">
                                            <div class="file_field_item" data-iommi-extended-file-existing-name="test.txt" data-iommi-extended-file-item="">
                                                <span class="file_icon file_icon--txt"></span>
                                                <a class="file_name" data-iommi-extended-file-link="" href="/test.txt" target="_blank">test.txt</a>
                                                <span class="file_size">11 bytes</span>
                                                <button class="btn_file_delete" data-iommi-delete-confirm-text="Do you really want to delete this file?" data-iommi-extended-file-delete="" title="Delete" type="button">
                                                    <span></span>
                                                </button>
                                            </div>
                                        </div>
                                        <template data-iommi-extended-file-item-template="">
                                            <div class="file_field_item" data-iommi-extended-file-item="">
                                                <span class="file_icon file_icon--{{file_type}}">
                                                    <span class="file_thumb" data-iommi-extended-file-thumb="" style="--iommi-image-thumb-bg: url('{{file_blob}}')"></span>
                                                </span>
                                                <span class="file_name">{{file_name}}</span>
                                                <span class="file_size">{{file_size}}</span>
                                                <button class="btn_file_delete" data-iommi-delete-confirm-text="Do you really want to delete this file?" data-iommi-extended-file-delete="" title="Delete" type="button">
                                                    <span></span>
                                                </button>
                                            </div>
                                        </template>
                                    </div>
                                </td>
                            </tr>
                        </tbody>
                    </table>
                </div>
                <div class="links">
                    <button accesskey="s" name="-save">Save</button>
                    <button data-iommi-edit-table-add-row-button="" data-iommi-id-of-table="" type="button">Add row</button>
                </div>
            </form>
        """,
    )

    # edit - keep file if no new uploaded
    edit_table = FileEditTable().bind(request=req('post', **{'-save': ''}))
    edit_table.render_to_response()
    assert edit_table.is_valid()

    attachment.refresh_from_db()

    assert attachment is not None
    assert attachment.file.name == 'test.txt'

    # edit - upload new file
    uploaded_new_file = SimpleUploadedFile(
        "other_test.txt",
        b"this is cool",
        content_type="text/plain"
    )
    edit_table = FileEditTable().bind(
        request=req(
            'post',
            **{
                f'columns/file/{attachment.pk}': uploaded_new_file,
                '-save': ''
            },
        )
    )
    assert edit_table.is_valid()
    edit_table.render_to_response()

    attachment.refresh_from_db()

    assert attachment is not None
    assert attachment.file.name == 'other_test.txt'

    # deleting file
    edit_table = FileEditTable().bind(
        request=req(
            'post',
            **{
                f'delete__columns/file/{attachment.pk}': attachment.file.name,
                '-save': ''
            },
        )
    )
    assert edit_table.is_valid()
    edit_table.render_to_response()

    attachment.refresh_from_db()

    assert attachment is not None
    assert isinstance(attachment.file, FieldFile) and not attachment.file.name


def test_register_edit_column_factory_requires_shortcut_or_factory():
    from django.db.models import IntegerField

    from iommi.edit_table import register_edit_column_factory

    with pytest.raises(AssertionError):
        register_edit_column_factory(IntegerField)


def test_register_edit_column_factory_forwards_kwargs_to_shortcut():
    from iommi.edit_table import _edit_column_factory_by_field_type, register_edit_column_factory

    class RegisterEditColumnFactoryField:
        pass

    register_edit_column_factory(RegisterEditColumnFactoryField, shortcut_name='text', extra__foo=7)

    factory = _edit_column_factory_by_field_type[RegisterEditColumnFactoryField]
    assert factory['call_target']['attribute'] == 'text'
    assert factory['extra']['foo'] == 7


@pytest.mark.django_db
def test_incremental_edit_table_pages_token():
    from django.core import signing

    from iommi import Page

    for i in range(1, 6):
        TFoo.objects.create(a=i, b='x')

    page = Page(
        parts__t=EditTable(
            auto__model=TFoo,
            columns__a__field__include=True,
            page_size=2,
            parts__page__trigger=PaginatorTrigger.LOAD_MORE,
            parts__page__show_page_links=False,
        ),
    ).bind(request=req('get', **{'t/x': '7', 'page': '2'}))
    paginator_html = page.parts.t.paginator.__html__()

    token = BeautifulSoup(paginator_html, 'html.parser').find('input', {'name': 't/incremental_pages'})['value']
    assert f'<input type="hidden" name="t/incremental_pages" value="{token}"></div>' in paginator_html
    assert signing.loads(token) == dict(table='t', start=2, end=2, query=[['t/x', ['7']]])


@pytest.mark.django_db
def test_edit_table_delete_first_row_and_edit_the_next():
    first = TFoo.objects.create(a=1, b='x')
    second = TFoo.objects.create(a=2, b='y')
    response = (
        EditTable(auto__model=TFoo, columns__a__field__include=True, columns__delete=EditColumn.delete())
        .bind(
            request=req(
                'POST',
                **{
                    f'pk_delete_{first.pk}': '',
                    f'columns/a/{first.pk}': '1',
                    f'columns/a/{second.pk}': '20',
                    '-save': '',
                },
            )
        )
        .render_to_response()
    )
    assert response.status_code == 302
    assert list(TFoo.objects.values_list('pk', 'a')) == [(second.pk, 20)]


@pytest.mark.django_db
def test_edit_table_saves_only_changed_fields():
    foo = TFoo.objects.create(a=1, b='x')
    bound = EditTable(
        auto__model=TFoo,
        rows=list(TFoo.objects.all()),
        columns__a__field__include=True,
    ).bind(request=req('POST', **{f'columns/a/{foo.pk}': '2', '-save': ''}))
    # Changed by someone else after the rows were read
    TFoo.objects.filter(pk=foo.pk).update(b='changed elsewhere')
    assert bound.render_to_response().status_code == 302
    assert TFoo.objects.filter(pk=foo.pk).values_list('a', 'b').get() == (2, 'changed elsewhere')


@pytest.mark.django_db
@pytest.mark.parametrize('referer, expected_location', [(None, '/'), ('/the/referrer/?x=1', '/the/referrer/?x=1')])
def test_edit_table_save_redirects_to_referer(referer, expected_location):
    foo = TFoo.objects.create(a=1, b='x')
    request = req('POST', **{f'columns/a/{foo.pk}': '2', '-save': ''})
    if referer is not None:
        request.META['HTTP_REFERER'] = referer
    response = EditTable(auto__model=TFoo, columns__a__field__include=True).bind(request=request).render_to_response()
    assert response.status_code == 302
    assert response['Location'] == expected_location


@pytest.mark.django_db
def test_edit_table_errors_are_rendered_on_existing_and_new_rows():
    foo = TFoo.objects.create(a=1, b='x')
    response = (
        EditTable(auto__model=TFoo, columns__a__field__include=True)
        .bind(
            request=req('POST', **{f'columns/a/{foo.pk}': 'x', 'columns/a/-1': 'y', 'columns/b/-1': 'q', '-save': ''})
        )
        .render_to_response()
    )
    assert response.status_code == 200
    soup = BeautifulSoup(response.content.decode(), 'html.parser')
    assert [
        (tr['data-pk'], [x.get_text(strip=True) for x in tr.select('ul li')]) for tr in soup.select('tbody tr')
    ] == [
        (str(foo.pk), ['Could not convert string to int: x']),
        ('-1', ['Could not convert string to int: y']),
    ]
    assert TFoo.objects.count() == 1


def _incremental_edit_table(**kwargs):
    return EditTable(
        **{
            'auto__model': TFoo,
            'columns__a__field__include': True,
            'page_size': 2,
            'parts__page__trigger': PaginatorTrigger.LOAD_MORE,
            'parts__page__show_page_links': False,
            **kwargs,
        }
    )


def _post_with_token(edit_table, **token):
    from django.core import signing

    data = dict(table='', start=1, end=1, query=[])
    data.update(token)
    return edit_table.bind(request=req('POST', incremental_pages=signing.dumps(data)))


@pytest.mark.django_db
@pytest.mark.parametrize(
    'token, expected_valid',
    [
        (dict(), True),
        (dict(table='other'), False),
        (dict(query=[['x', ['1']]]), False),
        (dict(start=True), False),
        (dict(end=True), False),
        (dict(start='1'), False),
        (dict(start=0), False),
        (dict(start=2, end=1), False),
        (dict(start=100000, end=100000), True),
        (dict(start=100001, end=100001), False),
    ],
)
def test_incremental_edit_table_token_validation(token, expected_valid):
    bound = _post_with_token(_incremental_edit_table(), **token)
    assert bound.invalid_incremental_token is (not expected_valid)


@pytest.mark.django_db
@pytest.mark.parametrize('end, expected_valid', [(50000, True), (50001, False)])
def test_incremental_edit_table_token_size_limit(end, expected_valid):
    # (end - start + 1) * page_size may be at most 10 000 000 rows
    bound = _post_with_token(_incremental_edit_table(page_size=200), start=1, end=end)
    assert bound.invalid_incremental_token is (not expected_valid)


@pytest.mark.django_db
@pytest.mark.parametrize(
    'start, end, expected_pks, expected_has_more',
    [
        (2, 2, [3, 4], True),
        (1, 3, [1, 2, 3, 4, 5], False),
    ],
)
def test_incremental_edit_table_token_selects_the_loaded_rows(start, end, expected_pks, expected_has_more):
    foos = [TFoo.objects.create(a=i, b='x') for i in range(1, 6)]
    bound = _post_with_token(_incremental_edit_table(), start=start, end=end)
    assert bound.invalid_incremental_token is False
    expected = [foos[i - 1].pk for i in expected_pks]
    assert [x.pk for x in bound.visible_rows] == expected
    assert [x.pk for x in bound.paginator.rows] == expected
    assert bound.paginator.has_more is expected_has_more
    assert (bound.paginator.start_page, bound.paginator.page) == (start, end)


@pytest.mark.django_db
def test_incremental_edit_table_invalid_token_response():
    bound = _incremental_edit_table().bind(request=req('POST', incremental_pages='garbage', **{'-save': ''}))
    response = bound.render_to_response()
    assert response.status_code == 400
    assert response.content.decode() == 'Invalid loaded pages'


@pytest.mark.django_db
def test_nested_edit_table_virtual_pks():
    from iommi import Page

    page = Page(parts__t=EditTable(auto__model=TFoo, columns__a__field__include=True)).bind(
        request=req('POST', **{'t/a/-1': '1', 't/a/-2': '2', 't/pk_delete_-2': '', 'other/a/-5': '5'})
    )
    assert page.parts.t._get_virtual_pks_from_post() == [-1]


@pytest.mark.django_db
def test_edit_table_preprocess_row_for_create():
    def preprocess_row_for_create(row, table, **_):
        row.b = f'from {table.__class__.__name__}'
        return row

    table = EditTable(
        auto__model=TFoo,
        columns__a__field__include=True,
        preprocess_row_for_create=preprocess_row_for_create,
    ).bind(request=req('POST', **{'columns/a/-1': '1'}))
    [cells] = list(table.cells_for_rows_for_create())
    assert cells.row.b == 'from EditTable'
    assert cells.row_index == 0

    table = EditTable(
        auto__model=TFoo,
        columns__a__field__include=True,
        preprocess_row_for_create=lambda **_: None,
    ).bind(request=req('POST', **{'columns/a/-1': '1'}))
    with pytest.raises(AssertionError) as e:
        list(table.cells_for_rows_for_create())

    assert str(e.value) == 'preprocess_row must return the row'


@pytest.mark.django_db
def test_reorder_handle_is_turned_off_when_sorted_by_another_column():
    TFoo.objects.create(a=1, b='x')
    table = EditTable(
        auto__model=TFoo,
        columns__a=EditColumn.reorder_handle(),
    ).bind(request=req('get', order='b'))
    assert table.reorderable is False
    a = table.columns.a
    assert a.render_column is False
    assert a.cell.attrs['class']['reordering-handle-cell'] is False
    assert 'data-iommi-reorderable' not in table.tbody.attrs
    assert table.tbody.attrs['data-iommi-reorderable-handle-selector'] is None


@pytest.mark.django_db
def test_reorderable_options_on_tbody():
    table = EditTable(
        auto__model=TFoo,
        columns__a=EditColumn.reorder_handle(),
        sortable=False,
        reorderable=dict(animation=150),
    ).bind(request=req('get'))
    assert table.tbody.attrs['data-iommi-reorderable'] == '{"animation":150}'


def test_only_one_reorder_handle():
    with pytest.raises(AssertionError) as e:
        EditTable(
            auto__model=TFoo,
            columns__a=EditColumn.reorder_handle(),
            columns__b=EditColumn.reorder_handle(),
        ).bind(request=req('get'))

    assert str(e.value) == 'You cannot have multiple EditColumn.reorder_handle in an EditTable!'


def test_edit_table_default_bulk_form_and_excluded_columns():
    table = EditTable(
        auto__model=TFoo,
        columns__a__field__include=True,
        columns__b__include=False,
        columns__b__field__include=True,
    ).bind(request=req('get'))
    assert table.bulk.attrs['method'] == 'post'
    assert list(table.edit_form.fields.keys()) == ['a']


@pytest.mark.django_db
def test_nested_incremental_edit_table_token():
    from django.core import signing

    from iommi import Page

    token = signing.dumps(dict(table='t', start=1, end=1, query=[]))
    page = Page(parts__t=_incremental_edit_table()).bind(request=req('POST', **{'t/incremental_pages': token}))
    assert page.parts.t.invalid_incremental_token is False


@pytest.mark.django_db
@pytest.mark.parametrize(
    'abort_on_fail, x, other_save_fails, expected_new_rows',
    [
        (True, 'not a number', False, 1),
        (False, 'not a number', False, 0),
        (None, 'not a number', False, 0),
        # Another save failed, so nothing was saved and the new rows are shown again
        (True, '1', True, 1),
    ],
)
def test_new_rows_are_rendered_when_another_nested_form_fails(abort_on_fail, x, other_save_fails, expected_new_rows):
    from iommi.form import save_nested_forms

    def other_post_handler(form, **_):
        # A post handler that returns None is a failed save
        if other_save_fails or not form.is_valid():
            return None
        return True

    extra = {} if abort_on_fail is None else dict(extra_evaluated__nested_forms_abort_save_on_fail=abort_on_fail)
    form = Form(
        fields__other=Form(fields__x=Field.integer(), actions__submit__post_handler=other_post_handler),
        fields__t=EditTable(auto__model=TFoo, columns__a__field__include=True, columns__b__field__include=True),
        actions__submit__post_handler=save_nested_forms,
        **extra,
    )
    response = form.bind(
        request=req('POST', x=x, **{'t/a/-1': '1', 't/b/-1': 'new', '-submit': ''})
    ).render_to_response()
    assert response.status_code == 200
    new_rows = BeautifulSoup(response.content.decode(), 'html.parser').select('tr[data-pk="-1"]')
    assert len(new_rows) == expected_new_rows
