import json
import re
import tempfile
from collections import defaultdict
from datetime import (
    date,
    datetime,
    time,
    timedelta,
)
from decimal import Decimal
from io import (
    BytesIO,
    StringIO,
)
from pathlib import Path
from time import perf_counter
from urllib.parse import urlencode

import pytest
import time_machine
from bs4 import BeautifulSoup
from django.core.exceptions import FieldError, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models.fields.files import FieldFile
from django.http.response import HttpResponseBase
from django.test import RequestFactory, override_settings
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.encoding import smart_str
from django.utils.translation import gettext_lazy

from docs.models import (
    Album,
    Artist,
    Track,
)
from iommi import (
    Action,
    EditTable,
    Style,
    html,
)
from iommi._web_compat import Template
from iommi.attrs import render_attrs
from iommi.base import (
    items,
    keys,
    values,
)
from iommi.declarative import get_members
from iommi.declarative.namespace import (
    Namespace,
    getattr_path,
    setattr_path,
)
from iommi.endpoint import (
    DISPATCH_PATH_SEPARATOR,
    InvalidEndpointPathException,
    perform_ajax_dispatch,
)
from iommi.form import (
    FULL_FORM_FROM_REQUEST,
    INITIALS_FROM_GET,
    Field,
    Form,
    bool_parse,
    boolean_tristate__parse,
    choice_parse,
    create_or_edit_object_redirect,
    date_parse,
    datetime_iso_formats,
    datetime_parse,
    decimal_parse,
    duration_parse,
    duration_render_value,
    email_parse,
    field_defaults_factory,
    find_unique_prefixes,
    float_parse,
    int_parse,
    is_django_promise_with_string_proxy,
    phone_number_is_valid,
    register_field_factory,
    render_template,
    save_nested_forms,
    time_parse,
    url_parse,
)
from iommi.from_model import (
    member_from_model,
)
from iommi.member import reify_conf
from iommi.page import (
    Page,
)
from iommi.shortcut import (
    Shortcut,
    is_shortcut,
    with_defaults,
)
from iommi.struct import (
    Struct,
)
from tests.helpers import (
    do_post,
    get_attrs,
    remove_csrf,
    req,
    verify_html,
    verify_part_html,
)
from tests.models import (
    AttachmentModel,
    Bar,
    BooleanFromModelTestModel,
    ChoicesModel,
    CreateOrEditObjectTest,
    DefaultsInForms,
    FieldFromModelOneToOneTest,
    Foo,
    FormFromModelTest,
    TBar,
    TBaz,
    TestModelValidators,
    TFoo,
    UniqueConstraintAlternativeTest,
    UniqueConstraintTest,
)


def assert_errors_and_matches_reg_exp(errors, reg_exp, count=1):
    assert len(errors) == count
    for error in errors:
        assert re.search(reg_exp, error)


def test_declaration_merge():
    class MyForm(Form):
        class Meta:
            fields__foo = Field()

        bar = Field()

    form = MyForm()
    form = form.bind(request=None)

    assert {'foo', 'bar'} == set(form.fields.keys())


# This function is here to avoid declaring the form at import time, which is annoying when trying to debug unrelated tests
@pytest.fixture
def MyTestForm():  # noqa: N802
    class MyTestForm(Form):
        party = Field.choice(choices=['ABC'], required=False)
        username = Field(
            is_valid=lambda form, parsed_data, **_: (
                parsed_data.startswith(form.fields['party'].parsed_data.lower() + '_')
                if parsed_data is not None
                else None,
                'Username must begin with "%s_"' % form.fields['party'].parsed_data,
            )
        )
        joined = Field.datetime(attr='contact__joined')
        a_date = Field.date()
        in_div = html.div(
            children__a_time=Field.time(),
            children__staff=Field.boolean(),
        )
        admin = Field.boolean()
        manages = Field.multi_choice(choices=['DEF', 'KTH', 'LIU'], required=False)
        not_editable = Field.text(initial='Some non-editable text', editable=False)
        multi_choice_field = Field.multi_choice(choices=['a', 'b', 'c', 'd'], required=False)

        class Meta:
            @staticmethod
            def actions__submit__post_handler(form, **_):
                pass  # pragma: no cover

    return MyTestForm


def test_field_repr():
    assert repr(Field(_name='foo')) == "<iommi.form.Field foo>"
    assert (
        repr(Form(fields__foo=Field()).bind(request=None).fields.foo)
        == "<iommi.form.Field foo (bound) path:'foo' members:['input', 'label', "
        "'non_editable_input', 'help', 'endpoints', 'assets']>"
    )


def test_required_choice():
    class Required(Form):
        c = Field.choice(choices=[1, 2, 3])

        class Meta:
            @staticmethod
            def actions__submit__post_handler(form, **_):
                pass  # pragma: no cover

    form = Required().bind(request=req('post', **{'-submit': ''}))

    assert form.mode == FULL_FORM_FROM_REQUEST

    assert form.is_target()
    assert form.is_valid() is False, form.get_errors()
    assert form.fields['c']._errors == {'This field is required'}

    class NotRequired(Form):
        c = Field.choice(choices=[1, 2, 3], required=False)

        class Meta:
            @staticmethod
            def actions__submit__post_handler(form, **_):
                pass  # pragma: no cover

    form = NotRequired().bind(request=req('post', **{'-submit': '', 'c': ''}))
    assert form.is_target()
    assert form.is_valid(), form.get_errors()
    assert form.fields['c']._errors == set()


def test_multi_choice_is_list():
    f = Field.multi_choice(choices=['a', 'b', 'c']).refine_done()
    assert f.iommi_namespace.get('is_list')
    assert f.is_list


def test_required_multi_choice():
    class MyForm(Form):
        foo = Field.multi_choice(
            choices=list('abc'),
            initial=[],
            required=True,
        )

        class Meta:
            @staticmethod
            def actions__submit__post_handler(form, **_):
                pass  # pragma: no cover

    form = MyForm()
    target_marker = form.bind(
        request=req('get'),
    ).actions.submit.own_target_marker()

    bound_form = form.bind(request=req('post', **{target_marker: ''}))

    assert not bound_form.is_valid()
    assert bound_form.fields.foo.get_errors() == {'This field is required'}


def test_required(MyTestForm):  # noqa: N803
    form = MyTestForm().bind(request=req('post', **{'-submit': ''}))
    assert form.is_target()
    assert form.is_valid() is False, form.get_errors()
    assert form.fields['a_date'].value is None
    assert form.fields['a_date']._errors == {'This field is required'}


def test_required_with_falsy_option():
    class MyForm(Form):
        foo = Field.choice(choices=[0, 1], parse=lambda string_value, **_: int(string_value))

    form = MyForm().bind(request=req('post', **{'foo': '0', '-submit': ''}))
    assert form.fields.foo.value == 0
    assert form.fields.foo._errors == set()


def test_custom_raw_data():
    def my_form_raw_data(**_):
        return 'this is custom raw data'

    class MyForm(Form):
        foo = Field(raw_data=my_form_raw_data)

    form = MyForm().bind(request=req('post', **{'-submit': ''}))
    assert form.fields.foo.value == 'this is custom raw data'


def test_custom_raw_data_list():
    # This is useful for example when doing file upload. In that case the data is on request.FILES, not request.POST so we can use this to grab it from there

    def my_form_raw_data(**_):
        return ['this is custom raw data list']

    class MyForm(Form):
        foo = Field(
            raw_data=my_form_raw_data,
            is_list=True,
        )

    form = MyForm().bind(request=req('post', **{'-': ''}))
    assert form.fields.foo.value == ['this is custom raw data list']


def test_custom_raw_data_none():
    def my_form_raw_data(**_):
        return None

    class MyForm(Form):
        foo = Field(raw_data=my_form_raw_data)

    form = MyForm().bind(request=req('post', **{'-submit': '', 'foo': 'bar'}))
    assert form.fields.foo.value == 'bar'


def test_custom_parsed_value():
    def my_form_parsed_data(**_):
        return 'this is custom parsed data'

    class MyForm(Form):
        foo = Field(parsed_data=my_form_parsed_data)

        class Meta:
            @staticmethod
            def actions__submit__post_handler(form, **_):
                pass  # pragma: no cover

    form = MyForm().bind(request=req('post', **{'-submit': ''}))
    assert form.fields.foo.value == 'this is custom parsed data'


def test_custom_parsed_value_none():
    def my_form_parsed_data(**_):
        return None

    class MyForm(Form):
        foo = Field(parsed_data=my_form_parsed_data)

        class Meta:
            @staticmethod
            def actions__submit__post_handler(form, **_):
                pass  # pragma: no cover

    form = MyForm().bind(request=req('post', **{'-submit': '', 'foo': 'bar'}))
    assert form.fields.foo.value == 'bar'


def test_parse(MyTestForm):  # noqa: N803
    # The spaces in the data are there to check that we strip input
    form = MyTestForm().bind(
        request=req(
            'post',
            **{
                'party': 'ABC ',
                'username': 'abc_foo ',
                'joined': ' 2014-12-12 01:02:03  ',
                'staff': ' true',
                'admin': 'false ',
                'manages': ['DEF  ', 'KTH '],
                'a_date': '  2014-02-12  ',
                'a_time': '  01:02:03  ',
                'multi_choice_field': ['a', 'b'],
                '-': '',
            },
        ),
    )

    assert [x._errors for x in values(form.fields)] == [set() for _ in keys(form.fields)]
    assert form.is_valid() is True, form.get_errors()
    assert form.fields['party'].parsed_data == 'ABC'
    assert form.fields['party'].value == 'ABC'

    assert form.fields['username'].parsed_data == 'abc_foo'
    assert form.fields['username'].value == 'abc_foo'

    assert form.fields['joined'].raw_data == '2014-12-12 01:02:03'
    assert form.fields['joined'].parsed_data == datetime(2014, 12, 12, 1, 2, 3)
    assert form.fields['joined'].value == datetime(2014, 12, 12, 1, 2, 3)

    assert form.fields['staff'].raw_data == 'true'
    assert form.fields['staff'].parsed_data is True
    assert form.fields['staff'].value is True

    assert form.fields['admin'].raw_data == 'false'
    assert form.fields['admin'].parsed_data is False
    assert form.fields['admin'].value is False

    assert form.fields['manages'].raw_data == ['DEF', 'KTH']
    assert form.fields['manages'].parsed_data == ['DEF', 'KTH']
    assert form.fields['manages'].value == ['DEF', 'KTH']

    assert form.fields['a_date'].raw_data == '2014-02-12'
    assert form.fields['a_date'].parsed_data == date(2014, 2, 12)
    assert form.fields['a_date'].value == date(2014, 2, 12)

    assert form.fields['a_time'].raw_data == '01:02:03'
    assert form.fields['a_time'].parsed_data == time(1, 2, 3)
    assert form.fields['a_time'].value == time(1, 2, 3)

    assert form.fields['multi_choice_field'].raw_data == ['a', 'b']
    assert form.fields['multi_choice_field'].parsed_data == ['a', 'b']
    assert form.fields['multi_choice_field'].value == ['a', 'b']
    assert form.fields['multi_choice_field'].is_list
    assert not form.fields['multi_choice_field']._errors
    assert form.fields['multi_choice_field'].rendered_value == 'a, b'

    instance = Struct(contact=Struct())
    form.apply(instance)
    assert instance == Struct(
        contact=Struct(joined=datetime(2014, 12, 12, 1, 2, 3)),
        party='ABC',
        staff=True,
        admin=False,
        username='abc_foo',
        manages=['DEF', 'KTH'],
        a_date=date(2014, 2, 12),
        a_time=time(1, 2, 3),
        not_editable='Some non-editable text',
        multi_choice_field=['a', 'b'],
    )


def test_parse_errors(MyTestForm):  # noqa: N803
    def post_validation(form, **_):
        form.add_error('General snafu')

    form = MyTestForm(
        post_validation=post_validation,
    )
    form = form.bind(
        request=req(
            'get',
            **dict(
                party='foo',
                username='bar_foo',
                joined='foo',
                staff='foo',
                admin='foo',
                a_date='foo',
                a_time='bar',
                multi_choice_field=['q', 'w'],
                **{'-submit': ''},
            ),
        )
    )

    assert form.mode == FULL_FORM_FROM_REQUEST
    assert form.is_valid() is False, form.get_errors()

    assert form._errors == {'General snafu'}

    assert form.fields['party'].parsed_data == 'foo'
    assert form.fields['party']._errors == {'foo not in available choices'}
    assert form.fields['party'].value is None

    assert form.fields['username'].parsed_data == 'bar_foo'
    assert form.fields['username']._errors == {'Username must begin with "foo_"'}
    assert form.fields['username'].value is None

    assert form.fields['joined'].raw_data == 'foo'
    assert_errors_and_matches_reg_exp(
        form.fields['joined']._errors, 'Time data "foo" does not match any of the formats .*'
    )
    assert form.fields['joined'].parsed_data is None
    assert form.fields['joined'].value is None

    assert form.fields['staff'].raw_data == 'foo'
    assert form.fields['staff'].parsed_data is None
    assert form.fields['staff'].value is None

    assert form.fields['admin'].raw_data == 'foo'
    assert form.fields['admin'].parsed_data is None
    assert form.fields['admin'].value is None

    assert form.fields['a_date'].raw_data == 'foo'
    assert_errors_and_matches_reg_exp(
        form.fields['a_date']._errors, 'Time data "foo" does not match any of the formats.*'
    )
    assert form.fields['a_date'].parsed_data is None
    assert form.fields['a_date'].value is None
    assert form.fields['a_date'].rendered_value == form.fields['a_date'].raw_data

    assert form.fields['a_time'].raw_data == 'bar'
    assert_errors_and_matches_reg_exp(
        form.fields['a_time']._errors, 'Time data "bar" does not match any of the formats.*'
    )
    assert form.fields['a_time'].parsed_data is None
    assert form.fields['a_time'].value is None

    assert form.fields['multi_choice_field'].raw_data == ['q', 'w']
    assert_errors_and_matches_reg_exp(
        form.fields['multi_choice_field']._errors, "[qw] not in available choices", count=2
    )
    assert form.fields['multi_choice_field'].parsed_data == ['q', 'w']
    assert form.fields['multi_choice_field'].value is None

    with pytest.raises(AssertionError):
        form.apply(Struct())


def test_post_validation_and_error_checking_initial():
    timeline = []

    def capture_timeline(form):
        timeline.append(
            dict(
                mode=form.mode,
                is_valid=form.is_valid(),
                errors=form.get_errors(),
            )
        )

    def first__post_validation(form, field, **_):
        capture_timeline(form)
        field.add_error('first error')

    def second__post_validation(form, field, **_):
        capture_timeline(form)
        field.add_error('second error')

    class MyForm(Form):
        first = Field(post_validation=first__post_validation)
        second = Field(post_validation=second__post_validation)

    form = MyForm().bind(request=req('get'))
    capture_timeline(form)

    assert timeline == [
        {'mode': 'initials_from_get', 'is_valid': True, 'errors': {}},
        {'mode': 'initials_from_get', 'is_valid': False, 'errors': {'fields': {'first': {'first error'}}}},
        {
            'mode': 'initials_from_get',
            'is_valid': False,
            'errors': {'fields': {'first': {'first error'}, 'second': {'second error'}}},
        },
    ]


def test_post_validation_and_error_checking_full():
    timeline = []

    def capture_timeline(form):
        timeline.append(
            dict(
                mode=form.mode,
                is_valid=form.is_valid(),
                errors=form.get_errors(),
            )
        )

    def first__post_validation(form, field, **_):
        capture_timeline(form)
        field.add_error('first error')

    def second__post_validation(form, field, **_):
        capture_timeline(form)
        field.add_error('second error')

    def form__post_validation(form, **_):
        capture_timeline(form)
        form.add_error('global error')

    class MyForm(Form):
        first = Field(post_validation=first__post_validation)
        second = Field(post_validation=second__post_validation)

        class Meta:
            post_validation = form__post_validation

            @staticmethod
            def actions__submit__post_handler(form, **_):
                return form

    form = MyForm().bind(request=req('post', **{'-submit': '', 'first': 'First', 'second': 'Second'}))
    form.render_to_response()
    capture_timeline(form)

    assert timeline == [
        {'mode': 'full_form_from_request', 'is_valid': True, 'errors': {}},
        {'mode': 'full_form_from_request', 'is_valid': False, 'errors': {'fields': {'first': {'first error'}}}},
        {
            'mode': 'full_form_from_request',
            'is_valid': False,
            'errors': {'fields': {'first': {'first error'}, 'second': {'second error'}}},
        },
        {
            'mode': 'full_form_from_request',
            'is_valid': False,
            'errors': {'fields': {'first': {'first error'}, 'second': {'second error'}}, 'global': {'global error'}},
        },
    ]


def test_initial_from_instance():
    assert (
        Form(
            instance=Struct(a=Struct(b=7)),
            fields__foo=Field(attr='a__b'),
        )
        .bind(
            request=req('get'),
        )
        .fields.foo.initial
        == 7
    )


def test_initial_from_instance_override():
    assert (
        Form(
            instance=Struct(a=Struct(b=7)),
            fields__foo=Field(attr='a__b', initial=11),
        )
        .bind(
            request=req('get'),
        )
        .fields.foo.initial
        == 11
    )


def test_initial_from_instance_is_list():
    form = Form(
        instance=Struct(a=Struct(b=[7])),
        fields__foo=Field(attr='a__b', is_list=True),
    )
    assert form.bind(request=req('get')).fields.foo.initial == [7]


def test_non_editable_from_initial():
    class MyForm(Form):
        foo = Field(
            editable=False,
            initial=':bar:',
        )

    assert ':bar:' in MyForm().bind(request=req('get')).__html__()
    assert ':bar:' in MyForm().bind(request=req('post', **{'-': ''})).__html__()


def test_apply():
    form = Form(
        fields__foo=Field(
            initial=17,
            editable=False,
        ),
    )
    assert form.bind(request=req('get')).apply(Struct()) == Struct(foo=17)


def test_include():
    assert list(Form(fields__foo=Field(include=True)).bind(request=req('get')).fields.keys()) == ['foo']
    assert list(Form(fields__foo=Field(include=False)).bind(request=req('get')).fields.keys()) == []
    assert list(Form(fields__foo=Field(include=None)).bind(request=req('get')).fields.keys()) == []
    assert list(
        Form(fields__foo=Field(include=lambda form, field, **_: True)).bind(request=req('get')).fields.keys()
    ) == ['foo']
    assert (
        list(Form(fields__foo=Field(include=lambda form, field, **_: False)).bind(request=req('get')).fields.keys())
        == []
    )
    assert (
        list(Form(fields__foo=Field(include=lambda form, field, **_: None)).bind(request=req('get')).fields.keys())
        == []
    )


def test_declared_fields():
    form = Form(
        fields=dict(
            foo=Field(include=True),
            bar=Field(include=False),
        ),
    )
    form = form.bind(
        request=req('get'),
    )
    assert list(form.iommi_namespace.get('fields').keys()) == ['foo', 'bar']
    assert list(form.fields.keys()) == ['foo']


def test_non_editable():
    verify_part_html(
        part=Form(
            fields__foo=Field(editable=False, input__attrs__custom=7, initial='11'),
        ),
        find__name='div',
        # language=html
        expected_html="""
            <div>
                <label for="id_foo">Foo</label>
                <input custom="7" disabled="" id="id_foo" name="foo" type="text" value="11"/>
            </div>
        """,
    )


def test_non_editable_textarea():
    verify_part_html(
        part=Form(
            fields__foo=Field.textarea(editable=False),
        ),
        find__name='div',
        # language=html
        expected_html="""
            <div>
                <label for="id_foo">Foo</label>
                <textarea id="id_foo" name="foo" disabled=""></textarea>
            </div>
        """,
    )


def test_non_editable_other_tag():
    verify_part_html(
        part=Form(
            fields__foo=Field(
                editable=False,
                input__attrs__custom=7,
                initial='11',
                non_editable_input__tag='div',
            ),
        ),
        find__name='div',
        # language=html
        expected_html="""
            <div>
                <label for="id_foo">
                    Foo
                </label>
                <div custom="7" id="id_foo" name="foo" type="text">
                    11
                </div>
            </div>
        """,
    )


def test_non_editable_choice():
    form = Form(
        fields__foo=Field.choice(editable=False, choices=['a', 'b', 'c'], initial='b'),
    ).bind(request=req('get'))
    html = form.fields.foo.input.__html__()
    # The select element itself should not have a value attribute (issue #663)
    assert '<select disabled' in html
    assert '<select disabled id="id_foo" name="foo">' in html


def test_editable():
    verify_part_html(
        part=Form(
            fields__foo=Field(input__attrs__custom=7, initial='11'),
        ),
        find__name='div',
        # language=html
        expected_html="""
            <div>
                <label for="id_foo">Foo</label>
                <input custom="7" id="id_foo" name="foo" type="text" value="11"/>
            </div>
        """,
    )


def test_non_editable_form():
    form = Form(
        editable=False,
        instance=Struct(foo=3, bar=4),
        fields=dict(
            foo=Field.integer(),
            bar=Field.integer(editable=False),
        ),
    ).bind(
        request=req('get', foo='1', bar='2'),
    )
    assert form.fields.foo.value == 3
    assert form.fields.bar.value == 4
    assert form.fields.foo.editable is False
    assert form.fields.bar.editable is False


def test_non_editable_form_falsy():
    form = Form(
        editable=0,
        fields__foo=Field(),
    ).bind()
    assert form.fields.foo.editable is False


def test_text_field():
    rendered_form = str(Form(fields__foo=Field.text()).bind(request=req('get')))
    foo = BeautifulSoup(rendered_form, 'html.parser').find(id='id_foo')
    assert foo.name == 'input'
    assert get_attrs(foo, ['type']) == {'type': 'text'}


def test_textarea_field():
    form = Form(fields__foo=Field.textarea(initial='test')).bind(request=req('get'))
    assert form.fields.foo.initial == 'test'
    assert form.fields.foo.value == 'test'
    assert form.fields.foo.rendered_value == 'test'
    rendered_form = str(form)
    foo = BeautifulSoup(rendered_form, 'html.parser').find(id='id_foo')
    assert foo.name == 'textarea', rendered_form
    assert get_attrs(foo, ['type']) == {'type': None}
    assert foo.text == 'test'
    assert 'value="test">' not in rendered_form


def test_input_tag_changed_to_textarea():
    form = Form(fields__foo=Field(initial='test', input__tag='textarea')).bind(request=req('get'))
    rendered_form = str(form)
    foo = BeautifulSoup(rendered_form, 'html.parser').find(id='id_foo')
    assert foo.name == 'textarea', rendered_form
    assert foo.text == 'test'
    assert 'value="test"' not in rendered_form


def test_integer_field():
    assert (
        Form(
            fields__foo=Field.integer(),
        )
        .bind(request=req('get', foo=' 7  '))
        .fields.foo.parsed_data
        == 7
    )

    actual_errors = Form(fields__foo=Field.integer()).bind(request=req('get', foo=' foo  ')).fields.foo._errors
    assert_errors_and_matches_reg_exp(actual_errors, r"Could not convert string to int: foo")


def test_float_field():
    assert Form(fields__foo=Field.float()).bind(request=req('get', foo=' 7.3  ')).fields.foo.parsed_data == 7.3
    assert Form(fields__foo=Field.float()).bind(request=req('get', foo=' foo  ')).fields.foo._errors == {
        "Could not convert string to float: foo"
    }


def test_email_field():
    assert Form(fields__foo=Field.email()).bind(request=req('get', foo=' 5  ')).fields.foo._errors == {
        'Enter a valid email address.'
    }
    assert Form(fields__foo=Field.email()).bind(request=req('get', foo='foo@example.com')).is_valid()


def test_phone_field():
    assert Form(fields__foo=Field.phone_number()).bind(request=req('get', foo=' asdasd  ')).fields.foo._errors == {
        'Please use format +<country code> (XX) XX XX. Example of US number: +1 (212) 123 4567 or +1 212 123 4567'
    }
    assert Form(fields__foo=Field.phone_number()).bind(request=req('get', foo='+1 (212) 123 4567')).is_valid()
    assert Form(fields__foo=Field.phone_number()).bind(request=req('get', foo='+46 70 123 123')).is_valid()


@pytest.mark.parametrize(
    'number, valid',
    [
        ('+1 (212) 123 4567', True),
        ('+1(212)1234567', True),
        ('+1-(212)-123-4567', True),
        ('+1 212 123 4567', True),
        ('+46701234567', True),
        ('+46-70-123-45-67', True),
        ('+1', False),
        ('46 70 123 123', False),
        ('+46 70  123 123', False),
        ('+46 70 123 123 ext 4', False),
        ('+46 (70 123 123', False),
        ('+46 70 123 123-', False),
    ],
)
def test_phone_number_is_valid(number, valid):
    assert bool(phone_number_is_valid(number)[0]) == valid


def test_phone_number_is_valid_does_not_take_exponential_time():
    # The time doubled with every digit of a number like this, and was seconds for this one
    start = perf_counter()
    assert not phone_number_is_valid('+1' + '1' * 28 + 'x')[0]
    assert perf_counter() - start < 1

    # Only after the check above: with exponential time this one would never finish
    assert not phone_number_is_valid('+1' + '1' * 10000 + 'x')[0]


def test_render_template_string():
    form = Form(fields__foo=Field(_name='foo', template=Template('{{ field.value }} {{ field.display_name }}')))
    form = form.bind(request=req('get', foo='7'))
    assert form.fields.foo.__html__() == '7 Foo'


def test_render_template():
    assert '<form' in Form(fields__foo=Field()).bind(request=req('get', foo='7')).__html__()


def test_render_on_dunder_html():
    form = Form(fields__foo=Field()).bind(request=req('get', foo='7'))
    assert remove_csrf(form.__html__()) == remove_csrf(form.__html__())  # used by jinja2


def test_render_attrs():
    assert (
        str(Form(fields__foo=Field(attrs={'foo': '1'})).bind(request=req('get', foo='7')).fields.foo.attrs)
        == ' foo="1"'
    )
    assert str(Form(fields__foo=Field()).bind(request=req('get', foo='7')).fields.foo.attrs) == ''
    assert render_attrs(dict(foo='"foo"')) == ' foo="&quot;foo&quot;"'


def test_render_attrs_new_style():
    assert (
        str(Form(fields__foo=Field(_name='foo', attrs__foo='1')).bind(request=req('get', foo='7')).fields.foo.attrs)
        == ' foo="1"'
    )
    assert str(Form(fields__foo=Field(_name='foo')).bind(request=req('get', foo='7')).fields.foo.attrs) == ''


def test_render_attrs_bug_with_curly_brace():
    assert render_attrs(dict(foo='{foo}')) == ' foo="{foo}"'


def test_getattr_path():
    assert getattr_path(Struct(a=1), 'a') == 1
    assert getattr_path(Struct(a=Struct(b=2)), 'a__b') == 2
    with pytest.raises(AttributeError):
        getattr_path(Struct(a=2), 'b')

    assert getattr_path(Struct(a=None), 'a__b__c__d') is None


def test_setattr_path():
    assert getattr_path(setattr_path(Struct(a=0), 'a', 1), 'a') == 1
    assert getattr_path(setattr_path(Struct(a=Struct(b=0)), 'a__b', 2), 'a__b') == 2

    with pytest.raises(AttributeError):
        setattr_path(Struct(a=1), 'a__b', 1)


def test_multi_select_with_one_value_only():
    form = Form(
        fields__foo=Field.multi_choice(_name='foo', choices=['a', 'b']),
    )
    assert form.bind(request=req('get', foo=['a'])).fields.foo.value == ['a']


def test_render_misc_attributes():
    class MyForm(Form):
        foo = Field(
            attrs__class=dict(**{'@@@@21@@@@': True}),
            input__attrs__class=dict(**{'###5###': True}),
            label__attrs__class=dict(**{'$$$11$$$': True}),
            help_text='^^^13^^^',
            display_name='***17***',
            attrs__id='$$$$5$$$$$',
        )

    table = MyForm().bind(request=req('get', foo='!!!7!!!')).__html__()
    assert '!!!7!!!' in table
    assert '###5###' in table
    assert '$$$11$$$' in table
    assert '^^^13^^^' in table
    assert '***17***' in table
    assert '@@@@21@@@@' in table
    assert 'id="$$$$5$$$$$"' in table


def test_heading():
    assert '>#foo#</' in Form(fields__heading=Field.heading(display_name='#foo#')).bind(request=req('get')).__html__()


def test_none_title_from_display_name():
    assert Form(fields__foo=Field(display_name=None)).bind(request=req('get')).fields.foo.label is None


def test_info():
    form = Form(fields__foo=Field.info(value='#foo#')).bind(request=req('get'))
    assert form.is_valid() is True, form.get_errors()
    assert '#foo#' in form.__html__()


def test_radio():
    choices = ['a', 'b', 'c']
    form = Form(
        fields__foo=Field.radio(choices=choices),
    )
    form = form.bind(
        request=req('get', foo='a'),
    )
    soup = BeautifulSoup(form.__html__(), 'html.parser')
    items = [x for x in soup.find_all('input') if x.attrs['type'] == 'radio']
    assert len(items) == 3
    assert [x.attrs['value'] for x in items if 'checked' in x.attrs] == ['a']


def test_radio_full_render():
    choices = ['a', 'b', 'c']
    req('get')
    form = Form(
        fields__foo=Field.radio(choices=choices),
    )
    form = form.bind(
        request=req('get', foo='a'),
    )
    first = form.fields.foo.__html__()
    second = form.fields.foo.__html__()
    assert first == second
    verify_part_html(
        part=form.fields.foo,
        # language=html
        expected_html="""
            <div>
                <label for="id_foo">Foo</label>
                <div>
                    <input type="radio" value="a" name="foo" id="id_foo_1" name="foo" checked/>
                    <label for="id_foo_1"> a </label>
                </div>
                <div>
                    <input type="radio" value="b" name="foo" id="id_foo_2" name="foo" />
                    <label for="id_foo_2"> b </label>
                </div>
                <div>
                    <input type="radio" value="c" name="foo" id="id_foo_3" name="foo" />
                    <label for="id_foo_3"> c </label>
                </div>
            </div>
        """,
    )


def test_checkboxes():
    choices = ['a', 'b', 'c']
    form = Form(
        fields__foo=Field.checkboxes(choices=choices),
    )
    form = form.bind(
        request=req('get', foo='a'),
    )
    soup = BeautifulSoup(form.__html__(), 'html.parser')
    items = [x for x in soup.find_all('input') if x.attrs['type'] == 'checkbox']
    assert len(items) == 3
    assert [x.attrs['value'] for x in items if 'checked' in x.attrs] == ['a']


def test_checkboxes_full_render():
    choices = ['a', 'b', 'c']
    req('get')
    form = Form(
        fields__foo=Field.checkboxes(choices=choices),
    )
    form = form.bind(
        request=req('get', foo='a'),
    )
    first = form.fields.foo.__html__()
    second = form.fields.foo.__html__()
    assert first == second
    verify_part_html(
        part=form.fields.foo,
        # language=html
        expected_html="""
            <div>
                <label for="id_foo">Foo</label>
                <div>
                    <input type="checkbox" value="a" name="foo" id="id_foo_1" name="foo" checked/>
                    <label for="id_foo_1"> a </label>
                </div>
                <div>
                    <input type="checkbox" value="b" name="foo" id="id_foo_2" name="foo" />
                    <label for="id_foo_2"> b </label>
                </div>
                <div>
                    <input type="checkbox" value="c" name="foo" id="id_foo_3" name="foo" />
                    <label for="id_foo_3"> c </label>
                </div>
            </div>
        """,
    )


def test_hidden():
    soup = BeautifulSoup(Form(fields__foo=Field.hidden()).bind(request=req('get', foo='1')).__html__(), 'html.parser')
    x = soup.find(id='id_foo')
    assert get_attrs(x, ['type', 'name', 'value']) == dict(type='hidden', name='foo', value='1')


def test_hidden_with_name():
    class MyPage(Page):
        baz = Form(
            fields__foo=Field.hidden(),
            attrs__method='get',
        )

    page = MyPage().bind(request=req('get', **{'foo': '1'}))
    rendered_page = page.__html__()

    assert page.parts.baz._is_bound
    assert page.parts.baz.mode == INITIALS_FROM_GET

    soup = BeautifulSoup(rendered_page, 'html.parser')
    actual = {
        (x.attrs['type'], x.attrs.get('name'), x.attrs['value'])
        for x in soup.find_all('input')
        if x.attrs['type'] == 'hidden'
    }
    expected = {
        ('hidden', 'foo', '1'),
    }

    assert actual == expected


def test_password():
    assert ' type="password" ' in Form(fields__foo=Field.password()).bind(request=req('get', foo='1')).__html__()


def test_password_value_is_never_reflected():
    assert 'supernaut' not in Form(fields__foo=Field.password()).bind(request=req('get', foo='supernaut')).__html__()

    assert 'supernaut' not in Form(fields__foo=Field.password()).bind(request=req('post', **{'foo': 'supernaut', '-': ''})).__html__()


def test_choice_not_required():
    class MyForm(Form):
        foo = Field.choice(required=False, choices=['bar'])

    assert do_post(MyForm.create()).fields.foo.value is None
    assert do_post(MyForm.create(), foo='bar').fields.foo.value == 'bar'
    form = do_post(MyForm.create(), do_post_key_validation=False, baz='bar')
    assert form.fields.foo.value is None

    form = do_post(MyForm.create(), foo='baz')
    assert form.fields.foo.value is None
    assert form.get_errors() == {'fields': {'foo': {'baz not in available choices'}}}


def test_assert_on_bad_key():
    class MyForm(Form):
        foo = Field.choice(required=False, choices=['bar'])

    with pytest.raises(AssertionError):
        do_post(MyForm(), baz='bar')


def test_multi_choice():
    soup = BeautifulSoup(
        Form(fields__foo=Field.multi_choice(choices=['a']))
        .bind(
            request=req('get', foo=['0']),
        )
        .__html__(),
        'html.parser',
    )
    assert [x.attrs['multiple'] for x in soup.find_all('select')] == ['']


@pytest.mark.django
def test_help_text_from_model():
    from tests.models import Foo

    assert (
        Form(
            model=Foo,
            fields__foo=Field.from_model(),
        )
        .bind(
            request=req('get', foo='1'),
        )
        .fields.foo.help_text
        == 'foo_help_text'
    )


@pytest.mark.django_db
def test_display_name_callable():
    from tests.models import Foo

    sentinel = '#### foo ####'
    form = Form(
        auto__model=Foo,
        auto__include=['foo'],
        fields__foo__display_name=lambda **_: sentinel,
    ).bind(request=req('get', foo='1'))
    assert sentinel in form.__html__()


@pytest.mark.django_db
def test_help_text_from_model2():
    from tests.models import Bar, Foo

    # simple integer field
    form = Form(
        auto__model=Foo,
        auto__include=['foo'],
    )
    form = form.bind(
        request=req('get', foo='1'),
    )
    assert list(form.fields.keys()) == ['foo']
    assert form.fields.foo.model_field is Foo._meta.get_field('foo')
    assert form.fields.foo.help_text == 'foo_help_text'

    # foreign key field
    Bar.objects.create(foo=Foo.objects.create(foo=1))
    form = Form(auto__model=Bar, auto__include=['foo']).bind(request=req('get'))
    assert form.fields.foo.help_text == 'bar_help_text'
    assert form.fields.foo.model is Foo


@pytest.mark.django_db
def test_multi_choice_queryset():
    from django.contrib.auth.models import User

    user = User.objects.create(username='foo')
    user2 = User.objects.create(username='foo2')
    user3 = User.objects.create(username='foo3')

    class MyForm(Form):
        foo = Field.multi_choice_queryset(attr=None, choices=User.objects.filter(username=user.username))

    assert [x.pk for x in MyForm().bind(request=req('get')).fields.foo.choices] == [user.pk]
    assert MyForm().bind(request=req('get', foo=smart_str(user2.pk))).fields.foo._errors == {
        f"User matching query does not exist.\n\nQuery kwargs:\n\n    pk: '{user2.pk}'",
    }
    assert MyForm().bind(request=req('get', foo=[smart_str(user2.pk), smart_str(user3.pk)])).fields.foo._errors == {
        f"User matching query does not exist.\n\nQuery kwargs:\n\n    pk: '{user2.pk}'",
        f"User matching query does not exist.\n\nQuery kwargs:\n\n    pk: '{user3.pk}'",
    }

    form = MyForm().bind(request=req('get', foo=[smart_str(user.pk)]))
    assert form.fields.foo._errors == set()
    verify_part_html(
        part=form,
        find__name='select',
        # language=HTML
        expected_html=f"""
            <select class="select2_enhance" data-choices-endpoint="/choices" data-placeholder="" id="id_foo" multiple="" name="foo">
                <option label="foo" selected="selected" value="{user.pk}"> foo </option>
            </select>
        """,
    )


def test_missing_choices():
    with pytest.raises(AssertionError, match='To use Field.choice, you must pass the choices list'):
        Field.choice().refine_done()

    with pytest.raises(AssertionError, match='To use Field.choice, you must pass the choices list'):
        Field.multi_choice().refine_done()

    with pytest.raises(
        AssertionError,
        match='To use Field.choice, you must pass the choices list',
    ):
        Field.choice_queryset().refine_done()


@pytest.mark.django_db
def test_choice_queryset():
    from django.contrib.auth.models import User

    user = User.objects.create(username='foo')
    user2 = User.objects.create(username='foo2')
    User.objects.create(username='foo3')

    class MyForm(Form):
        foo = Field.choice_queryset(attr=None, choices=User.objects.filter(username=user.username))

    assert [x.pk for x in MyForm().bind(request=req('get')).fields.foo.choices] == [user.pk]
    assert MyForm().bind(request=req('get', foo=smart_str(user2.pk))).fields.foo._errors == {
        f"User matching query does not exist.\n\nQuery kwargs:\n\n    pk: '{user2.pk}'"
    }

    form = MyForm().bind(request=req('get', foo=[smart_str(user.pk)]))
    assert form.fields.foo._errors == set()
    verify_part_html(
        part=form,
        find__name='select',
        # language=HTML
        expected_html=f"""
            <select class="select2_enhance" data-choices-endpoint="/choices" data-placeholder="" id="id_foo" name="foo">
                <option label="foo" selected="selected" value="{user.pk}"> foo </option>
            </select>
        """,
    )


@pytest.mark.django_db
def test_choice_queryset_do_not_cache():
    from django.contrib.auth.models import User

    user = User.objects.create(username='foo')

    class MyForm(Form):
        foo = Field.choice_queryset(attr=None, choices=User.objects.all(), template='iommi/form/choice.html')

    # There is just one user, check that we get it
    form = MyForm().bind(request=req('get'))
    assert form.fields.foo._errors == set()

    verify_part_html(
        part=form,
        find__name='select',
        # language=html
        expected_html=f"""
            <select class="select2_enhance" id="id_foo" name="foo">
                <option value="{user.pk}"> foo </option>
            </select>
        """,
    )

    # Now create a new queryset, check that we get two!
    user2 = User.objects.create(username='foo2')
    form = MyForm().bind(request=req('get'))
    assert form.fields.foo._errors == set()
    verify_part_html(
        part=form,
        find__name='select',
        # language=html
        expected_html=f"""
            <select class="select2_enhance" id="id_foo" name="foo">
                <option value="{user.pk}"> foo </option>
                <option value="{user2.pk}"> foo2 </option>
            </select>
        """,
    )


@pytest.mark.django_db
def test_choice_queryset_do_not_look_up_by_default():
    from django.contrib.auth.models import User

    user = User.objects.create(username='foo')

    class MyForm(Form):
        foo = Field.choice_queryset(attr=None, choices=User.objects.all())

    form = MyForm().bind(request=req('get'))
    assert form.fields.foo._errors == set()

    # The list should be empty because options are retrieved via ajax when needed
    verify_part_html(
        part=form,
        find__name='select',
        # language=HTML
        expected_html="""
            <select class="select2_enhance" data-choices-endpoint="/choices" data-placeholder="" id="id_foo" name="foo">
            </select>
        """,
    )
    assert form.fields.foo.input.template is not None

    # Now check that it renders the selected value
    form = MyForm(fields__foo__initial=user).bind(request=req('get'))
    assert form.fields.foo.value == user
    assert form.fields.foo._errors == set()

    assert form.fields.foo.input.template is not None

    # language=HTML
    verify_part_html(
        part=form,
        find__name='select',
        # language=HTML
        expected_html=f"""
            <select class="select2_enhance" data-choices-endpoint="/choices" data-placeholder="" id="id_foo" name="foo">
                <option label="foo" selected="selected" value="{user.pk}"> foo </option>
            </select>
        """,
    )


@pytest.mark.django
def test_field_from_model():
    from tests.models import Foo

    class FooForm(Form):
        foo = Field.from_model()

        class Meta:
            model = Foo

    assert FooForm().bind(request=req('get', foo='1')).fields.foo.value == 1
    assert not FooForm().bind(request=req('get', foo='asd')).is_valid()


@pytest.mark.django
def test_fields_from_model():
    class TestForm(Form):
        f_float = Field.from_model()

        class Meta:
            auto__model = FormFromModelTest
            auto__include = ['f_int']

    assert list(keys(TestForm().bind().fields)) == ['f_int', 'f_float']


@pytest.mark.django_db
def test_field_from_model_foreign_key_choices():
    from tests.models import Bar, Foo

    foo = Foo.objects.create(foo=1)
    foo2 = Foo.objects.create(foo=2)
    Bar.objects.create(foo=foo)
    Bar.objects.create(foo=foo2)

    class FooForm(Form):
        class Meta:
            model = Bar

        # Choices is a lambda here to avoid Field.field_choice_queryset grabbing the model from the queryset object
        foo = Field.from_model(choices=lambda form, field, **_: Foo.objects.all())

    assert list(FooForm().bind(request=req('get')).fields.foo.choices) == list(Foo.objects.all())
    form = FooForm().bind(request=req('post', foo=str(foo2.pk)))
    bar = Bar()
    form.apply(bar)
    bar.save()
    assert bar.foo == foo2
    assert Bar.objects.get(pk=bar.pk).foo == foo2


@pytest.mark.django_db
def test_field_validate_foreign_key_does_not_exist():
    from tests.models import FieldFromModelForeignKeyTest, Foo

    foo = Foo.objects.create(foo=17)
    assert Foo.objects.count() == 1

    class MyForm(Form):
        class Meta:
            fields = Form.fields_from_model(model=FieldFromModelForeignKeyTest)

    assert MyForm().bind(request=req('post', foo_fk=foo.pk)).is_valid() is True
    assert MyForm().bind(request=req('post', foo_fk=foo.pk + 1)).is_valid() is False


@pytest.mark.django
def test_form_default_fields_from_model():
    from tests.models import Foo

    class FooForm(Form):
        class Meta:
            fields = Form.fields_from_model(model=Foo)
            fields__bar = Field.text(attr=None)

    assert set(FooForm().bind(request=req('get')).fields.keys()) == {'foo', 'bar'}
    assert FooForm().bind(request=req('get', foo='1')).fields.foo.value == 1
    assert not FooForm().bind(request=req('get', foo='asd')).is_valid()


@pytest.mark.django
@pytest.mark.filterwarnings("ignore:Model 'tests.foomodel' was already registered")
def test_field_from_model_required():
    from django.db.models import Model, TextField

    class FooModel(Model):
        a = TextField(blank=True, null=True)
        b = TextField(blank=True, null=False)
        c = TextField(blank=False, null=True)
        d = TextField(blank=False, null=False)

    fields = Form(auto__model=FooModel).bind().fields
    assert not fields.a.required
    assert not fields.b.required
    assert not fields.c.required
    assert fields.d.required

    # Conf overrides default
    assert Form(auto__model=FooModel, fields__a__required=True).bind().fields.a.required
    assert not Form(auto__model=FooModel, fields__d__required=False).bind().fields.d.required


@pytest.mark.django
@pytest.mark.filterwarnings("ignore:Model 'tests.foomodel' was already registered")
def test_field_from_model_label():
    from django.db.models import Model, TextField

    class FieldFromModelModel(Model):
        a = TextField(verbose_name='FOOO bar FOO')

    assert Form(fields__x=Field.from_model(FieldFromModelModel, 'a')).bind().fields.x.display_name == 'FOOO bar FOO'
    # With the model on the form the field resolves against it, so no arguments to `from_model`:
    assert Form(model=FieldFromModelModel, fields__a=Field.from_model()).bind().fields.a.display_name == 'FOOO bar FOO'


# NOTE: The `test_deprecated_style_from_model_*` tests below exercise the *legacy* way of calling
# `from_model()` — passing the model (and field name / model_field) directly to `from_model`. This
# is NOT the idiomatic way anymore: prefer putting the model on the container
# (`Form(model=X, fields__foo=Field.from_model())`) and letting the field resolve lazily against
# it. These tests only exist to guarantee the old calling conventions keep working.


@pytest.mark.django_db
def test_deprecated_style_from_model_positional_model_and_field_name():
    from tests.models import Foo

    field = Form(fields__foo=Field.from_model(Foo, 'foo')).bind().fields.foo
    assert field.model_field is Foo._meta.get_field('foo')
    assert field.help_text == 'foo_help_text'


@pytest.mark.django_db
def test_deprecated_style_from_model_keyword_model_and_field_name():
    from tests.models import Foo

    field = Form(fields__foo=Field.from_model(model=Foo, model_field_name='foo')).bind().fields.foo
    assert field.model_field is Foo._meta.get_field('foo')
    assert field.help_text == 'foo_help_text'


@pytest.mark.django
def test_deprecated_style_from_model_explicit_model_field():
    from django.db.models import CharField

    from tests.models import Foo

    field = Form(
        fields__x=Field.from_model(model=Foo, model_field=CharField(null=True, blank=False)),
    ).bind().fields.x
    assert field.parse_empty_string_as_none is True


@pytest.mark.django_db
def test_deprecated_style_from_model_dunder_path():
    from tests.models import Bar

    field = Form(fields__baz=Field.from_model(Bar, 'foo__foo')).bind().fields.baz
    assert field.attr == 'foo__foo'
    assert field.help_text == 'foo_help_text'


@pytest.mark.django_db
def test_deprecated_style_from_model_declarative_without_model_on_form():
    from tests.models import Foo

    # No `model` on the form; the field carries the model itself.
    class MyForm(Form):
        foo = Field.from_model(Foo, 'foo')

    assert MyForm().bind(request=req('get', foo='1')).fields.foo.value == 1


@pytest.mark.django_db
def test_form_from_model_valid_form():
    from tests.models import FormFromModelTest

    assert [
        x.value
        for x in values(
            Form(
                auto__model=FormFromModelTest,
                auto__include=['f_int', 'f_float', 'f_bool'],
            )
            .bind(
                request=req('get', f_int='1', f_float='1.1', f_bool='true'),
            )
            .fields
        )
    ] == [1, 1.1, True]


@pytest.mark.django_db
def test_form_from_model_error_message_include():
    from tests.models import FormFromModelTest

    with pytest.raises(AssertionError) as e:
        Form(auto__model=FormFromModelTest, auto__include=['does_not_exist', 'f_float']).bind(request=None)

    assert (
        str(e.value)
        == 'You can only include fields that exist on the model: does_not_exist specified but does not exist\n'
        'Existing fields:\n'
        '    f_bool\n'
        '    f_file\n'
        '    f_float\n'
        '    f_int\n'
        '    f_int_excluded\n'
        '    id\n'
        '    pk'
    )


@pytest.mark.django_db
def test_form_from_model_error_message_exclude():
    from tests.models import FormFromModelTest

    with pytest.raises(AssertionError) as e:
        Form(auto__model=FormFromModelTest, auto__exclude=['does_not_exist', 'f_float']).bind(request=None)

    assert (
        str(e.value)
        == 'You can only exclude fields that exist on the model: does_not_exist specified but does not exist\n'
        'Existing fields:\n'
        '    f_bool\n'
        '    f_file\n'
        '    f_float\n'
        '    f_int\n'
        '    f_int_excluded\n'
        '    id\n'
        '    pk'
    )


@pytest.mark.django
def test_form_from_model_invalid_form():
    from tests.models import FormFromModelTest

    actual_errors = [
        x._errors
        for x in values(
            Form(
                auto__model=FormFromModelTest,
                auto__exclude=['f_int_excluded'],
            )
            .bind(
                request=req('get', f_int='1.1', f_float='true', f_bool='asd', f_file='foo'),
            )
            .fields
        )
    ]

    assert len(actual_errors) == 4
    assert {'Could not convert string to float: true'} in actual_errors
    assert {'asd is not a valid boolean value'} in actual_errors
    assert {"Could not convert string to int: 1.1"} in actual_errors or {
        "Could not convert string to int: u1.1"
    } in actual_errors


@pytest.mark.django
def test_field_from_model_supports_all_types():
    from django.db.models import fields

    from tests.models import Foo

    not_supported = []
    blacklist = {
        'Field',
        'NullBooleanField',
        'BinaryField',
        'IPAddressField',
        'DurationField',
    }
    field_type_names = [x for x in dir(fields) if x.endswith('Field') and x not in blacklist]

    for name in field_type_names:
        field_type = getattr(fields, name)
        try:
            Field.from_model(model=Foo, model_field=field_type())
        except AssertionError:  # pragma: no cover
            not_supported.append(name)

    assert not_supported == []


@pytest.mark.django
def test_field_from_model_blank_handling():
    from django.db.models import CharField

    from tests.models import Foo

    subject = Form(fields__x=Field.from_model(model=Foo, model_field=CharField(null=True, blank=False))).bind().fields.x
    assert True is subject.parse_empty_string_as_none

    subject = Form(fields__x=Field.from_model(model=Foo, model_field=CharField(null=False, blank=True))).bind().fields.x
    assert False is subject.parse_empty_string_as_none


@pytest.mark.django
def test_overriding_parse_empty_string_as_none_in_shortcut():
    from django.db.models import CharField

    from tests.models import Foo

    s = Shortcut(
        call_target=Field.text,
        parse_empty_string_as_none='foo',
    )
    # test overriding parse_empty_string_as_none
    x = reify_conf(
        member_from_model(
            cls=Field,
            model=Foo,
            model_field=CharField(blank=True),
            factory_lookup={CharField: s},
            factory_lookup_register_function=register_field_factory,
            related_factory_lookup={},
            related_multiple_factory_lookup={},
            defaults_factory=field_defaults_factory,
        )
    ).refine_done()

    assert 'foo' == x.parse_empty_string_as_none


@pytest.mark.django_db
def test_field_from_model_foreign_key():
    from django.db.models import QuerySet

    from tests.models import FieldFromModelForeignKeyTest, Foo

    Foo.objects.create(foo=2)
    Foo.objects.create(foo=3)
    Foo.objects.create(foo=5)

    class MyForm(Form):
        class Meta:
            model = FieldFromModelForeignKeyTest

        c = Field.from_model(model_field_name='foo_fk')

    form = MyForm().bind(request=req('get'))
    choices = form.fields.c.choices
    assert isinstance(choices, QuerySet)
    assert set(choices) == set(Foo.objects.all())


@pytest.mark.django_db
def test_field_from_model_foreign_key_limit_choices_to():
    from tests.models import Foo, LimitChoicesToFKTest

    Foo.objects.create(foo=2)
    b = Foo.objects.create(foo=3)
    c = Foo.objects.create(foo=5)

    class MyForm(Form):
        class Meta:
            model = LimitChoicesToFKTest

        foo_fk = Field.from_model()

    form = MyForm().bind(request=req('get'))
    assert set(form.fields.foo_fk.choices) == {b, c}


@pytest.mark.django_db
def test_field_from_model_many_to_many_limit_choices_to():
    from tests.models import Foo, LimitChoicesToM2MTest

    Foo.objects.create(foo=2)
    b = Foo.objects.create(foo=3)
    c = Foo.objects.create(foo=5)

    class MyForm(Form):
        class Meta:
            model = LimitChoicesToM2MTest

        foo_m2m = Field.from_model()

    form = MyForm().bind(request=req('get'))
    assert set(form.fields.foo_m2m.choices) == {b, c}


@pytest.mark.django_db
def test_field_from_model_foreign_key_to_proxy_model():
    from tests.models import FKToFooProxyTest, Foo

    class MyForm(Form):
        class Meta:
            model = FKToFooProxyTest

        foo_fk = Field.from_model()

    form = MyForm().bind(request=req('get'))
    assert form.fields.foo_fk.choices.model is Foo


@pytest.mark.django_db
def test_field_from_model_many_to_many():
    from django.db.models import QuerySet

    from tests.models import FieldFromModelManyToManyTest, Foo

    Foo.objects.create(foo=2)
    b = Foo.objects.create(foo=3)
    c = Foo.objects.create(foo=5)

    class MyForm(Form):
        class Meta:
            model = FieldFromModelManyToManyTest

        foo_many_to_many = Field.from_model()

    form = MyForm().bind(request=req('get'))
    choices = form.fields.foo_many_to_many.choices

    assert isinstance(choices, QuerySet)
    assert set(choices) == set(Foo.objects.all())
    m2m = FieldFromModelManyToManyTest.objects.create()
    assert set(MyForm(instance=m2m).bind(request=req('get')).fields.foo_many_to_many.initial) == set()
    m2m.foo_many_to_many.add(b)
    assert set(MyForm(instance=m2m).bind(request=req('get')).fields.foo_many_to_many.initial) == {b}
    m2m.foo_many_to_many.add(c)
    assert set(MyForm(instance=m2m).bind(request=req('get')).fields.foo_many_to_many.initial) == {b, c}


@pytest.mark.django_db
def test_field_from_model_many_to_many_editable():
    from django.db.models import QuerySet

    from tests.models import FieldFromModelManyToManyTest, Foo

    Foo.objects.create(foo=2)

    class MyForm(Form):
        class Meta:
            model = FieldFromModelManyToManyTest

        foo_many_to_many = Field.from_model()
        foo_many_to_many_read_only = Field.from_model(model_field_name='foo_many_to_many', editable=False)

    form = MyForm().bind(request=req('get'))
    choices = form.fields.foo_many_to_many.choices
    read_only_choices = form.fields.foo_many_to_many_read_only.choices

    assert isinstance(choices, QuerySet)
    assert isinstance(read_only_choices, QuerySet)


@pytest.mark.django_db
def test_field_from_model_many_to_one_foreign_key():
    from tests.models import Bar

    assert set(
        Form(auto__model=Bar)
        .bind(
            request=req('get'),
        )
        .fields.keys()
    ) == {'foo'}


@pytest.mark.django
def test_register_field_factory():
    from tests.models import FooField, RegisterFieldFactoryTest

    register_field_factory(FooField, factory=lambda **kwargs: Field(extra__from_factory='yes'))

    # A factory may return a Field instance directly; it is resolved when the Form is refined.
    field = Form(model=RegisterFieldFactoryTest, fields__foo=Field.from_model()).bind().fields.foo
    assert field.extra.from_factory == 'yes'


@pytest.mark.django
def test_register_field_factory_disallow_non_dict_non_field():
    from tests.models import FooField, RegisterFieldFactoryTest

    register_field_factory(FooField, factory=lambda **kwargs: 7)

    with pytest.raises(AssertionError) as e:
        Form(model=RegisterFieldFactoryTest, fields__foo=Field.from_model()).bind()

    assert str(e.value) == 'Factories must return a configuration dict or an instance of Field. Got int: "7"'


def shortcut_test(shortcut, raw_and_parsed_data_tuples, normalizing=None, is_list=False):
    if normalizing is None:
        normalizing = []

    def test_empty_string_data():
        form = Form(
            fields__foo=shortcut(
                required=False,
            ),
        )
        form = form.bind(request=req('get', foo=''))
        assert not form.get_errors()
        assert form.fields.foo.value in (None, [])
        assert form.fields.foo.rendered_value == ''

    def test_empty_data():
        form = Form(
            fields__foo=shortcut(
                required=False,
            ),
        )
        form = form.bind(request=req('get'))
        assert not form.get_errors()
        assert form.fields.foo.value in (None, [])

    def test_editable_false():
        for _, initial in raw_and_parsed_data_tuples:
            form = Form(
                fields__foo=shortcut(required=False, initial=initial, editable=False),
            )
            form = form.bind(request=req('get', foo='asdasasd'))
            assert not form.get_errors()
            assert form.fields.foo.value is initial

    def test_editable_false_list():
        for _, initial in raw_and_parsed_data_tuples:
            form = Form(
                fields__foo=shortcut(required=False, initial=[initial], editable=False),
            )
            form = form.bind(request=req('get', foo='asdasasd'))
            assert not form.get_errors()
            assert form.fields.foo.value == [initial]

    def test_roundtrip_from_initial_to_raw_string():
        for raw, initial in raw_and_parsed_data_tuples:
            form = Form(
                fields__foo=shortcut(required=True, initial=initial),
            )
            form = form.bind(request=req('get'))
            assert not form.get_errors()
            f = form.fields.foo
            assert not f.is_list
            assert initial == f.value
            assert raw == f.rendered_value, 'Roundtrip failed'

    def test_roundtrip_from_initial_to_raw_string_list():
        for raw, initial in raw_and_parsed_data_tuples:
            form = Form(
                fields__foo=shortcut(required=True, initial=initial),
            )
            form = form.bind(request=req('get'))
            assert not form.get_errors()
            f = form.fields.foo
            assert f.initial == initial
            assert f.is_list
            assert f.value == initial
            assert ', '.join([str(x) for x in raw]) == f.rendered_value, 'Roundtrip failed'

    def test_roundtrip_from_raw_string_to_initial():
        for raw, initial in raw_and_parsed_data_tuples:
            form = Form(
                fields__foo=shortcut(
                    required=True,
                ),
            )
            form = form.bind(request=req('get', foo=raw))
            assert not form.get_errors(), 'input: %s' % raw
            f = form.fields.foo
            assert f.raw_data == raw
            assert f.value == initial
            if f.is_list:
                if initial:
                    assert [type(x) for x in f.value] == [type(x) for x in initial]
            else:
                assert type(f.value) == type(initial)

    def test_normalizing():
        for non_normalized, normalized in normalizing:
            form = Form(
                fields__foo=shortcut(
                    required=True,
                ),
            )
            form = form.bind(request=req('get', foo=non_normalized))
            assert not form.get_errors()
            assert form.fields.foo.rendered_value == normalized

    def test_parse():
        for raw, parsed in raw_and_parsed_data_tuples:
            form = Form(
                fields__foo=shortcut(
                    required=True,
                ),
            )
            form = form.bind(request=req('get', foo=raw))
            assert not form.get_errors(), 'input: %s' % raw
            f = form.fields.foo
            assert f.raw_data == raw
            if parsed is None and f.is_list:
                parsed = []
            assert f.parsed_data == parsed

    test_roundtrip_from_raw_string_to_initial()
    test_empty_string_data()
    test_empty_data()
    test_normalizing()
    test_parse()

    if is_list:
        test_roundtrip_from_initial_to_raw_string_list()
        test_editable_false_list()
    else:
        test_roundtrip_from_initial_to_raw_string()
        test_editable_false()


def test_datetime():
    shortcut_test(
        Field.datetime,
        raw_and_parsed_data_tuples=[
            ('2001-02-03 12:13:14', datetime(2001, 2, 3, 12, 13, 14)),
        ],
        normalizing=[
            ('2001-02-03 12:13', '2001-02-03 12:13:00'),
            ('2001-02-03 12', '2001-02-03 12:00:00'),
        ],
    )


def test_date():
    shortcut_test(
        Field.date,
        raw_and_parsed_data_tuples=[
            ('2001-02-03', date(2001, 2, 3)),
        ],
    )


def test_time():
    shortcut_test(
        Field.time,
        raw_and_parsed_data_tuples=[
            ('12:34:56', time(12, 34, 56)),
        ],
        normalizing=[
            ('2:34:56', '02:34:56'),
        ],
    )


def test_integer():
    shortcut_test(
        Field.integer,
        raw_and_parsed_data_tuples=[
            ('123', 123),
        ],
        normalizing=[
            ('00123', '123'),
        ],
    )


def test_float():
    shortcut_test(
        Field.float,
        raw_and_parsed_data_tuples=[
            ('123.0', 123.0),
            ('123.123', 123.123),
        ],
        normalizing=[
            ('123', '123.0'),
            ('00123', '123.0'),
            ('00123.123', '123.123'),
        ],
    )


def test_multi_choice_shortcut():
    shortcut_test(
        Namespace(
            call_target=Field.multi_choice,
            choices=['a', 'b', 'c'],
        ),
        is_list=True,
        raw_and_parsed_data_tuples=[
            (['b', 'c'], ['b', 'c']),
            ([], None),
        ],
    )


def test_choice_shortcut():
    shortcut_test(
        Namespace(
            call_target=Field.choice,
            choices=[1, 2, 3],
        ),
        raw_and_parsed_data_tuples=[
            ('1', 1),
        ],
    )


def test_render_custom():
    sentinel = '!!custom!!'
    assert (
        sentinel
        in Form(fields__foo=Field(initial='not sentinel value', render_value=lambda form, field, value, **_: sentinel))
        .bind(request=req('get'))
        .__html__()
    )


def test_boolean_initial_true():
    fields = dict(
        foo=Field.boolean(initial=True),
        bar=Field(required=False),
    )

    def submit(form, **_):
        pass  # pragma: no cover

    form = Form(fields=fields).bind(request=req('get'))
    assert form.fields.foo.value is True

    # If there are arguments, but not for key foo it means checkbox for foo has been unchecked.
    # Field foo should therefore be false.
    form = Form(fields=fields, actions__submit__post_handler=submit).bind(
        request=RequestFactory().get('/', dict(bar='baz', **{'-submit': ''}))
    )
    assert form.fields.foo.value is False

    form = Form(fields=fields, actions__submit__post_handler=submit).bind(
        request=RequestFactory().get('/', dict(foo='on', bar='baz', **{'-submit': ''}))
    )
    assert form.fields.foo.value is True


def test_file():
    class FooForm(Form):
        foo = Field.file(required=False)

    file_data = '1'
    fake_file = StringIO(file_data)
    fake_file.name = "test.jpg"

    form = FooForm().bind(request=req('post', foo=fake_file))
    instance = Struct(foo=None)
    assert form.is_valid() is True, form.get_errors()
    form.apply(instance)
    assert instance.foo.file.getvalue() == b'1'

    # Non-existent form entry should not overwrite data
    form = FooForm(fields__foo__initial=instance.foo).bind(request=req('post', foo=''))
    assert form.is_valid(), form.get_errors()
    form.apply(instance)
    assert instance.foo.file.getvalue() == b'1'

    form = FooForm(fields__foo__initial=instance.foo).bind(request=req('post'))
    assert form.is_valid(), form.get_errors()
    form.apply(instance)
    assert instance.foo.file.getvalue() == b'1'

    # uploading new file
    fake_file_2 = StringIO(file_data)
    fake_file_2.name = "test_2.pdf"
    form = FooForm(fields__foo__initial=instance.foo).bind(request=req(
        'post',
        delete__foo=instance.foo.name,  # cannot "delete" new file
        foo=fake_file_2
    ))
    assert form.is_valid(), form.get_errors()
    form.apply(instance)
    assert instance.foo.name == 'test_2.pdf'

    # deleting file value
    form = FooForm(fields__foo__initial=instance.foo).bind(request=req('post', delete__foo=instance.foo.name))
    assert form.is_valid(), form.get_errors()
    form.apply(instance)
    assert instance.foo is None


@pytest.mark.django
def test_file_no_roundtrip():
    class FooForm(Form):
        foo = Field.file(is_valid=lambda **_: (False, 'invalid!'))

    fake_file = BytesIO(b'binary_content_here')

    form = FooForm().bind(request=req('post', foo=fake_file))
    assert form.is_valid() is False, form.get_errors()
    assert 'binary_content_here' not in form.__html__()


@pytest.mark.django
def test_file_rendering():
    form = Form.create(
        auto__model=AttachmentModel,
        fields__file__call_target__attribute = 'file'
    )

    verify_part_html(
        part=form,
        # language=HTML
        expected_html="""
            <form action="" enctype="multipart/form-data" method="post">
                <input name="_iommi_default_action" type="hidden" value="-submit"/>
                <h1>Create attachment model</h1>
                <div class="file_field" data-iommi-extended-file-field="" data-iommi-extended-file-loading-icon="/static/images/iommi-icons/spinner.svg" data-iommi-extended-file-thumb-height="100" data-iommi-extended-file-thumb-width="100" data-iommi-extended-file-with-thumbs="">
                    <label for="id_file">File</label>
                    <div class="file_input_wrapper" data-iommi-extended-file-input-wrapper="">
                        <input id="id_file" name="file" type="file" value=""/>
                    </div>
                    <div class="file_items" data-iommi-extended-file-items-wrapper="">
                    </div>
                    <template data-iommi-extended-file-item-template="">
                        <div class="file_field_item" data-iommi-extended-file-item="">
                            <span class="file_icon file_icon--{file_type}">
                                <span class="file_thumb" data-iommi-extended-file-thumb="" style="--iommi-image-thumb-bg: url('{file_blob}')">
                                </span>
                            </span>
                            <span class="file_name">{file_name}</span>
                            <span class="file_size">{file_size}</span>
                            <button class="btn_file_delete" data-iommi-delete-confirm-text="Do you really want to delete this file?" data-iommi-extended-file-delete="" title="Delete" type="button">
                                <span></span>
                            </button>
                        </div>
                    </template>
                </div>
                <div class="links">
                    <button accesskey="s" name="-submit">Create</button>
                </div>
            </form>
        """,
    )


@pytest.mark.django
def test_dropfile_rendering():
    form = Form.create(
        auto__model=AttachmentModel,
        fields__file__call_target__attribute='dropfile',
    )

    verify_part_html(
        part=form,
        # language=HTML
        expected_html="""
            <form action="" enctype="multipart/form-data" method="post">
                <input name="_iommi_default_action" type="hidden" value="-submit"/>
                <h1>Create attachment model</h1>
                <div class="file_field" data-iommi-extended-file-field="" data-iommi-extended-file-loading-icon="/static/images/iommi-icons/spinner.svg" data-iommi-extended-file-thumb-height="100" data-iommi-extended-file-thumb-width="100" data-iommi-extended-file-with-thumbs="">
                    <label for="id_file">File</label>
                    <div class="file_input_wrapper" data-iommi-extended-file-input-wrapper="">
                        <label class="file_drop_zone" data-iommi-extended-file-drop-zone="">
                            Drop file here, or click to upload.
                            <input id="id_file" name="file" type="file" value=""/>
                        </label>
                    </div>
                    <div class="file_items" data-iommi-extended-file-items-wrapper="">
                    </div>
                    <template data-iommi-extended-file-item-template="">
                        <div class="file_field_item" data-iommi-extended-file-item="">
                            <span class="file_icon file_icon--{file_type}">
                                <span class="file_thumb" data-iommi-extended-file-thumb="" style="--iommi-image-thumb-bg: url('{file_blob}')">
                                </span>
                            </span>
                            <span class="file_name">{file_name}</span>
                            <span class="file_size">{file_size}</span>
                            <button class="btn_file_delete" data-iommi-delete-confirm-text="Do you really want to delete this file?" data-iommi-extended-file-delete="" title="Delete" type="button">
                                <span></span>
                            </button>
                        </div>
                    </template>
                </div>
                <div class="links">
                    <button accesskey="s" name="-submit">Create</button>
                </div>
            </form>
        """,
    )


@pytest.mark.django
def test_dropimage_rendering():
    form = Form.create(
        auto__model=AttachmentModel,
        fields__file__call_target__attribute='dropimage',
    )

    verify_part_html(
        part=form,
        # language=HTML
        expected_html="""
            <form action="" enctype="multipart/form-data" method="post">
                <input name="_iommi_default_action" type="hidden" value="-submit"/>
                <h1>Create attachment model</h1>
                <div class="file_field" data-iommi-extended-file-field="" data-iommi-extended-file-loading-icon="/static/images/iommi-icons/spinner.svg" data-iommi-extended-file-thumb-height="100" data-iommi-extended-file-thumb-width="100" data-iommi-extended-file-with-thumbs="">
                    <label for="id_file">File</label>
                    <div class="file_input_wrapper" data-iommi-extended-file-input-wrapper="">
                        <label class="file_drop_zone" data-iommi-extended-file-drop-zone="">
                            Drop file here, or click to upload.
                            <input id="id_file" name="file" type="file" value=""/>
                        </label>
                    </div>
                    <div class="file_items" data-iommi-extended-file-items-wrapper="">
                    </div>
                    <template data-iommi-extended-file-item-template="">
                        <div class="file_field_item" data-iommi-extended-file-item="">
                            <span class="file_icon file_icon--{file_type}">
                                <span class="file_thumb" data-iommi-extended-file-thumb="" style="--iommi-image-thumb-bg: url('{file_blob}')">
                                </span>
                            </span>
                            <span class="file_name">{file_name}</span>
                            <span class="file_size">{file_size}</span>
                            <button class="btn_file_delete" data-iommi-delete-confirm-text="Do you really want to delete this file?" data-iommi-extended-file-delete="" title="Delete" type="button">
                                <span></span>
                            </button>
                        </div>
                    </template>
                </div>
                <div class="links">
                    <button accesskey="s" name="-submit">Create</button>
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

    class FileForm(Form):
        class Meta:
            auto__model = AttachmentModel
            auto__include = ['file']
            fields__file__call_target__attribute = 'dropfile'

    form = FileForm.create().bind(request=req('post', file=uploaded_file, **{'-submit': ''}))
    assert form.is_valid()
    form.render_to_response()

    attachment = form.instance

    assert attachment is not None
    assert attachment.file.name == 'test.txt'

    # edit form rendering:
    attachment.refresh_from_db()

    form = FileForm.edit(auto__instance=attachment).bind(request=req('get'))

    verify_part_html(
        part=form,
        # language=HTML
        expected_html="""
            <form action="" enctype="multipart/form-data" method="post">
                <input name="_iommi_default_action" type="hidden" value="-submit"/>
                <h1>Edit attachment model</h1>
                <div class="file_field" data-iommi-extended-file-field="" data-iommi-extended-file-loading-icon="/static/images/iommi-icons/spinner.svg" data-iommi-extended-file-thumb-height="100" data-iommi-extended-file-thumb-width="100" data-iommi-extended-file-with-thumbs="">
                    <label for="id_file">File</label>
                    <div class="file_input_wrapper hidden" data-iommi-extended-file-input-wrapper="">
                        <label class="file_drop_zone" data-iommi-extended-file-drop-zone="">
                            Drop file here, or click to upload.
                            <input id="id_file" name="file" type="file" value="test.txt"/>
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
                            <span class="file_icon file_icon--{file_type}">
                                <span class="file_thumb" data-iommi-extended-file-thumb="" style="--iommi-image-thumb-bg: url('{file_blob}')"></span>
                            </span>
                            <span class="file_name">{file_name}</span>
                            <span class="file_size">{file_size}</span>
                            <button class="btn_file_delete" data-iommi-delete-confirm-text="Do you really want to delete this file?" data-iommi-extended-file-delete="" title="Delete" type="button">
                                <span></span>
                            </button>
                        </div>
                    </template>
                </div>
                <div class="links">
                    <button accesskey="s" name="-submit">Save</button>
                </div>
            </form>
        """,
    )

    # edit - keep file if no new uploaded
    form = FileForm.edit(auto__instance=attachment).bind(request=req('post', **{'-submit': ''}))
    assert form.is_valid()
    form.render_to_response()

    attachment = form.instance

    assert attachment is not None
    assert attachment.file.name == 'test.txt'

    # edit - upload new file
    uploaded_new_file = SimpleUploadedFile(
        "other_test.txt",
        b"this is cool",
        content_type="text/plain"
    )
    form = FileForm.edit(auto__instance=attachment).bind(request=req('post', file=uploaded_new_file, **{'-submit': ''}))
    assert form.is_valid()
    form.render_to_response()

    attachment = form.instance

    assert attachment is not None
    assert attachment.file.name == 'other_test.txt'

    # deleting file
    form = FileForm.edit(auto__instance=attachment).bind(request=req('post', delete__file=attachment.file.name, **{'-submit': ''}))
    assert form.is_valid()
    form.render_to_response()

    form.instance.refresh_from_db()

    assert form.instance is not None
    assert isinstance(form.instance.file, FieldFile) and not form.instance.file.name


@pytest.mark.django
def test_mode_full_form_from_request():
    class FooForm(Form):
        foo = Field(required=True)
        bar = Field(required=True)
        baz = Field.boolean(initial=True)

        class Meta:
            @staticmethod
            def actions__submit__post_handler(form, **_):
                pass  # pragma: no cover

    # empty POST
    form = FooForm().bind(request=req('post', **{'-submit': ''}))
    assert form.is_valid() is False, form.get_errors()
    assert form._errors == set()
    assert form.fields.foo._errors == {'This field is required'}
    assert form.fields['bar']._errors == {'This field is required'}
    assert form.fields['baz']._errors == set()  # not present in POST request means false

    form = FooForm().bind(
        request=req(
            'post',
            **{
                'foo': 'x',
                'bar': 'y',
                'baz': 'false',
                '-submit': '',
            },
        )
    )
    assert form.is_valid() is True, form.get_errors()
    assert form.fields['baz'].value is False

    # all params in GET
    form = FooForm().bind(request=req('get', **{'-submit': ''}))
    assert form.is_valid() is False, form.get_errors()
    assert form.fields.foo._errors == {'This field is required'}
    assert form.fields['bar']._errors == {'This field is required'}
    assert form.fields['baz']._errors == set()  # not present in POST request means false

    form = FooForm().bind(
        request=req(
            'get',
            **{
                'foo': 'x',
                'bar': 'y',
                'baz': 'on',
                '-submit': '',
            },
        )
    )
    assert not form._errors
    assert not form.fields.foo._errors

    assert form.is_valid() is True, form.get_errors()


def test_mode_initials_from_get():
    class FooForm(Form):
        foo = Field(required=True)
        bar = Field(required=True)
        baz = Field.boolean(initial=True)

    # empty GET
    form = FooForm().bind(request=req('get'))
    assert form.is_valid() is True, form.get_errors()

    # initials from GET
    form = FooForm().bind(request=req('get', foo='foo_initial'))
    assert form.is_valid() is True, form.get_errors()
    assert form.fields.foo.value == 'foo_initial'

    assert form.fields.foo._errors == set()
    assert form.fields['bar']._errors == set()
    assert form.fields['baz']._errors == set()


def test_form_errors_function():
    class MyForm(Form):
        foo = Field(is_valid=lambda **_: (False, 'field error'))

        class Meta:
            @staticmethod
            def actions__submit__post_handler(form, **_):
                pass  # pragma: no cover

    def post_validation(form, **_):
        form.add_error('global error')

    form = MyForm(
        post_validation=post_validation,
    )
    assert form.bind(request=req('post', **{'-submit': '', 'foo': 'asd'})).get_errors() == {
        'global': {'global error'},
        'fields': {'foo': {'field error'}},
    }


@pytest.mark.django
@pytest.mark.filterwarnings("ignore:Model 'tests.foomodel' was already registered")
def test_null_field_factory():
    from django.db import models

    class ShouldBeNullField(models.Field):
        pass

    class NullFieldFactoryModel(models.Model):
        should_be_null = ShouldBeNullField()
        foo = models.IntegerField()

    register_field_factory(ShouldBeNullField, factory=None)

    form = Form(auto__model=NullFieldFactoryModel).bind(request=req('get'))
    assert list(form.fields.keys()) == ['foo']


@override_settings(DEBUG=True)
@pytest.mark.django_db
@pytest.mark.filterwarnings("ignore:Model 'tests.foomodel' was already registered")
def test_choice_queryset_ajax_attrs_direct():
    from django.contrib.auth.models import User

    User.objects.create(username='foo')
    user2 = User.objects.create(username='bar')

    class MyForm(Form):
        username = Field.choice_queryset(choices=User.objects.all().order_by('username'))
        not_returning_anything = Field.integer()

    form = MyForm()
    form = form.bind(request=req('get'))
    actual = perform_ajax_dispatch(root=form, path='/fields/username/endpoints/choices', value='ar')
    assert actual == {
        'results': [{'id': user2.pk, 'text': smart_str(user2)}],
        'pagination': {'more': False},
        'page': 1,
    }

    with pytest.raises(InvalidEndpointPathException):
        perform_ajax_dispatch(root=form, path='/fields/not_returning_anything', value='ar')


@pytest.mark.django_db
@pytest.mark.filterwarnings("ignore:Model 'tests.foomodel' was already registered")
@pytest.mark.filterwarnings("ignore:Pagination may yield inconsistent results")
def test_choice_queryset_ajax_attrs_foreign_key():
    from django.contrib.auth.models import User
    from django.db import models
    from django.db.models import CASCADE

    class ChoiceQuerySetAjaxAttrsForeignKeyModel(models.Model):
        user = models.ForeignKey(User, on_delete=CASCADE)

    User.objects.create(username='foo')
    user2 = User.objects.create(username='bar')

    form = Form(auto__model=ChoiceQuerySetAjaxAttrsForeignKeyModel).bind(request=req('get'))
    actual = perform_ajax_dispatch(root=form, path='/fields/user/endpoints/choices', value='ar')

    assert actual == {
        'results': [{'id': user2.pk, 'text': smart_str(user2)}],
        'pagination': {'more': False},
        'page': 1,
    }


@pytest.mark.django_db
@pytest.mark.filterwarnings("ignore:Model 'tests.foomodel' was already registered")
@pytest.mark.filterwarnings("ignore:Pagination may yield inconsistent results")
def test_choice_queryset_ajax_one_past_the_end():
    from django.contrib.auth.models import User
    from django.db import models
    from django.db.models import CASCADE

    class ChoiceQuerySetAjaxOnePastTheEndModel(models.Model):
        user = models.ForeignKey(User, on_delete=CASCADE)

    form = Form(auto__model=ChoiceQuerySetAjaxOnePastTheEndModel).bind(request=req('get', page=2))
    actual = perform_ajax_dispatch(root=form, path='/fields/user/endpoints/choices', value='ar')

    assert actual == {
        'results': [],
        'pagination': {'more': False},
        'page': 2,
    }


@override_settings(DEBUG=True)
def test_ajax_namespacing():
    class MyForm(Form):
        foo = Field(
            endpoints__bar__func=lambda **_: 'bar',
            endpoints__baaz__func=lambda **_: 'baaz',
        )

    request = req('get')
    form = MyForm()
    form = form.bind(request=request)
    assert 'bar' == perform_ajax_dispatch(root=form, path='/fields/foo/endpoints/bar', value='ar')
    assert 'baaz' == perform_ajax_dispatch(root=form, path='/fields/foo/endpoints/baaz', value='ar')


@override_settings(DEBUG=True)
def test_ajax_config_and_validate():
    class MyForm(Form):
        foo = Field()
        bar = Field(post_validation=lambda field, **_: field.add_error('FAIL'))

    request = req('get')
    form = MyForm()
    form = form.bind(request=request)
    assert dict(
        name='foo',
    ) == perform_ajax_dispatch(root=form, path='/fields/foo/endpoints/config', value=None)

    assert dict(valid=True, errors=[]) == perform_ajax_dispatch(
        root=form, path='/fields/foo/endpoints/validate', value='new value'
    )

    assert dict(valid=False, errors=['FAIL']) == perform_ajax_dispatch(
        root=form, path='/fields/bar/endpoints/validate', value='new value'
    )


@override_settings(DEBUG=True)
def test_custom_endpoint():
    class MyForm(Form):
        class Meta:
            @staticmethod
            def endpoints__foo__func(value, **_):
                return 'foo' + value

    form = MyForm()
    form = form.bind(request=None)
    assert 'foobar' == perform_ajax_dispatch(root=form, path='/foo', value='bar')


def test_render_with_action():
    class MyForm(Form):
        bar = Field()

        class Meta:
            def actions__submit__post_handler(**_):
                pass  # pragma: no cover

    verify_part_html(
        part=MyForm(),
        # language=HTML
        expected_html="""
            <form action="" enctype="multipart/form-data" method="post">
                <input name="_iommi_default_action" type="hidden" value="-submit"/>
                <div>
                    <label for="id_bar"> Bar </label>
                    <input id="id_bar" name="bar" type="text" value="">
                </div>
                <div class="links">
                    <button accesskey="s" name="-submit">Submit</button>
                </div>
            </form>
        """,
    )


def test_render_without_actions():
    class MyForm(Form):
        bar = Field()

    verify_part_html(
        part=MyForm(),
        # language=HTML
        expected_html="""
            <form action="" enctype="multipart/form-data" method="post">
                <div>
                    <label for="id_bar"> Bar </label>
                    <input id="id_bar" name="bar" type="text" value="">
                </div>
            </form>
        """,
    )


def test_bool_parse():
    for t in ['1', 'true', 't', 'yes', 'y', 'on']:
        assert bool_parse(t) is True

    for f in ['0', 'false', 'f', 'no', 'n', 'off']:
        assert bool_parse(f) is False


def test_decimal_parse():
    assert decimal_parse(string_value='1') == Decimal(1)

    with pytest.raises(ValidationError) as e:
        decimal_parse(string_value='asdasd')

    assert e.value.messages == ["Invalid literal for Decimal: u'asdasd'"] or e.value.messages == [
        "Invalid literal for Decimal: 'asdasd'"
    ]


def test_url_parse():
    assert url_parse(string_value='https://foo.example') == 'https://foo.example'

    with pytest.raises(ValidationError) as e:
        url_parse(string_value='asdasd')

    assert e.value.messages == ['Enter a valid URL.']

    test_form = Form(fields__url=Field.url(required=False)).bind(request=req('get'))
    assert url_parse(string_value='', field=test_form.fields.url) == ''

    with pytest.raises(ValidationError) as e2:
        url_parse(string_value='')

    assert e2.value.messages == ['Enter a valid URL.']


def test_email_parse():
    assert email_parse(string_value='someone@example.com') == 'someone@example.com'
    assert email_parse(string_value='sOmEone@exaMple.Com') == 'someone@example.com'

    with pytest.raises(ValidationError) as e:
        email_parse(string_value='asdasd')

    assert e.value.messages == ['Enter a valid email address.']

    test_form = Form(fields__email=Field.email(required=False)).bind(request=req('get'))
    assert email_parse(string_value='', field=test_form.fields.email) == ''

    with pytest.raises(ValidationError) as e2:
        email_parse(string_value='')

    assert e2.value.messages == ['Enter a valid email address.']


def test_render_temlate_none():
    # noinspection PyTypeChecker
    assert render_template(request=None, template=None, context=None) == ''


def test_render_template_template_object():
    assert (
        render_template(request=req('get'), context=dict(a='1'), template=Template(template_string='foo {{a}} bar'))
        == 'foo 1 bar'
    )


def test_include_prevents_read_from_instance():
    class MyForm(Form):
        foo = Field(include=False)

    MyForm(instance=object()).bind(request=req('get'))


def test_choice_post_validation_not_overwritten():
    def my_post_validation(**_):
        raise Exception('foobar')

    class MyForm(Form):
        foo = Field.choice(post_validation=my_post_validation, choices=[1, 2, 3])

    with pytest.raises(Exception) as e:
        MyForm().bind(request=req('get'))

    assert str(e.value) == 'foobar'


def test_choice_post_validation_chains_empty_choice_when_required_false():
    class MyForm(Form):
        foo = Field.choice(required=False, choices=[1, 2, 3])

    form = MyForm().bind(request=req('get'))

    assert list(form.fields.foo.choice_tuples) == [
        (
            None,
            '',
            form.fields.foo.empty_label,
            True,
            0,
        ),
        (1, '1', '1', False, 1),
        (2, '2', '2', False, 2),
        (3, '3', '3', False, 3),
    ]


def test_choice_parse_empty_string_as_none():
    form = Form(
        fields__foo=Field.choice(
            choices=["foo", "bar"],
            choice_display_name_formatter=lambda choice, **_: choice.title(),
        )
    ).bind()
    assert choice_parse(form, form.fields.foo, '') is None

    form = Form(
        fields__foo=Field.choice(
            choices=["foo", "bar"],
            choice_display_name_formatter=lambda choice, **_: choice.title(),
            parse_empty_string_as_none=False,
        )
    ).bind()
    assert choice_parse(form, form.fields.foo, '') == ''


def test_instance_set_earlier_than_evaluate_is_called():
    class MyForm(Form):
        foo = Field(initial=lambda form, **_: form.instance)

    MyForm()


@pytest.mark.django_db
def test_auto_field_not_included_by_default():
    from tests.models import Foo

    form = Form(auto__model=Foo).bind(request=req('get'))
    assert 'id' not in form.fields


@pytest.mark.django_db
def test_not_registered_custom_field():
    from tests.models import NotRegisteredCustomFieldModel

    with pytest.raises(AssertionError) as e:
        Form(auto__model=NotRegisteredCustomFieldModel).bind(request=req('get'))

    assert (
        str(e.value) == 'No factory for NotRegisteredCustomFieldModel.custom_field of type CustomField.\n'
        'Register a factory with register_factory or register_field_factory, you can also register one that '
        'returns `None` to not handle this field type.'
    )


@pytest.mark.django_db
def test_auto_field_possible_to_show():
    from tests.models import Foo

    form = Form(auto__model=Foo, fields__id__include=True).bind(request=req('get'))
    assert 'id' in form.fields


def test_initial_set_earlier_than_evaluate_is_called():
    class MyForm(Form):
        foo = Field(extra_evaluated__bar=lambda field, **_: field.initial)

    assert 17 == MyForm(instance=Struct(foo=17)).bind(request=req('get')).fields.foo.extra_evaluated.bar


@pytest.mark.django_db
def test_field_from_model_path_minimal():
    from tests.models import Bar

    class FooForm(Form):
        baz = Field.from_model(model_field_name='foo__foo', help_text='another help text')

        class Meta:
            model = Bar

    assert FooForm().bind(request=req('get', baz='1')).fields.baz.attr == 'foo__foo'


@pytest.mark.django_db
def test_field_from_model_path():
    from tests.models import Bar

    class FooForm(Form):
        baz = Field.from_model(model_field_name='foo__foo', help_text='another help text')

        class Meta:
            model = Bar

    assert FooForm().bind(request=req('get', baz='1')).fields.baz.attr == 'foo__foo'
    assert FooForm().bind(request=req('get', baz='1')).fields.baz._name == 'baz'
    assert FooForm().bind(request=req('get', baz='1')).fields.baz.value == 1
    assert FooForm().bind(request=req('get', baz='1')).fields.baz.help_text == 'another help text'
    assert not FooForm().bind(request=req('get', baz='asd')).is_valid()
    fake = Struct(foo=Struct(foo='1'))
    assert FooForm(instance=fake).bind(request=req('get')).fields.baz.initial == '1'
    assert FooForm(instance=fake).bind(request=req('get')).fields.baz.parse is int_parse


@pytest.mark.django_db
def test_field_from_model_subtype():
    from django.db import models

    class Foo(models.IntegerField):
        pass

    class FromModelSubtype(models.Model):
        foo = Foo()

    result = Form(model=FromModelSubtype, fields__foo=Field.from_model()).bind().fields.foo

    assert result.parse is int_parse


@pytest.mark.django_db
def test_create_members_from_model_path():
    from tests.models import Bar, Foo

    class BarForm(Form):
        foo_foo = Field.from_model(
            model_field_name='foo__foo',
        )

    bar = Bar.objects.create(foo=Foo.objects.create(foo=7))
    form = BarForm(auto__instance=bar).bind(request=req('get'))

    assert form.fields.foo_foo.attr == 'foo__foo'
    assert form.fields.foo_foo._name == 'foo_foo'
    assert form.fields.foo_foo.model_field is Foo._meta.get_field('foo')
    assert form.fields.foo_foo.help_text == 'foo_help_text'


@pytest.mark.django_db
def test_create_members_from_model_path_via_include():
    from tests.models import Bar, Foo

    bar = Bar.objects.create(foo=Foo.objects.create(foo=7))
    form = Form(
        auto__instance=bar,
        auto__include=['foo__foo'],
    ).bind(request=req('get'))

    assert form.fields.foo_foo.attr == 'foo__foo'
    assert form.fields.foo_foo._name == 'foo_foo'
    assert form.fields.foo_foo.model_field is Foo._meta.get_field('foo')
    assert form.fields.foo_foo.help_text == 'foo_help_text'


@pytest.mark.django
def test_namespaces_do_not_call_in_templates():
    from django.template import RequestContext

    def raise_always():
        assert False  # pragma: no cover as the test is that this doesn't fire!

    assert Template('{{ foo }}').render(RequestContext(None, dict(foo=Namespace(call_target=raise_always))))


@pytest.mark.django
def test_choice_queryset_error_message_for_automatic_model_extraction():
    with pytest.raises(AssertionError) as e:
        Field.choice_queryset(choices=[])

    assert (
        str(e.value)
        == 'The convenience feature to automatically get the parameter model set only works for QuerySet instances'
    )


def test_datetime_parse():
    assert datetime_parse('2001-02-03 12') == datetime(2001, 2, 3, 12)

    assert datetime_parse('2001-02-03T12:45') == datetime(2001, 2, 3, 12, 45)

    with time_machine.travel('2001-02-03 12:13:14', tick=False):
        assert datetime_parse('now') == datetime(2001, 2, 3, 12, 13, 14)

    with time_machine.travel('2001-02-03 12:13:14', tick=False):
        assert datetime_parse('-2d') == datetime(2001, 2, 1, 12, 13, 14)

    bad_date = '091223'
    with pytest.raises(ValidationError) as e:
        datetime_parse(bad_date)

    formats = ', '.join('"%s"' % x for x in datetime_iso_formats)
    expected = f'Time data "{bad_date}" does not match any of the formats "now", {formats}, and is not a relative date like "2d" or "2 weeks ago"'
    actual = e.value.message
    assert actual == expected


@override_settings(USE_TZ=True, TIME_ZONE="Europe/Prague")
def test_datetime_render_value():
    form = Form(
        fields__foo=Field.datetime(initial=timezone.make_aware(datetime(2020, 1, 2, 3, 4, 5))),
    ).bind(request=None)

    assert form.fields.foo.rendered_value == '2020-01-02 03:04:05'

    form = Form(
        fields__foo=Field.datetime(
            initial=datetime(2020, 1, 2, 3, 4, 5),
            extra_evaluated__is_tz_aware=lambda **_: False,
        )
    ).bind(request=None)

    assert form.fields.foo.rendered_value == '2020-01-02 03:04:05'


@pytest.mark.django_db
def test_from_model_with_inheritance():
    from tests.models import FromModelWithInheritanceTest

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

    form = MyForm(
        auto__model=FromModelWithInheritanceTest,
    )
    form.bind(request=req('get'))

    assert was_called == {
        'MyField.float': 1,
    }


@pytest.mark.django_db
def test_from_model_override_field():
    from tests.models import FormFromModelTest

    form = Form(
        auto__model=FormFromModelTest,
        fields__f_float=Field(_name='f_float'),
    )
    form = form.bind(request=req('get'))
    assert form.fields.f_float.parse is not float_parse


def test_field_merge():
    form = Form(
        fields__foo={},
        instance=Struct(foo=1),
    )
    form = form.bind(request=req('get'))
    assert len(form.fields) == 1
    assert form.fields.foo._name == 'foo'
    assert form.fields.foo.value == 1


def test_override_doesnt_stick():
    class MyForm(Form):
        foo = Field()

    form = MyForm(fields__foo__include=False).bind(request=req('get'))
    assert len(form.fields) == 0

    form2 = MyForm().bind(request=req('get'))
    assert len(form2.fields) == 1


def test_override_shenanigans():
    class MyForm(Form):
        foo = Field()

    form = MyForm(fields__foo=Field.integer()).bind(request=req('get'))
    assert form.fields.foo.parse is int_parse

    form = MyForm(fields__foo__extra__hello=True).bind(request=req('get'))
    assert form.fields.foo.extra.hello is True


def test_dunder_name_for_column():
    class FooForm(Form):
        class Meta:
            model = Bar

        foo = Field()
        foo__a = Field()

    with pytest.raises(AssertionError) as e:
        FooForm().bind(request=None)

    assert (
        str(e.value)
        == "Don't specify nested attrs using the field name. You lose the ability to include more config from other places. Pick another name and give the path as attr instead"
    )


def test_help_text_for_boolean_tristate():
    form = Form(auto__model=BooleanFromModelTestModel)
    form = form.bind(request=req('get'))
    assert '$$$$' in str(form)


def test_boolean_tristate_parsing():
    assert boolean_tristate__parse(string_value='') is None
    assert boolean_tristate__parse(string_value='1') is True
    assert boolean_tristate__parse(string_value='0') is False


@pytest.mark.django_db
def test_all_field_shortcuts():
    class MyFancyField(Field):
        class Meta:
            extra__fancy = True

    class MyFancyForm(Form):
        class Meta:
            member_class = MyFancyField

    all_shortcut_names = keys(
        get_members(
            cls=MyFancyField,
            member_class=Shortcut,
            is_member=is_shortcut,
        )
    )

    config = {f'fields__field_of_type_{t}__call_target__attribute': t for t in all_shortcut_names}

    type_specifics = Namespace(
        fields__field_of_type_choice__choices=[],
        fields__field_of_type_choice_searchable__choices=[],
        fields__field_of_type_multi_choice__choices=[],
        fields__field_of_type_radio__choices=[],
        fields__field_of_type_checkboxes__choices=[],
        fields__field_of_type_choice_queryset__choices=TFoo.objects.none(),
        fields__field_of_type_multi_choice_queryset__choices=TFoo.objects.none(),
        fields__field_of_type_many_to_many__model_field=TBaz.foo.field,
        fields__field_of_type_related__model_field=TBar.foo.field,
        fields__field_of_type_related__model=TBar,
        fields__field_of_type_foreign_key__model_field=TBar.foo.field,
        fields__field_of_type_foreign_key__model=TBar,
        fields__field_of_type_related_multiple__model_field=TFoo.tbar_set.field,
        fields__field_of_type_related_multiple__model=TFoo,
        fields__field_of_type_foreign_key_reverse__model_field=TFoo.tbar_set.field,
        fields__field_of_type_foreign_key_reverse__model=TFoo,
        fields__field_of_type_many_to_many_reverse__model_field=TFoo.tbar_set.field,
        fields__field_of_type_many_to_many_reverse__model=TFoo,
        fields__field_of_type_info__value='dummy information',
        fields__field_of_type_hardcoded__parsed_data='dummy information',
    )

    form = MyFancyForm(**config, **type_specifics).bind(request=req('get'))

    for name, field in items(form.fields):
        assert field.extra.get('fancy'), name


def test_shortcut_to_subclass():
    class MyField(Field):
        @classmethod
        @with_defaults
        def my_shortcut(cls, **kwargs):
            return cls(**kwargs)  # pragma: no cover: we aren't testing that this shortcut is implemented correctly

    assert isinstance(MyField.my_shortcut(), MyField)

    class MyField(Field):
        @classmethod
        @with_defaults
        def choices(cls, **kwargs):
            return cls(**kwargs)  # pragma: no cover: we aren't testing that this shortcut is implemented correctly

    field = MyField.choice(choices=[]).refine_done()
    assert isinstance(field, MyField)
    assert field.empty_label == '---'


def test_multi_choice_choice_tuples():
    class MyForm(Form):
        foo = Field.multi_choice(
            choices=list('abc'),
            initial=list('b'),
        )

    assert MyForm().bind().fields.foo.choice_tuples == [
        ('a', 'a', 'a', False, 1),
        ('b', 'b', 'b', True, 2),
        ('c', 'c', 'c', False, 3),
    ]


def test_multi_choice_choice_tuples_empty_initial():
    class MyForm(Form):
        foo = Field.multi_choice(
            choices=list('abc'),
            initial=[],
        )

    assert MyForm().bind().fields.foo.choice_tuples == [
        ('a', 'a', 'a', False, 1),
        ('b', 'b', 'b', False, 2),
        ('c', 'c', 'c', False, 3),
    ]


def test_form_h_tag():
    assert '<h1>$$$</h1>' in Form(title='$$$').bind(request=req('get')).__html__()
    assert '<b>$$$</b>' in Form(title='$$$', h_tag__tag='b').bind(request=req('get')).__html__()
    assert '<b>$$$</b>' in Form(h_tag=html.b('$$$')).bind(request=req('get')).__html__()
    assert 'None' not in Form(h_tag=None).bind(request=req('get')).__html__()
    assert 'None' not in Form(h_tag__include=False).bind(request=req('get')).__html__()


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_render_create_object():
    form = Form.create(
        auto__model=CreateOrEditObjectTest,
    )
    form = form.bind(request=req('get'))
    response = form.__html__(render__call_target=lambda **kwargs: kwargs)
    assert response['context']['csrf_token']

    form = Form.create(
        auto__model=CreateOrEditObjectTest,
        fields__f_int__initial=1,
        fields__f_float__initial=lambda form, field, **_: 2,
        template='<template name>',
    ).bind(
        request=req('get'),
    )
    response = form.__html__(
        render__context={'foo': 'FOO'},
        render__foobarbaz='render__foobarbaz',
        render__call_target=lambda **kwargs: kwargs,
    )

    assert response['context']['foo'] == 'FOO'
    assert response['context']['csrf_token']
    assert response['foobarbaz'] == 'render__foobarbaz'
    assert response['template'] == '<template name>'
    assert form.mode is INITIALS_FROM_GET
    assert form.fields['f_int'].initial == 1
    assert form.fields['f_int']._errors == set()
    assert form.fields['f_int'].value == 1
    assert form.fields['f_float'].initial == 2
    assert form.fields['f_float'].value == 2
    assert form.fields['f_bool'].value is None
    assert set(form.fields.keys()) == {'f_int', 'f_float', 'f_bool', 'f_foreign_key', 'f_many_to_many'}


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_create_object():
    a_foo = Foo.objects.create(foo=7)
    form = Form.create(
        auto__model=CreateOrEditObjectTest,
    )

    target_marker = form.bind(
        request=req('get'),
    ).actions.submit.own_target_marker()

    form = form.bind(
        request=req(
            'post',
            **{
                'f_int': '3',
                'f_float': '5.1',
                'f_bool': 'True',
                'f_foreign_key': str(a_foo.pk),
                'f_many_to_many': [str(a_foo.pk)],
                target_marker: '',
            },
        ),
    )
    response = form.render_to_response()
    assert form._request_data
    instance = CreateOrEditObjectTest.objects.get()
    assert instance is not None
    assert instance.f_int == 3
    assert instance.f_float == 5.1
    assert instance.f_bool is True
    assert response.status_code == 302
    assert response['Location'] == '../'


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_create_object_callbacks():
    a_foo = Foo.objects.create(foo=7)
    invoked = []

    def pre_save_all_but_related_fields(**_):
        invoked.append('pre_save_all_but_related_fields')

    def on_save_all_but_related_fields(**_):
        invoked.append('on_save_all_but_related_fields')

    def pre_save(**_):
        invoked.append('pre_save')

    def on_save(form, instance, **_):
        # validate that the arguments are what we expect
        assert form.instance is instance
        assert isinstance(instance, CreateOrEditObjectTest)
        assert instance.pk is not None
        invoked.append('on_save')

    def new_instance(form, **_):
        invoked.append('new_instance')
        return form.model(f_bool=True)

    form = Form.create(
        auto__model=CreateOrEditObjectTest,
        auto__exclude=['f_bool'],
        extra__pre_save_all_but_related_fields=pre_save_all_but_related_fields,
        extra__on_save_all_but_related_fields=on_save_all_but_related_fields,
        extra__pre_save=pre_save,
        extra__on_save=on_save,
        extra__new_instance=new_instance,
    )

    target_marker = form.bind(
        request=req('get'),
    ).actions.submit.own_target_marker()

    form.bind(
        request=req(
            'post',
            **{
                'f_int': '3',
                'f_float': '5.1',
                'f_foreign_key': str(a_foo.pk),
                'f_many_to_many': [str(a_foo.pk)],
                target_marker: '',
            },
        ),
    ).render_to_response()

    instance = CreateOrEditObjectTest.objects.get()
    assert instance is not None
    assert instance.f_bool is True

    assert invoked == [
        'new_instance',
        'pre_save_all_but_related_fields',
        'on_save_all_but_related_fields',
        'pre_save',
        'on_save',
    ]


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_edit_object():
    a_foo = Foo.objects.create(foo=7)
    instance = CreateOrEditObjectTest.objects.create(f_int=3, f_float=5.1, f_bool=True, f_foreign_key=a_foo)
    instance.save()

    request = req('get')
    form = Form.edit(
        auto__instance=instance,
    )
    form = form.bind(request=request)
    response = form.__html__(
        render=lambda **kwargs: kwargs,
    )
    assert form.get_errors() == {}
    assert form.fields['f_int'].value == 3
    assert form.fields['f_float'].value == 5.1
    assert form.fields['f_bool'].value is True
    assert response['context']['csrf_token']

    request = req(
        'POST',
        **{
            'f_int': '7',
            'f_float': '11.2',
            'f_foreign_key': str(a_foo.pk),
            'f_many_to_many': [],
            '-submit': '',
            # Not sending a parameter in a POST is the same thing as false
        },
    )
    form = Form.edit(
        auto__instance=instance,
    )
    form = form.bind(request=request)
    assert form.mode == FULL_FORM_FROM_REQUEST
    response = form.render_to_response()
    assert form.is_valid(), form.get_errors()
    assert response.status_code == 302

    assert response['Location'] == '../../'

    instance.refresh_from_db()
    assert instance is not None
    assert instance.f_int == 7
    assert instance.f_float == 11.2
    assert not instance.f_bool

    # edit again, to check redirect
    form = Form.edit(
        auto__instance=instance,
    )
    form = form.bind(request=request)
    response = form.render_to_response()
    assert response.status_code == 302
    assert response['Location'] == '../../'


def test_next_filled_from_referrer():
    from tests.models import Foo

    request = RequestFactory(HTTP_REFERER='/the/referrer/').get('/')
    request.user = Struct(is_staff=False, is_authenticated=False, is_superuser=False)
    html = Form.create(auto__model=Foo).bind(request=request).__html__()
    assert '<input type="hidden" name="next" value="/the/referrer/">' in html


def test_next_filled_from_get_overrides_referrer():
    from tests.models import Foo

    request = RequestFactory(HTTP_REFERER='/the/referrer/').get('/', dict(next='/explicit/'))
    request.user = Struct(is_staff=False, is_authenticated=False, is_superuser=False)
    html = Form.create(auto__model=Foo).bind(request=request).__html__()
    assert '<input type="hidden" name="next" value="/explicit/">' in html
    # And it should not be duplicated by the generic GET parameter preservation
    assert html.count('name="next"') == 1


def test_next_not_rendered_without_referrer_or_get():
    from tests.models import Foo

    request = RequestFactory().get('/')
    request.user = Struct(is_staff=False, is_authenticated=False, is_superuser=False)
    html = Form.create(auto__model=Foo).bind(request=request).__html__()
    assert 'name="next"' not in html


def test_next_ignores_referrer_pointing_at_current_page():
    from tests.models import Foo

    # The referrer is this same page (e.g. a reload), so it must not be used - redirecting there
    # after save would just dump the user back on the form.
    request = RequestFactory(HTTP_REFERER='http://testserver/foo/create/').get('/foo/create/')
    request.user = Struct(is_staff=False, is_authenticated=False, is_superuser=False)
    html = Form.create(auto__model=Foo).bind(request=request).__html__()
    assert 'name="next"' not in html


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_next_respected_on_redirect():
    from tests.models import Foo

    request = req('post', foo='7', next='/where/i/came/from/', **{'-submit': ''})
    form = Form.create(auto__model=Foo).bind(request=request)
    response = form.render_to_response()
    assert response.status_code == 302
    assert response['Location'] == '/where/i/came/from/'


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_next_unsafe_falls_back_to_default():
    from tests.models import Foo

    request = req('post', foo='7', next='https://evil.example.com/', **{'-submit': ''})
    form = Form.create(auto__model=Foo).bind(request=request)
    response = form.render_to_response()
    assert response.status_code == 302
    assert response['Location'] == '../'


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_next_on_delete_form():
    from tests.models import Foo

    # Delete forms are not editable, but the hidden input is rendered at the form level so it still works.
    foo = Foo.objects.create(foo=7)
    request = RequestFactory(HTTP_REFERER='/the/listing/').get('/')
    request.user = Struct(is_staff=False, is_authenticated=False, is_superuser=False)
    html = Form.delete(auto__instance=foo).bind(request=request).__html__()
    assert '<input type="hidden" name="next" value="/the/listing/">' in html

    request = req('post', next='/the/listing/', **{'-submit': ''})
    response = Form.delete(auto__instance=foo).bind(request=request).render_to_response()
    assert response.status_code == 302
    assert response['Location'] == '/the/listing/'
    with pytest.raises(Foo.DoesNotExist):
        foo.refresh_from_db()


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_edit_object_foreign_related_attribute():
    from tests.models import CreateOrEditObjectTest, Foo

    instance = CreateOrEditObjectTest.objects.create(
        f_foreign_key=Foo.objects.create(
            foo=17,
        ),
        f_int=0,
        f_float=0.0,
        f_bool=False,
    )

    request = req('get')
    form = Form.edit(
        auto__instance=instance,
        auto__include=['f_foreign_key__foo'],
    )

    form = form.bind(request=request)
    response = form.__html__(
        render=lambda **kwargs: kwargs,
    )
    assert form.get_errors() == {}
    assert form.fields['f_foreign_key_foo'].value == 17
    assert response['context']['csrf_token']

    request = req(
        'POST',
        **{
            'f_foreign_key_foo': str(42),
            '-submit': '',
        },
    )
    form = Form.edit(
        auto__instance=instance,
        auto__include=['f_foreign_key__foo'],
    )
    form = form.bind(request=request)
    assert form.mode == FULL_FORM_FROM_REQUEST
    response = form.render_to_response()
    assert response.status_code == 302

    assert response['Location'] == '../../'

    instance.refresh_from_db()
    assert instance is not None
    assert instance.f_foreign_key.foo == 42


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_custom_save():
    instance = CreateOrEditObjectTest.objects.create(
        f_foreign_key=Foo.objects.create(
            foo=21,
        ),
        f_int=0,
        f_float=0.0,
        f_bool=False,
    )

    def extra__save(model_object, **_):
        if isinstance(model_object, CreateOrEditObjectTest):
            model_object.save(update_fields=['f_int'])
        else:
            model_object.save()

    form = Form.edit(
        auto__instance=instance,
        auto__include=['f_int', 'f_float', 'f_bool'],
        extra__save=extra__save,
    )

    form.bind(
        request=req(
            'post',
            **{
                'f_int': '1',
                'f_float': '2.3',
                'f_bool': '1',
                '-submit': '',
            },
        ),
    ).render_to_response()

    instance.refresh_from_db()
    assert instance is not None
    assert instance.f_bool is False
    assert instance.f_float == 0.0
    assert instance.f_int == 1


def test_redirect_default_case():
    sentinel1, sentinel2, sentinel3, sentinel4 = (
        object(),
        "#sentinel#",
        object(),
        object(),
    )
    expected = dict(redirect_to=sentinel2, request=sentinel3, form=sentinel4)

    class FakeHttpResponse(HttpResponseBase):
        # noinspection PyMissingConstructor
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    assert (
        create_or_edit_object_redirect(
            is_create=sentinel1,
            redirect_to=sentinel2,
            redirect=lambda **kwargs: FakeHttpResponse(**kwargs),
            form=Struct(
                iommi_evaluate_parameters=lambda: dict(
                    request=sentinel3,
                    form=sentinel4,
                )
            ),
        ).kwargs
        == expected
    )


def test_redirect_to_with_reverse_lazy():
    sentinel1, sentinel2, sentinel3, sentinel4 = object(), "/dummy/", object(), object()
    expected = dict(redirect_to=sentinel2, request=sentinel3, form=sentinel4)

    class FakeHttpResponse(HttpResponseBase):
        # noinspection PyMissingConstructor
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    assert (
        create_or_edit_object_redirect(
            is_create=sentinel1,
            redirect_to=reverse_lazy("dummy_view"),
            redirect=lambda **kwargs: FakeHttpResponse(**kwargs),
            form=Struct(
                iommi_evaluate_parameters=lambda: dict(
                    request=sentinel3,
                    form=sentinel4,
                )
            ),
        ).kwargs
        == expected
    )


@pytest.mark.django_db
@pytest.mark.parametrize("unique_model", (UniqueConstraintTest, UniqueConstraintAlternativeTest))
def test_unique_constraint_violation(unique_model):
    request = req(
        'post',
        **{
            'f_int': '3',
            'f_float': '5.1',
            'f_bool': 'True',
            '-submit': '',
        },
    )
    form = Form.create(auto__model=unique_model)
    form.bind(request=request).render_to_response()
    assert unique_model.objects.all().count() == 1

    bound_form = form.bind(request=request)
    bound_form.render_to_response()

    assert bound_form.is_valid() is False
    assert bound_form.get_errors() == {
        'global': {'Unique constraint test with this F int, F float and F bool already exists.'}
    }
    assert unique_model.objects.all().count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize("unique_model", (UniqueConstraintTest, UniqueConstraintAlternativeTest))
def test_unique_constraint_violation_edit(unique_model):
    form = Form.create(auto__model=unique_model)
    form.bind(
        request=req('post', f_int='3', f_float='5.1', f_bool='True', **{'-submit': ''}),
    ).render_to_response()

    form.bind(
        request=req('post', f_int='3', f_float='5.1', f_bool='False', **{'-submit': ''}),
    ).render_to_response()

    assert unique_model.objects.all().count() == 2

    instance = unique_model.objects.get(f_bool=False)

    form = Form.edit(auto__instance=instance)
    bound_form = form.bind(
        request=req('post', f_int='3', f_float='5.1', f_bool='True', **{'-submit': ''}),
    )
    bound_form.render_to_response()

    assert bound_form.is_valid() is False
    assert bound_form.get_errors() == {
        'global': {'Unique constraint test with this F int, F float and F bool already exists.'}
    }

    instance.refresh_from_db()
    assert not bool(instance.f_bool)


@pytest.mark.django_db
@pytest.mark.filterwarnings("ignore:Pagination may yield inconsistent results with an unordered")
@override_settings(DEBUG=True)
def test_create_or_edit_object_dispatch():
    from tests.models import Bar, Foo

    f1 = Foo.objects.create(foo=1)
    f2 = Foo.objects.create(foo=2)
    request = req('get', **{DISPATCH_PATH_SEPARATOR + 'choices': ''})

    response = (
        Form.create(
            auto__model=Bar,
            template='<template name>',
        )
        .bind(request=request)
        .render_to_response()
    )
    assert json.loads(response.content) == {
        'results': [
            {"text": str(f1), "id": f1.pk},
            {"text": str(f2), "id": f2.pk},
        ],
        'pagination': {'more': False},
        'page': 1,
    }


@pytest.mark.django_db
def test_create_or_edit_object_validate_unique():
    from tests.models import Baz

    request = req(
        'post',
        **{
            'a': '1',
            'b': '1',
            '-submit': '',
        },
    )

    create_form = Form.create(auto__model=Baz)
    verify_part_html(
        part=create_form,
        # language=HTML
        expected_html="""
            <form action="" enctype="multipart/form-data" method="post">
                <input name="_iommi_default_action" type="hidden" value="-submit"/>
                <h1> Create baz </h1>
                <div>
                    <label for="id_a"> A </label>
                    <input id="id_a" name="a" type="text" value=""/>
                </div>
                <div>
                    <label for="id_b"> B </label>
                    <input id="id_b" name="b" type="text" value=""/>
                </div>
                <div class="links">
                    <button accesskey="s" name="-submit"> Create </button>
                </div>
            </form>
        """,
    )
    response = create_form.bind(request=request).render_to_response()
    assert response.status_code == 302
    assert Baz.objects.filter(a=1, b=1).exists()

    response = create_form.bind(request=request).render_to_response()
    assert response.status_code == 200
    assert 'Baz with this A and B already exists.' in response.content.decode('utf-8')

    request = req(
        'post',
        **{
            'a': '1',
            'b': '2',  # <-- changed from 1
            '-submit': '',
        },
    )
    response = create_form.bind(request=request).render_to_response()
    assert response.status_code == 302
    instance = Baz.objects.get(a=1, b=2)

    edit_form = Form.edit(auto__instance=instance)
    verify_part_html(
        part=edit_form,
        # language=HTML
        expected_html="""
            <form action="" enctype="multipart/form-data" method="post">
                <input name="_iommi_default_action" type="hidden" value="-submit"/>
                <h1> Edit baz </h1>
                <div>
                    <label for="id_a"> A </label>
                    <input id="id_a" name="a" type="text" value="1"/>
                </div>
                <div>
                    <label for="id_b"> B </label>
                    <input id="id_b" name="b" type="text" value="2"/>
                </div>
                <div class="links">
                    <button accesskey="s" name="-submit"> Save </button>
                </div>
            </form>
        """,
    )

    request = req(
        'post',
        **{
            'a': '1',
            'b': '1',  # <-- 1 again
            '-submit': '',
        },
    )
    response = edit_form.bind(request=request).render_to_response()
    assert response.status_code == 200
    assert 'Baz with this A and B already exists.' in response.content.decode('utf-8')


@override_settings(IOMMI_FULL_CLEAN=True)
@pytest.mark.django_db
def test_create_object_calls_model_clean_global_error():
    from tests.models import ModelWithCleanMethod

    form = Form.create(auto__model=ModelWithCleanMethod)
    bound = form.bind(request=req('post', **{'name': 'global-invalid', 'other': '', '-submit': ''}))
    response = bound.render_to_response()
    assert response.status_code == 200
    assert bound.get_errors()['global'] == {'name is globally invalid'}
    assert not ModelWithCleanMethod.objects.exists()


@override_settings(IOMMI_FULL_CLEAN=True)
@pytest.mark.django_db
def test_create_object_calls_model_clean_field_error():
    from tests.models import ModelWithCleanMethod

    form = Form.create(auto__model=ModelWithCleanMethod)
    bound = form.bind(request=req('post', **{'name': 'field-invalid', 'other': '', '-submit': ''}))
    response = bound.render_to_response()
    assert response.status_code == 200
    assert bound.fields.name.get_errors() == {'name is field invalid'}
    assert not ModelWithCleanMethod.objects.exists()


@override_settings(IOMMI_FULL_CLEAN=True)
@pytest.mark.django_db
def test_create_object_passes_model_clean():
    from tests.models import ModelWithCleanMethod

    form = Form.create(auto__model=ModelWithCleanMethod)
    response = form.bind(request=req('post', **{'name': 'fine', 'other': '', '-submit': ''})).render_to_response()
    assert response.status_code == 302
    assert ModelWithCleanMethod.objects.filter(name='fine').exists()


@override_settings(IOMMI_FULL_CLEAN=True)
@pytest.mark.django_db
def test_edit_object_calls_model_clean():
    from tests.models import ModelWithCleanMethod

    instance = ModelWithCleanMethod.objects.create(name='fine')
    form = Form.edit(auto__instance=instance)
    bound = form.bind(request=req('post', **{'name': 'field-invalid', 'other': '', '-submit': ''}))
    response = bound.render_to_response()
    assert response.status_code == 200
    assert bound.fields.name.get_errors() == {'name is field invalid'}
    instance.refresh_from_db()
    assert instance.name == 'fine'


@override_settings(IOMMI_FULL_CLEAN=True)
@pytest.mark.django_db
def test_create_object_model_clean_error_routes_by_model_field_name_not_iommi_name():
    # The iommi field is named `renamed`, but writes to (and validates) the `name` model field
    # via `attr`. A `clean()` error keyed by the model field name `name` must still be routed to
    # this field, not dropped or sent to the form globally.
    from tests.models import ModelWithCleanMethod

    form = Form.create(
        auto__model=ModelWithCleanMethod,
        auto__include=['other'],
        fields__renamed=Field.from_model(model_field_name='name', attr='name'),
    )
    bound = form.bind(request=req('post', **{'renamed': 'field-invalid', 'other': '', '-submit': ''}))
    response = bound.render_to_response()
    assert response.status_code == 200
    assert bound.fields.renamed.get_errors() == {'name is field invalid'}
    assert bound.get_errors().get('global') is None
    assert not ModelWithCleanMethod.objects.exists()


@override_settings(IOMMI_FULL_CLEAN=True)
@pytest.mark.django_db
def test_edit_object_calls_model_clean_on_nested_attr_related_model():
    # The `related_name` field writes to `related.name` (a related model) via a nested attr.
    # That related instance is saved by iommi, so its `clean()` must run and route the error to
    # the field.
    from tests.models import ModelWithCleanMethod, ModelWithCleanMethodParent

    related = ModelWithCleanMethod.objects.create(name='fine')
    parent = ModelWithCleanMethodParent.objects.create(title='hi', related=related)

    form = Form.edit(
        auto__instance=parent,
        auto__include=['title', 'related__name'],
    )
    bound = form.bind(request=req('post', **{'title': 'hi', 'related_name': 'field-invalid', '-submit': ''}))
    response = bound.render_to_response()
    assert response.status_code == 200
    assert bound.fields.related_name.get_errors() == {'name is field invalid'}
    related.refresh_from_db()
    assert related.name == 'fine'


@override_settings(IOMMI_FULL_CLEAN=True)
@pytest.mark.django_db
def test_create_object_model_clean_error_for_field_not_on_form_falls_back_to_global():
    # `other` is not included on the form, so a `clean()` error keyed by `other` has no field to
    # route to. It must fall back to the form's global errors rather than crash or be lost.
    from tests.models import ModelWithCleanMethod

    form = Form.create(auto__model=ModelWithCleanMethod, auto__include=['name'])
    bound = form.bind(request=req('post', **{'name': 'other-invalid', '-submit': ''}))
    response = bound.render_to_response()
    assert response.status_code == 200
    assert bound.get_errors()['global'] == {'other is field invalid'}
    assert not ModelWithCleanMethod.objects.exists()


@pytest.mark.django_db
def test_create_object_full_clean_off_by_default_does_not_call_model_clean():
    # Without IOMMI_FULL_CLEAN, the model's clean() is not run, so a value that clean() would
    # reject is saved anyway. A DeprecationWarning is emitted about the upcoming default change.
    from tests.models import ModelWithCleanMethod

    form = Form.create(auto__model=ModelWithCleanMethod)
    with pytest.warns(DeprecationWarning) as records:
        response = form.bind(
            request=req('post', **{'name': 'field-invalid', 'other': '', '-submit': ''})
        ).render_to_response()
    assert response.status_code == 302
    assert ModelWithCleanMethod.objects.filter(name='field-invalid').exists()

    deprecation_message = next(
        str(w.message) for w in records if issubclass(w.category, DeprecationWarning)
    )
    assert deprecation_message == (
        'iommi will call Model.full_clean() on form create/edit in a future release, '
        "which runs your model's clean()/clean_fields() on save. Set IOMMI_FULL_CLEAN = True "
        'to opt in to the new behavior now and silence this warning. The current behavior only '
        'validates uniqueness and constraints.'
    )


@override_settings(IOMMI_FULL_CLEAN=True)
@pytest.mark.django_db
def test_create_object_full_clean_opt_in_does_not_warn(recwarn):
    from tests.models import ModelWithCleanMethod

    form = Form.create(auto__model=ModelWithCleanMethod)
    response = form.bind(request=req('post', **{'name': 'fine', 'other': '', '-submit': ''})).render_to_response()
    assert response.status_code == 302
    assert not any(issubclass(w.category, DeprecationWarning) for w in recwarn.list)


@pytest.mark.django_db
def test_create_or_edit_object_full_template_1():
    from tests.models import Foo

    request = req('get')

    response = Form.create(auto__model=Foo).bind(request=request).render_to_response()
    assert response.status_code == 200

    verify_html(
        actual_html=remove_csrf(response.content.decode()).replace('lang="en-us"', 'lang="en"'),
        # language=HTML
        expected_html="""
            <!DOCTYPE html>
            <html lang="en">
                <head>
                    <title> Create foo </title>
                </head>
                <body>
                    <form action="" enctype="multipart/form-data" method="post">
                        <input name="_iommi_default_action" type="hidden" value="-submit"/>
                        <h1> Create foo </h1>
                        <div>
                            <label for="id_foo"> Foo </label>
                            <input id="id_foo" name="foo" type="text" value=""/>
                            <div class="helptext"> foo_help_text </div>
                        </div>
                        <div class="links">
                            <button accesskey="s" name="-submit">Create</button>
                        </div>
                    </form>
                </body>
            </html>
        """,
    )


def test_create_or_edit_view_name():
    from tests.models import Foo

    class MyForm(Form):
        pass

    assert MyForm(auto__model=Foo).as_view().__name__ == "MyForm.as_view"


@pytest.mark.django_db
def test_create_or_edit_object_full_template_2():
    from tests.models import Foo

    foo = Foo.objects.create(foo=7)
    form = Form.delete(auto__instance=foo)
    verify_part_html(
        part=form,
        # language=HTML
        expected_html="""
            <form action="" enctype="multipart/form-data" method="post">
                <input name="_iommi_default_action" type="hidden" value="-submit"/>
                <h1> Delete foo </h1>
                <div>
                    <label for="id_foo">Foo</label>
                    <input disabled="" id="id_foo" name="foo" type="text" value="7"/>
                    <div class="helptext">foo_help_text</div>
                </div>
                <div class="links">
                    <button accesskey="s" name="-submit">Delete</button>
                </div>
            </form>
        """,
    )
    form.bind(request=req('post', **{'-submit': ''})).render_to_response()
    with pytest.raises(Foo.DoesNotExist):
        foo.refresh_from_db()


@pytest.mark.django_db
def test_delete_form_not_editable():
    from tests.models import Foo

    foo = Foo.objects.create(foo=7)
    assert not Form.delete(auto__instance=foo).bind(request=req('post', **{'-submit': ''})).editable


@pytest.mark.django_db
def test_delete_form_default_text():
    from tests.models import Foo

    foo = Foo.objects.create(foo=7)
    verify_part_html(
        part=Form.delete(instance=lambda **_: foo),
        # language=HTML
        expected_html=f"""
            <form action="" enctype="multipart/form-data" method="post">
                <input name="_iommi_default_action" type="hidden" value="-submit"/>
                <h1> Delete foo </h1>
                <p> Are you sure you want to delete the foo "Foo object ({foo.pk})"?</p>
                <div class="links">
                    <button accesskey="s" name="-submit"> Delete </button>
                </div>
            </form>
        """,
    )


@pytest.mark.django_db
def test_evil_names():
    from tests.models import EvilNames

    Form.create(auto__model=EvilNames).bind(request=req('post'))


def test_time_parse():
    with time_machine.travel('2012-03-07 12:13:14', tick=False):
        assert time_parse('now') == time(12, 13, 14)

    assert time_parse('04:05:06') == time(4, 5, 6)
    assert time_parse('04:05') == time(4, 5)
    assert time_parse('04') == time(4)
    with pytest.raises(ValidationError) as e:
        time_parse('asd')
    assert str(e.value.args[0]) == 'Time data "asd" does not match any of the formats "now" or "%H:%M:%S", "%H:%M", "%H"'


@pytest.mark.parametrize(
    'attributes, result',
    [
        (['foo', 'bar'], ['']),
        (['foo', 'bar__boink'], ['', 'bar']),
        (['foo', 'bar__boink__bink'], ['', 'bar', 'bar__boink']),
        (['foo', 'bar__boink__bink'], ['', 'bar', 'bar__boink']),
        (['foo__hej', 'foo__hopp', 'bar__bink', 'bar__boink'], ['bar', 'foo']),
        (['fisk', 'foo__hej', 'foo__hopp', 'bar__bink', 'bar__boink'], ['', 'bar', 'foo']),
    ],
)
def test_find_prefixes(attributes, result):
    assert find_unique_prefixes(attributes) == result


@pytest.mark.django_db
def test_choices_in_char_field_model():
    form = Form.edit(
        auto__model=ChoicesModel,
    )
    form = form.bind(request=req('get'))

    field = form.fields.color
    assert field.choices == ['purple', 'orange']

    choice, display_name = ChoicesModel.CHOICES[0]
    assert field.invoke_callback(field.choice_id_formatter, choice=choice) == choice
    assert field.invoke_callback(field.choice_display_name_formatter, choice=choice) == display_name
    assert field.choice_tuples == [
        ('purple', 'purple', 'Purple', False, 1),
        ('orange', 'orange', 'Orange', False, 2),
    ]


@pytest.mark.django_db
def test_choices_in_char_field_model_as_class():
    from tests.models import ChoicesClassModel

    form = Form.edit(
        auto__model=ChoicesClassModel,
    )
    form = form.bind(request=req('get'))

    field = form.fields.color
    assert field.choices == ['purple_thing-thing', 'orange']

    choice, label = ChoicesClassModel.ColorChoices.choices[0]
    assert field.invoke_callback(field.choice_id_formatter, choice=choice) == choice
    assert field.invoke_callback(field.choice_display_name_formatter, choice=choice) == label
    assert field.choice_tuples == [
        ('purple_thing-thing', 'purple_thing-thing', 'Purple', False, 1),
        ('orange', 'orange', 'Orange', False, 2),
    ]


def test_date_parse():
    with pytest.raises(ValidationError) as e:
        date_parse(string_value='2020-01-60')

    assert (
        str(e.value.args[0])
        == 'Time data "2020-01-60" does not match any of the formats "now", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d %H", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H", and is not a relative date like "2d" or "2 weeks ago" (unexpected extra characters)'
    )

    with pytest.raises(ValidationError) as e:
        date_parse(string_value='2020-01-031')

    assert (
        str(e.value.args[0])
        == 'Time data "2020-01-031" does not match any of the formats "now", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d %H", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H", and is not a relative date like "2d" or "2 weeks ago" (unexpected extra characters)'
    )

    assert date_parse('2020-01-02') == date(2020, 1, 2)
    assert date_parse('today') == date.today()


def test_grouped_choices():
    f = Form(
        fields__foo=Field.choice(
            choices=[1, 2, 3, 4, 5],
            choice_to_optgroup=lambda choice, **_: 'a' if choice < 3 else 'b',
        )
    ).bind(request=req('get'))
    assert f.fields.foo.grouped_choice_tuples == [
        (None, []),
        ('a', [(1, '1', '1', False, 1), (2, '2', '2', False, 2)]),
        ('b', [(3, '3', '3', False, 3), (4, '4', '4', False, 4), (5, '5', '5', False, 5)]),
    ]


def test_nested_form():
    class InnerForm(Form):
        inner_field = Field()

    class OuterForm(Form):
        outer_field = Field()
        inner_form = InnerForm()

    instance = Struct(outer_field='a', inner_form=Struct(inner_field='b'))

    f = OuterForm(instance=instance).bind(request=req('get'))

    applied_instance = Struct(inner_form=Struct())
    f.apply(applied_instance)
    assert instance == applied_instance

    assert f.parts.inner_form.parent_form is f
    (inner_form,) = values(f.nested_forms)
    assert inner_form is f.parts.inner_form
    assert inner_form.tag != 'form'


def test_nested_form_attr_empty_path():
    class InnerForm(Form):
        inner_field = Field()

    class OuterForm(Form):
        outer_field = Field()
        inner_form = InnerForm(attr='')

    instance = Struct(outer_field='a', inner_field='b')

    f = OuterForm(instance=instance).bind(request=req('get'))

    applied_instance = Struct()
    f.apply(applied_instance)
    assert instance == applied_instance


def test_nested_form_validation_error_propagates_to_parent():
    class InnerForm(Form):
        inner_field = Field(is_valid=lambda **_: (False, 'nope'))

    class OuterForm(Form):
        outer_field = Field()
        inner_form = InnerForm(attr='')

    instance = Struct(outer_field='a', inner_field='b')

    f = OuterForm(instance=instance).bind(request=req('get', inner_field='foo'))

    assert not f.nested_forms.inner_form.is_valid()
    assert not f.is_valid()
    assert f.nested_forms.inner_form.get_errors() == {'fields': {'inner_field': {'nope'}}}
    assert f.get_errors() == {}


def test_filter_model_mixup():
    f = Form(auto__model=TBar).bind(request=req('get'))
    assert f.fields.foo.model == TFoo


def test_initial_is_set_to_default_of_model():
    form = Form.create(auto__model=DefaultsInForms).bind(request=req('get'))
    assert form.fields.name.initial == '<name>'
    assert form.fields.number.initial == 7


def test_shoot_config_into_auto_dunder_field():
    other_display_name = 'something else'
    form = Form(
        auto__model=FieldFromModelOneToOneTest,
        # attr `foo_one_to_one__foo` creates a field named `foo_one_to_one_foo`. Note that the `__` is collapsed to one `_`!
        auto__include=['foo_one_to_one__foo'],
        fields__foo_one_to_one_foo__display_name=other_display_name,
    ).bind(request=req('get'))
    assert form.fields.foo_one_to_one_foo.display_name == other_display_name


@pytest.mark.django_db
def test_instance_available_in_evaluate_parameters():
    x = Foo.objects.create(foo=42)
    f = Form(
        instance=lambda **_: x,
        title=lambda instance, **_: f'title: {instance.foo}',
    ).bind()
    assert f.title == 'title: 42'


@pytest.mark.django_db
def test_editable_can_be_a_callable():
    x = Foo.objects.create(foo=7)
    f = Form(auto__instance=x, editable=lambda instance, **_: instance.foo == 7).bind()
    assert f.fields.foo.editable is True

    x.foo = 3
    x.save()
    f = Form(auto__instance=x, editable=lambda instance, **_: instance.foo == 7).bind()
    assert f.fields.foo.editable is False


def test_editable_lambda():
    class FooForm(Form):
        foo = Field(editable=lambda request, **_: False)

    f = FooForm().bind()
    assert hasattr(f.fields.foo.input.attrs, 'disabled')


@pytest.mark.django_db
def test_edit_no_require_auto():
    x = Foo.objects.create(foo=7)
    f = Form.edit(instance=x, fields__foo=Field.integer()).bind(
        request=req(
            'post',
            **{'-submit': '', 'foo': '43'},
        ),
    )
    f.render_to_response()
    x.refresh_from_db()
    assert x.foo == 43


def test_render_fields_retain_other_parameters():
    request = req(
        'get',
        url='/?'
        + urlencode(
            {
                'banana': 1,
                '-pear': 2,
                '/apple': 3,
            }
        ),
    )
    verify_html(
        actual_html=Form().bind(request=request).render_fields,
        # language=HTML
        expected_html='''
            <input name="banana" type="hidden" value="1">
        ''',
    )


def test_render_grouped_fields():
    class MyForm(Form):
        class Meta:
            @staticmethod
            def field_group__attrs__class__this_is_two(group, **_):
                return group == '2'

        a = Field()
        b = Field(group='1')
        c = Field()
        d = Field(group='2')
        e = Field(group='2')
        f = Field(group='2')

    verify_html(
        actual_html=MyForm().bind(request=req('get')).render_fields,
        # language=HTML
        expected_html='''
            <div>
                <label for="id_a"> A </label>
                <input id="id_a" name="a" type="text" value="">
            </div>
            <div class="form_group">
                <div>
                    <label for="id_b"> B </label>
                    <input id="id_b" name="b" type="text" value="">
                </div>
            </div>
            <div>
                <label for="id_c"> C </label>
                <input id="id_c" name="c" type="text" value="">
            </div>
            <div class="form_group this_is_two">
                <div> <label for="id_d"> D </label> <input id="id_d" name="d" type="text" value=""> </div>
                <div> <label for="id_e"> E </label> <input id="id_e" name="e" type="text" value=""> </div>
                <div> <label for="id_f"> F </label> <input id="id_f" name="f" type="text" value=""> </div>
            </div>
        ''',
    )


def test_create_not_fail_on_invalid_form():
    def custom_write_to_instance(field, instance, value, **_):
        assert value is not None
        instance.foo = value

    f = Form.create(
        auto__model=Foo,
        fields__foo__write_to_instance=custom_write_to_instance,
    ).refine_done()

    form = f.bind(request=req('post', **{'-submit': ''}))
    response = form.render_to_response()
    assert response.status_code == 200
    assert form.get_errors() == {'fields': {'foo': {'This field is required'}}}
    assert not form._valid


def test_error_accidental_cache_of_valid_state():
    f = Form.create(auto__model=Foo).refine_done()
    form = f.bind(request=req('post', **{'-submit': ''}))
    assert form.get_errors() == {'fields': {'foo': {'This field is required'}}}
    assert not form._valid

    # And again
    form = f.bind(request=req('post', **{'-submit': ''}))
    assert form.get_errors() == {'fields': {'foo': {'This field is required'}}}
    assert not form._valid


@pytest.mark.django_db
def test_error_on_incorrect_search_fields():
    f = Form.create(auto__model=Bar, fields__foo__search_fields=['invalid']).refine_done()
    form = f.bind(request=req('get', **{'/foo': ''}))
    with pytest.raises(FieldError) as e:
        perform_ajax_dispatch(root=form, path='/fields/foo/endpoints/choices', value='a')
    assert 'invalid' in str(e.value)


def test_non_editable_input_tag():
    form = Form.create(
        auto__model=Foo,
        fields__foo__editable=False,
        fields__foo__non_editable_input__tag='input',
        fields__foo__initial='initial',
    )
    actual = form.bind(request=req('get')).fields.foo.__html__()
    expected = '<input disabled id="id_foo" name="foo" type="text" value="initial">'
    assert expected in actual


def test_non_editable_checkbox():
    form = Form.edit(
        auto__model=BooleanFromModelTestModel,
        editable=False,
        instance=BooleanFromModelTestModel(b=True),
    )
    actual = form.bind(request=req('get')).fields.b.__html__()
    expected = '<div><input checked="" disabled id="id_b" name="b" type="checkbox"><label for="id_b">B</label><div class="helptext">$$$$</div></div>'
    assert actual == expected


@pytest.mark.django_db
def test_choice_queryset_with_thousands_separator_setting(settings):
    settings.USE_THOUSAND_SEPARATOR = True
    settings.USE_L10N = True

    from django.contrib.auth.models import User

    user = User.objects.create(username='foo', pk=12345)
    user2 = User.objects.create(username='foo2')
    User.objects.create(username='foo3')

    class MyForm(Form):
        foo = Field.choice_queryset(attr=None, choices=User.objects.filter(username=user.username))

    assert [x.pk for x in MyForm().bind(request=req('get')).fields.foo.choices] == [user.pk]
    assert MyForm().bind(request=req('get', foo=smart_str(user2.pk))).fields.foo._errors == {
        f"User matching query does not exist.\n\nQuery kwargs:\n\n    pk: '{user2.pk}'"
    }

    form = MyForm().bind(request=req('get', foo=[smart_str(user.pk)]))
    assert form.fields.foo._errors == set()
    verify_part_html(
        part=form,
        find__name='select',
        # language=HTML
        expected_html=f"""
            <select class="select2_enhance" data-choices-endpoint="/choices" data-placeholder="" id="id_foo" name="foo">
                <option label="foo" selected="selected" value="{user.pk}"> foo </option>
            </select>
        """,
    )


def test_action_callbacks_should_be_lazy():
    form = Form(
        actions=dict(
            foo=Action(post_handler=lambda **_: dict()),
            bar=Action(post_handler=lambda **_: None, extra_evaluated__fail=lambda **_: 1 / 0),
        )
    )
    assert form.bind(request=req('post', **{'-foo': ''})).render_to_response().content == b'{}'


def _default_action_data(part):
    html = part.bind(request=req('get')).render_to_response().content.decode()
    return re.findall(r'name="_iommi_default_action" value="([^"]*)"', html)


def test_default_action_is_rendered():
    def handler(**_):
        pass  # pragma: no cover

    assert _default_action_data(Form(actions__submit__post_handler=handler)) == ['-submit']
    assert _default_action_data(Form(actions__save=Action.submit(post_handler=handler))) == ['-save']
    assert _default_action_data(Form(actions__link=Action())) == []

    # submit wins, even if it's not first
    form = Form(actions__delete=Action.delete(post_handler=handler), actions__submit__post_handler=handler)
    assert _default_action_data(form) == ['-submit']

    # An action that isn't included can't be the default
    form = Form(
        actions__submit=dict(post_handler=handler, include=False), actions__save=Action.submit(post_handler=handler)
    )
    assert _default_action_data(form) == ['-save']

    # Only the outermost form renders it
    form = Form(
        fields__child=Form(fields__a=Field(), actions__submit__post_handler=handler),
        actions__submit__post_handler=handler,
    )
    assert _default_action_data(form) == ['-submit']

    # The URL can't inject a default action
    form = Form(actions__submit__post_handler=handler).bind(request=req('get', _iommi_default_action='-evil'))
    assert 'evil' not in form.__html__()


def test_default_action_validates_like_a_button():
    def post_validation(form, **_):
        form.add_error('global')

    def handler(form, **_):
        return dict(target=form.actions.submit.is_target(), valid=form.is_valid(), errors=len(form.get_errors()))

    form = Form(
        fields__a=Field(),
        fields__b=Field.boolean(initial=True),
        post_validation=post_validation,
        actions__submit__post_handler=handler,
    )
    results = []
    for data in [{'-submit': ''}, {'_iommi_default_action': '-submit'}]:
        bound = form.bind(request=req('post', **data))
        assert bound.mode is FULL_FORM_FROM_REQUEST
        assert bound.fields.b.value is False
        results.append((bound.get_errors(), json.loads(bound.render_to_response().content)))

    assert results[0] == results[1]
    assert results[0] == (
        {'global': {'global'}, 'fields': {'a': {'This field is required'}}},
        dict(target=True, valid=False, errors=2),
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    'command',
    [
        {'-submit': ''},
        {'-actions/submit': ''},
        {'_iommi_default_action': '-submit'},
        {'_iommi_default_action': '-actions/submit'},
    ],
)
def test_change_password_requires_current_password(command):
    from django.contrib.auth.models import User

    from iommi.views import ChangePasswordForm

    user = User.objects.create_user('foo', password='old')
    new = 'N3w-pass-phrase!'
    request = req('post', new_password=new, confirm_password=new, **command)
    request.user = user
    form = ChangePasswordForm().bind(request=request)
    form.render_to_response()

    assert form.get_errors() == {'fields': {'current_password': {'This field is required'}}}
    user.refresh_from_db()
    assert user.check_password('old')


def test_long_path_target_on_page():
    class MyPage(Page):
        a = Form(fields__x=Field(), actions__submit__post_handler=lambda **_: None)
        b = Form(
            fields__child=Form(fields__y=Field()),
            actions__submit__post_handler=lambda form, **_: [form.actions.submit.is_target(), form.is_valid()],
        )

    page = MyPage().bind(request=req('post', **{'-parts/b/actions/submit': ''}))
    assert not page.parts.a.is_target()
    assert page.parts.b.is_target()
    assert page.parts.b.nested_forms.child.mode is FULL_FORM_FROM_REQUEST
    assert json.loads(page.render_to_response().content) == [True, False]


def test_default_action_button_wins():
    form = Form(
        actions__submit__post_handler=lambda **_: 'submit',
        actions__other=Action.submit(post_handler=lambda **_: 'other'),
    )
    request = req('post', **{'-other': '', '_iommi_default_action': '-submit'})
    assert form.bind(request=request).render_to_response().content == b'"other"'


def test_default_action_on_page():
    from iommi import Table

    class MyPage(Page):
        table = Table(auto__model=TFoo, rows=[])
        a = Form(fields__x=Field(), actions__submit__post_handler=lambda form, **_: ['a', form.is_valid()])
        b = Form(fields__y=Field(), actions__submit__post_handler=lambda form, **_: ['b', form.is_valid()])

    markers = _default_action_data(MyPage())
    assert len(set(markers)) == 2

    responses = [
        json.loads(
            MyPage()
            .bind(request=req('post', x='1', y='1', _iommi_default_action=marker))
            .render_to_response()
            .content
        )
        for marker in markers
    ]
    assert responses == [['a', True], ['b', True]]


@pytest.mark.parametrize('data', [{}, {'_iommi_default_action': ''}, {'_iommi_default_action': '/submit'}])
def test_post_without_usable_default_action(data):
    form = Form(actions__submit__post_handler=lambda **_: None).bind(request=req('post', **data))
    with pytest.raises(AssertionError, match='no dispatch command present'):
        form.render_to_response()


def test_form_template_override_bug():
    class MyForm(Form):
        @classmethod
        @with_defaults
        def case1(cls, **kwargs):
            kwargs['template'] = 'case1'
            return cls(**kwargs)

        @classmethod
        @with_defaults(
            template='case2',
        )
        def case2(cls, **kwargs):
            return cls(**kwargs)

    assert MyForm.case1().refine_done().iommi_namespace.get('template') == 'case1'
    assert MyForm.case2().refine_done().iommi_namespace.get('template') == 'case2'


@pytest.mark.django_db
def test_many_to_many_reverse_trivial():
    from django.contrib.auth.models import Group

    form = Form.edit(
        auto__instance=Group.objects.create(name='group'),
        fields__user_set__include=True,
    )

    form.bind(request=req('get')).render_to_response()


@pytest.mark.django_db
def test_many_to_many_reverse_trivial_2():
    from django.contrib.auth.models import Group

    form = Form.edit(
        auto__instance=Group.objects.create(name='group'),
        auto__include=['user_set'],
    )

    form.bind(request=req('get')).render_to_response()


def test_bootstrap_crash_when_no_iommi_name_on_field_group(settings):
    settings.IOMMI_DEBUG = True

    Form(
        auto__model=Track,
        fields__name__group='group',
        iommi_style='bootstrap',
    ).bind(request=req('get')).render_to_response()


def test_render_fields_template():
    class MyForm(Form):
        class Meta:
            fields_template = Template(
                '''
            {{ fields.test_hidden.input }}
            <div class="row">
                <div class="col">
                    {{ fields.name }}
                </div>
                <div class="col">
                    {{ fields.email }}
                </div>
            </div>
            {{ fields.comment }}
            '''
            )

        name = Field()
        email = Field()
        comment = Field.textarea()
        test_hidden = Field.hidden()

    verify_html(
        actual_html=MyForm().bind(request=req('get', url='/?foo=bar')).render_fields,
        # language=HTML
        expected_html='''
            <input id="id_test_hidden" name="test_hidden" type="hidden" value="">
            <div class="row">
                <div class="col">
                    <div>
                        <label for="id_name"> Name </label>
                        <input id="id_name" name="name" type="text" value="">
                    </div>
                </div>
                <div class="col">
                    <div>
                        <label for="id_email"> Email </label>
                        <input id="id_email" name="email" type="text" value="">
                    </div>
                </div>
            </div>
            <div>
                <label for="id_comment">Comment</label>
                <textarea id="id_comment" name="comment"></textarea>
            </div>
            <input type="hidden" name="foo" value="bar">
        ''',
    )


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_model_validators():
    form = Form.create(
        auto__model=TestModelValidators,
    ).bind(request=req('get'))

    assert form.fields.bar.is_valid(form, form.fields.bar, 'abcde') == (True, '')

    with pytest.raises(ValidationError) as e:
        form.fields.bar.is_valid(form, form.fields.bar, 'abcdef')

    assert e.value.messages == ['Ensure this value has at most 5 characters (it has 6).']

    assert form.fields.slug.is_valid(form, form.fields.slug, 'foo-bar') == (True, '')

    with pytest.raises(ValidationError) as e2:
        form.fields.slug.is_valid(form, form.fields.slug, '#&@')

    assert e2.value.messages == ['Enter a valid “slug” consisting of letters, numbers, underscores or hyphens.']


def test_duration_parse():
    assert duration_parse('3s') == timedelta(seconds=3)
    assert duration_parse('3d') == timedelta(days=3)
    assert duration_parse('3.00s') == timedelta(seconds=3)
    assert duration_parse('7m') == timedelta(minutes=7)
    assert duration_parse('11h') == timedelta(hours=11)
    assert duration_parse('2.1s') == timedelta(seconds=2.1)
    assert duration_parse('3m 2.1s') == timedelta(minutes=3, seconds=2.1)
    assert duration_parse('7h 3m 2.1s') == timedelta(hours=7, minutes=3, seconds=2.1)

    with pytest.raises(ValidationError) as e:
        duration_parse('3q')

    assert str(e.value.args[0]) == 'Invalid suffix q. Valid suffixes: s, m, h, d'

    with pytest.raises(ValidationError) as e:
        duration_parse('asd')

    assert str(e.value.args[0]) == 'Invalid duration pattern "asd". Durations are a number followed by a time unit, like d for days'


def test_duration_render_value():
    assert duration_render_value(timedelta(seconds=3)) == '3s'
    assert duration_render_value(timedelta(minutes=7)) == '7m'
    assert duration_render_value(timedelta(hours=11)) == '11h'
    assert duration_render_value(timedelta(seconds=2.1)) == '2.10s'
    assert duration_render_value(timedelta(minutes=3, seconds=2.1)) == '3m 2.10s'
    assert duration_render_value(timedelta(hours=7, minutes=3, seconds=2.1)) == '7h 3m 2.10s'
    assert duration_render_value(None) == ''


def test_nested_form_respects_parents_editable_false():
    class ChildForm(Form):
        name = Field.text()

    class ParentForm(Form):
        class Meta:
            editable = False

        child_name = ChildForm()

    pf = ParentForm().bind()
    assert not pf.editable

    assert not pf.nested_forms.child_name.editable


def test_is_django_promise_with_string_proxy():
    from django.utils.functional import lazy

    assert not is_django_promise_with_string_proxy('')
    assert not is_django_promise_with_string_proxy(42)
    assert is_django_promise_with_string_proxy(gettext_lazy('yes'))

    lazy_str = lazy(lambda *args, **kwargs: 'x', str)
    assert not is_django_promise_with_string_proxy(lazy_str('a', 'b'))
    assert not is_django_promise_with_string_proxy(lazy_str('a', foo=1))
    assert not is_django_promise_with_string_proxy(lazy_str(1))


@pytest.mark.django_db
def test_save_nested_forms():
    black_sabbath = Artist.objects.create(name='Black Sabbath')
    Album.objects.create(name='Heaven & Hell', artist=black_sabbath, year=1980)

    form = Form(
        fields=dict(
            create_form=Form.create(auto__model=Artist),
            edit_form=Form.edit(auto__instance=black_sabbath),
            edit_table=EditTable(auto__model=Album),
        ),
        actions__save=Action.primary(
            post_handler=save_nested_forms,
        ),
    )

    form = form.bind(request=req('POST', {'-': ''}))
    assert not form.get_errors()


@pytest.mark.django_db
def test_save_nested_forms_redirect():
    black_sabbath = Artist.objects.create(name='Black Sabbath')
    Album.objects.create(name='Heaven & Hell', artist=black_sabbath, year=1980)

    form = Form(
        fields=dict(
            create_form=Form.create(auto__model=Artist),
            edit_table=EditTable(auto__model=Album),
        ),
        actions__submit__post_handler = save_nested_forms,
        extra__redirect_to=lambda **_: '../foo',
    )

    response = form.bind(request=req('POST', **{'-submit': ''})).render_to_response()
    assert response.status_code == 302
    assert response['Location'] == '../foo'


@pytest.mark.django_db
def test_nested_forms_abort_save_on_fail():
    dark_funeral = Artist.objects.create(name='Dark Funeral')
    album_2016 = Album.objects.create(name='Where Shadows Forever Reign', artist=dark_funeral, year=2016)

    class ArtistForm(Form):
        class Meta:
            auto__instance = dark_funeral
            auto__include = ['id', 'name']

            @staticmethod
            def actions__submit__post_handler(**_):
                return None  # So save_nested_forms takes it as a fail

    class AlbumsEditTable(EditTable):
        class Meta:
            auto__model = Album
            auto__include = ['name', 'artist', 'year']
            columns__name__field__include = True
            columns__year__field__include = True
            columns__artist__field = Field.non_rendered(initial=dark_funeral)
            columns__artist__render_column = False

    class ParentForm(Form):
        artist = ArtistForm.edit()
        albums = AlbumsEditTable()
        class Meta:
            actions__submit__post_handler = save_nested_forms

    def test_parent_form_save(abort_on_fail):
        parent_form = ParentForm(extra_evaluated__nested_forms_abort_save_on_fail=abort_on_fail).refine_done()
        parent_form = parent_form.bind(
            request=req(
                'POST',
                **{
                    # existing objects
                    'name': dark_funeral.name,
                    f'albums/name/{album_2016.pk}': album_2016.name,
                    f'albums/year/{album_2016.pk}': album_2016.year,
                    # create new
                    'albums/name/-1': 'We Are the Apocalypse',
                    'albums/year/-1': 2021,
                    '-submit': '',
                },
            )
        )
        assert not parent_form.nested_forms.artist.get_errors()
        parent_form.render_to_response()

    test_parent_form_save(abort_on_fail=lambda **_: True)
    assert Album.objects.filter(artist=dark_funeral).count() == 1

    test_parent_form_save(abort_on_fail=lambda **_: False)
    assert Album.objects.filter(artist=dark_funeral).count() == 2


def test_hardcoded():
    form = Form(
        fields__foo=Field.hardcoded(parsed_data='banana'),
    )

    assert form.bind(request=req('POST', **{
        '-': '',
        'foo': 'orange',
    })).fields.foo.value == 'banana'

    verify_html(
        actual_html=form.bind(request=req('get', url='/')).render_fields,
        expected_html='',
    )


def test_hardcoded_with_styling():
    form = Form(
        fields__foo=Field.hardcoded(parsed_data='banana'),
        iommi_style=Style(
            Field__template=Template('Banana')
        )
    )

    verify_html(
        actual_html=form.bind(request=req('get', url='/')).render_fields,
        expected_html='',
    )


def test_extra_is_create():
    foo = Form.create(auto__model=Foo).bind()
    assert foo.extra.is_create is True

    foo = Form.edit(auto__model=Foo).bind()
    assert foo.extra.is_create is False


def test_strings_in_form_programmatic():
    assert 'supernaut' in Form(fields__foo='supernaut').bind(request=req('get')).__html__()


def test_strings_in_form_declarative():
    class MyForm(Form):
        foo = 'supernaut'

    assert 'supernaut' in MyForm().bind(request=req('get')).__html__()


def test_template_in_form_programmatic():
    assert 'supernaut' in Form(fields__foo=Template('supernaut')).bind(request=req('get')).__html__()


def test_template_in_form_declarative():
    class MyForm(Form):
        foo = Template('supernaut')

    assert 'supernaut' in MyForm().bind(request=req('get')).__html__()


def test_required_truthy_bug():
    form = Form.create(auto__model=Album, fields__genres__required=lambda **_: False).bind(request=req('post', **{'-submit': ''}))

    assert form.actions.submit.iommi_name() == 'submit'
    assert 'genres' not in form.get_errors()['fields']
    assert form.get_errors()['fields']['name'] == {'This field is required'}


def test_parsed_data_does_not_crash_on_non_editable():
    Form.create(
        auto__model=Album,
        fields__name=dict(
            editable=False,
            parsed_data=lambda **_: 1,
        )
    ).bind(request=req('POST', **{'-submit': ''}))


def test_call_target__attribute():
    class FooForm(Form):
        class Meta:
            auto__model = Foo
            auto__include = ['foo']
            fields__foo__call_target__attribute = 'hardcoded'
            fields__foo__parsed_data = 123

    form = FooForm().bind(request=req('post', foo='456'))
    assert form.fields.foo.value == 123


def test_call_target__attribute_override_to_radio_button():
    class FooForm(Form):
        class Meta:
            auto__model = ChoicesModel
            fields__color__call_target__attribute = 'radio'

    form = FooForm().bind(request=req('get'))
    assert form.fields.color.iommi_shortcut_stack == [
        'radio',
        'choice',
    ]


def test_shoot_config_into_related_field():
    class FooForm(Form):
        class Meta:
            auto__model = Bar
            auto__include = ['foo__foo']
            fields__foo_foo__call_target__attribute = 'hardcoded'
            fields__foo_foo__parsed_data = 123

    form = do_post(FooForm.create(), do_post_key_validation=False, foo='456')
    assert form.fields.foo_foo.iommi_shortcut_stack == ['hardcoded']
    assert form.fields.foo_foo.parsed_data == 123
    assert form.fields.foo_foo.value == 123


@pytest.mark.django_db
def test_choice_searchable(medium_discography):

    class AlbumForm(Form):
        class Meta:
            auto__model = Album
            auto__include = ['year']
            fields__year__call_target__attribute = 'choice_searchable'
            fields__year__choices = Album.objects.filter(
                pk__in=[obj.pk for obj in medium_discography],
            ).order_by("year").values_list("year").distinct()

    form = AlbumForm().bind(request=req('get'))
    verify_part_html(
        part=form,
        find__name='select',
        # language=HTML
        expected_html="""
            <select class="select2_enhance" data-placeholder="" id="id_year" name="year">
                <option label="1980" value="1980">1980</option>
                <option label="1981" value="1981">1981</option>
            </select>
        """,
    )


def test_register_related_field_factory_with_factory():
    from iommi.form import _related_field_factory_by_model, register_related_field_factory

    class MyRelatedModel:
        pass

    factory = Shortcut(call_target__attribute='text')
    register_related_field_factory(MyRelatedModel, factory=factory)
    assert _related_field_factory_by_model[MyRelatedModel] is factory


def test_register_related_field_factory_factory_and_kwargs_raises():
    from iommi.form import register_related_field_factory

    class MyRelatedModel:
        pass

    with pytest.raises(AssertionError) as e:
        register_related_field_factory(MyRelatedModel, factory=Shortcut(), display_name='foo')

    assert str(e.value) == 'Can not provide both a factory and additional defaults separately'


def test_register_field_factory_factory_and_kwargs_raises():
    from django.db.models import IntegerField

    from iommi.form import register_field_factory

    with pytest.raises(AssertionError) as e:
        register_field_factory(IntegerField, factory=Shortcut(), display_name='foo')

    assert str(e.value) == 'Can not provide both a factory and additional defaults separately'


def test_register_related_multiple_field_factory_factory_and_kwargs_raises():
    from iommi.form import register_related_multiple_field_factory

    class MyRelatedMultipleModel:
        pass

    with pytest.raises(AssertionError) as e:
        register_related_multiple_field_factory(MyRelatedMultipleModel, factory=Shortcut(), display_name='foo')

    assert str(e.value) == 'Can not provide both a factory and additional defaults separately'


def test_register_related_multiple_field_factory_with_factory():
    from iommi.form import _related_multiple_field_factory_by_model, register_related_multiple_field_factory

    class MyRelatedMultipleModel:
        pass

    factory = Shortcut(call_target__attribute='multi_choice')
    register_related_multiple_field_factory(MyRelatedMultipleModel, factory=factory)
    assert _related_multiple_field_factory_by_model[MyRelatedMultipleModel] is factory


def test_register_related_field_factory_with_shortcut_name():
    from iommi.form import _related_field_factory_by_model, register_related_field_factory

    class MyRelatedModel2:
        pass

    register_related_field_factory(MyRelatedModel2, shortcut_name='text')
    assert MyRelatedModel2 in _related_field_factory_by_model


def test_register_related_multiple_field_factory_with_shortcut_name():
    from iommi.form import _related_multiple_field_factory_by_model, register_related_multiple_field_factory

    class MyRelatedMultipleModel2:
        pass

    register_related_multiple_field_factory(MyRelatedMultipleModel2, shortcut_name='multi_choice')
    assert MyRelatedMultipleModel2 in _related_multiple_field_factory_by_model


@pytest.mark.django_db
def test_save_nested_forms_action_post_handler_none():
    artist = Artist.objects.create(name='Coverage Artist')

    # The inner form has an action with post_handler=None (which should be skipped, hitting line 263)
    # and an action that succeeds, so save_nested_forms completes without failure
    form = Form(
        fields__inner=Form(
            fields__name=Field(initial=artist.name, attr=None),
            actions__noop=Action(post_handler=None),
            actions__succeed=Action.primary(post_handler=lambda **_: True),
        ),
        actions__save=Action.primary(post_handler=save_nested_forms),
        extra__redirect_to=lambda **_: '.',
    )
    response = form.bind(request=req('POST', **{'-save': '', 'inner/name': artist.name})).render_to_response()
    assert response.status_code == 302


@pytest.mark.django_db
def test_save_nested_forms_post_save_callback():
    post_save_called = []

    form = Form(
        fields__inner=Form(
            fields__name=Field(attr=None),
            actions__succeed=Action.primary(post_handler=lambda **_: True),
        ),
        actions__save=Action.primary(post_handler=save_nested_forms),
        extra__redirect_to=lambda **_: '.',
        extra__post_save=lambda **_: post_save_called.append(True),
    )
    form.bind(request=req('POST', **{'-save': '', 'inner/name': 'test'})).render_to_response()
    assert post_save_called == [True]


def test_choice_is_valid_empty_string_not_parse_as_none():
    from iommi.form import choice_is_valid

    class MockField:
        parse_empty_string_as_none = False
        choices = ['a', 'b']

    valid, msg = choice_is_valid(field=MockField(), parsed_data='')
    assert valid is True
    assert msg == ''


@override_settings(USE_TZ=True)
def test_datetime_parse_tz_aware():
    form = Form(
        fields__foo=Field.datetime(),
    ).bind(request=req('post', **{'-': '', 'foo': '2020-01-02 03:04:05'}))
    assert form.fields.foo.value is not None
    assert form.fields.foo.value.tzinfo is not None


def test_duration_parse_empty_string():
    assert duration_parse(string_value='  ') is None


def test_field_help_is_none_when_no_help_text():
    form = Form(fields__name=Field(help__include=False)).bind(request=req('get'))
    assert form.fields['name'].help == ''


@pytest.mark.django_db
def test_read_initial_reraises_for_saved_instance():
    artist = Artist.objects.create(name='Reraise Test Artist')

    def always_raise(**_):
        raise AttributeError('no such attribute')

    with pytest.raises(AttributeError, match='no such attribute'):
        Form(
            instance=artist,
            fields__name=Field(read_from_instance=always_raise),
        ).bind(request=req('get'))


@pytest.mark.django_db
def test_delete_object_integrity_error_no_restricted_objects():
    from django.db import IntegrityError as DjIntegrityError

    from iommi.form import delete_object__post_handler

    artist = Artist.objects.create(name='Doomed Artist')
    form = Form.delete(auto__instance=artist).bind(request=req('post', **{'-submit': ''}))


    def failing_delete():
        raise DjIntegrityError('foreign key constraint failed')

    form.instance.delete = failing_delete
    result = delete_object__post_handler(form=form)
    assert result is None
    errors = form.get_errors()
    assert list(errors) == ['global']
    assert errors['global'] == {'Cannot delete Doomed Artist: foreign key constraint failed'}


@pytest.mark.django_db
@pytest.mark.parametrize('error_class', ['ProtectedError', 'RestrictedError'])
def test_delete_object_integrity_error_with_restricted_objects(error_class):
    from django.db.models import deletion

    from iommi.form import delete_object__post_handler

    artist = Artist.objects.create(name='Protected Artist')
    album = Album.objects.create(name='Protected Album', artist=artist, year=2000)

    form = Form.delete(auto__instance=artist).bind(request=req('post', **{'-submit': ''}))

    def failing_delete_with_protected():
        if error_class == 'ProtectedError':
            raise deletion.ProtectedError('cannot delete', protected_objects=[album])
        raise deletion.RestrictedError('cannot delete', restricted_objects=[album])

    form.instance.delete = failing_delete_with_protected
    result = delete_object__post_handler(form=form)
    assert result is None
    errors = form.get_errors()
    assert list(errors) == ['global']
    [error] = errors['global']
    assert ' '.join(error.split()) == (
        "<p>Deleting the artist 'Protected Artist' would require deleting the following protected related objects:</p>"
        f' <ul> <li> <a href="/albums/{album.pk}/">Protected Album</a> </li> </ul>'
    )


def test_form_with_panel_layout():
    from iommi.panel import Panel

    form = Form(
        fields__name=Field(),
        layout=Panel(dict(
            name=Panel.field(),
        )),
    ).bind(request=req('get'))
    assert 'name' in form.fields
    assert form.layout is not None
    # Render to also cover render_fields with layout (line 2229)
    html = form.__html__()
    assert html is not None


def test_form_with_namespace_layout_children():
    from iommi.panel import Panel

    form = Form(
        fields__name=Field(),
        layout__children__name=Panel.field(),
    ).bind(request=req('get'))
    assert form.layout is not None


def test_form_layout_unused_fields_raises():
    from django.core.exceptions import ImproperlyConfigured

    from iommi.panel import Panel

    with pytest.raises(ImproperlyConfigured):
        Form(
            fields__name=Field(),
            fields__extra=Field(),
            layout=Panel(dict(
                name=Panel.field(),
            )),
        ).bind(request=req('get'))


def test_form_layout_render_unused_fields():
    from iommi.panel import Panel

    form = Form(
        fields__name=Field(),
        fields__extra=Field(),
        layout=Panel(dict(
            name=Panel.field(),
        )),
        layout_render_unused_fields=True,
    ).bind(request=req('get'))
    assert form.layout is not None


@pytest.mark.django_db
def test_create_or_edit_auto_detect_is_create():
    response = Form.create_or_edit(
        auto__model=Artist,
    ).bind(request=req('post', **{'-submit': '', 'name': 'Auto Detected Band'})).render_to_response()
    assert response.status_code == 302
    assert Artist.objects.filter(name='Auto Detected Band').exists()


def test_get_field_raises_field_name_error():
    from iommi.form import FieldNameError

    form = Form(fields__name=Field()).bind(request=req('get'))
    with pytest.raises(FieldNameError):
        form.get_field('nonexistent')


def test_get_nested_form_raises():
    from iommi.form import NestedFormNameError

    form = Form(fields__name=Field()).bind(request=req('get'))
    with pytest.raises(NestedFormNameError):
        form.get_nested_form('nonexistent')


def test_get_field_from_nested_form_with_dunder():
    parent = Form(
        fields__name=Field(),
        fields__nested=Form(fields__x=Field()),
    ).bind(request=req('get'))
    result = parent.get_field('nested__x')
    assert result is parent.nested_forms['nested'].fields['x']


def test_get_field_from_nested_form_without_dunder():
    parent = Form(
        fields__name=Field(),
        fields__nested=Form(fields__unique_field=Field()),
    ).bind(request=req('get'))
    result = parent.get_field('unique_field')
    assert result is parent.nested_forms['nested'].fields['unique_field']


def test_get_field_searches_multiple_nested_forms():
    # Tests lines 2395-2396: FieldNameError is caught and search continues
    parent = Form(
        fields__name=Field(),
        fields__nested1=Form(fields__alpha=Field()),
        fields__nested2=Form(fields__beta=Field()),
    ).bind(request=req('get'))
    # 'beta' is not in nested1, so FieldNameError is caught, then found in nested2
    result = parent.get_field('beta')
    assert result is parent.nested_forms['nested2'].fields['beta']


def test_form_field_none_in_namespace():
    # Tests line 1945: as_fragment_if_needed returns None when v is None
    form = Form(
        fields__name=None,
    ).bind(request=req('get'))
    assert 'name' not in form.fields


def test_date_parse_invalid_date_message():
    with pytest.raises(ValidationError) as e:
        date_parse('2020-13-01')

    msg = str(e.value)
    assert 'does not match any of the formats' in msg
    # extra_information defaults to '' (not None / not a mutated literal) and no error-string matched
    assert 'None' not in msg
    assert 'XX' not in msg
    assert 'out of range' not in msg


def test_date_parse_unconverted_data_adds_extra_characters_note():
    with pytest.raises(ValidationError) as e:
        date_parse('2020-01-01xx')

    assert e.value.messages[0].endswith(
        'and is not a relative date like "2d" or "2 weeks ago" (unexpected extra characters)'
    )


def test_date_parse_out_of_range_adds_out_of_range_note():
    with pytest.raises(ValidationError) as e:
        date_parse('2020-02-31')

    assert e.value.messages[0].endswith('and is not a relative date like "2d" or "2 weeks ago" (out of range)')



@pytest.mark.django_db
def test_related_field_is_list_is_refinable():
    form = Form(auto__model=Album).refine(fields__artist__is_list=True).bind(request=req('get'))
    assert form.fields.artist.is_list is True
    assert 'multiple' in form.fields.artist.__html__()

    form = Form(auto__model=Album).bind(request=req('get'))
    assert form.fields.artist.is_list is False


@pytest.mark.django_db
def test_related_field_multi_select_backwards_compatibility():
    form = Form(auto__model=Album, fields__artist__multi_select=True).bind(request=req('get'))
    assert form.fields.artist.is_list is True

    form = Form(auto__model=Album, fields__artist__multi_select=False).bind(request=req('get'))
    assert form.fields.artist.is_list is False


@pytest.mark.django_db
@pytest.mark.parametrize(
    'next_url, expected_location',
    [
        (None, '.'),
        ('/after/', '/after/'),
        ('http://evil.example.com/', '.'),
    ],
)
def test_save_nested_forms_default_redirect(next_url, expected_location):
    form = Form(
        fields__create_form=Form.create(
            auto__model=Artist,
            # an action without a post handler before the submit action must not stop the save
            actions__a_link=Action(attrs__href='/somewhere/', after=0),
        ),
        actions__submit__post_handler=save_nested_forms,
    )
    data = {'name': 'Black Sabbath', '-submit': ''}
    if next_url is not None:
        data['next'] = next_url
    bound = form.bind(request=req('POST', **data))
    assert list(bound.nested_forms.create_form.actions.keys())[0] == 'a_link'

    response = bound.render_to_response()
    assert response.status_code == 302
    assert response['Location'] == expected_location
    assert bound.get_request().method == 'GET'
    assert list(Artist.objects.values_list('name', flat=True)) == ['Black Sabbath']


@pytest.mark.django_db
def test_save_nested_forms_redirect_to_none_and_custom_redirect():
    from django.http import HttpResponse

    form = Form(
        fields__create_form=Form.create(auto__model=Artist),
        actions__submit__post_handler=save_nested_forms,
        extra__redirect_to=lambda **_: None,
        extra__redirect=lambda redirect_to, **_: HttpResponse(f'redirect to {redirect_to}'),
    )
    response = form.bind(request=req('POST', name='Black Sabbath', **{'-submit': ''})).render_to_response()
    assert response.content.decode() == 'redirect to ../../'


@pytest.mark.django_db
def test_save_nested_forms_does_not_abort_on_fail_by_default():
    def failing_post_handler(**_):
        return None

    form = Form(
        fields__failing=Form(
            fields__foo=Field(),
            actions__submit__post_handler=failing_post_handler,
        ),
        fields__create_form=Form.create(auto__model=Artist),
        actions__submit__post_handler=save_nested_forms,
    )
    bound = form.bind(request=req('POST', name='Black Sabbath', **{'-submit': ''}))
    assert list(bound.nested_forms.keys()) == ['failing', 'create_form']
    response = bound.render_to_response()
    assert response.status_code == 200
    assert list(Artist.objects.values_list('name', flat=True)) == ['Black Sabbath']


@override_settings(IOMMI_FULL_CLEAN=True)
@pytest.mark.django_db
@pytest.mark.parametrize(
    'extra_field',
    [
        # a field without a model field
        Field(attr='not_on_the_model', after=0),
        # a field without attr
        Field(attr=None, after=0),
    ],
)
def test_create_object_full_clean_skips_fields_that_are_not_model_fields(extra_field):
    from tests.models import ModelWithCleanMethod

    form = Form.create(auto__model=ModelWithCleanMethod, fields__extra=extra_field)
    bound = form.bind(request=req('post', **{'name': 'field-invalid', 'other': '', 'extra': 'x', '-submit': ''}))
    assert list(bound.fields.keys())[0] == 'extra'
    response = bound.render_to_response()
    assert response.status_code == 200
    assert bound.get_errors() == {'fields': {'name': {'name is field invalid'}}}
    assert not ModelWithCleanMethod.objects.exists()


@override_settings(IOMMI_FULL_CLEAN=True)
@pytest.mark.django_db
def test_create_object_full_clean_only_validates_model_fields_on_the_form():
    # b is not blank=True, but it's not on the form, so it's not validated
    form = Form.create(auto__model=TFoo, auto__include=['a'])
    response = form.bind(request=req('post', a='1', **{'-submit': ''})).render_to_response()
    assert response.status_code == 302
    assert list(TFoo.objects.values_list('a', 'b')) == [(1, '')]


@pytest.mark.django_db
def test_crud_submit_display_name_and_title():
    foo = TFoo.objects.create(a=1, b='x')
    for form, expected_submit, expected_title in [
        (Form.create(auto__model=TFoo), 'Create', 'Create t foo'),
        (Form.edit(auto__instance=foo), 'Save', 'Edit t foo'),
        (Form.delete(auto__instance=foo), 'Delete', 'Delete t foo'),
    ]:
        bound = form.bind(request=req('get'))
        assert str(bound.actions.submit.display_name) == expected_submit
        assert str(bound.title) == expected_title

    assert Form.create(auto__model=TFoo, title='Custom').bind(request=req('get')).title == 'Custom'


def test_form_auto_and_explicit_model_is_an_error():
    with pytest.raises(AssertionError) as e:
        Form(auto__model=TFoo, model=TFoo).refine_done()

    assert str(e.value) == (
        "You can't use the auto feature and explicitly pass model. "
        "Either pass auto__model, or we will set the model for you from auto__instance"
    )


def test_field_parts_have_names_and_get_the_form_style():
    form = Form(
        iommi_style='bulma',
        fields__foo=Field(help_text='helpful'),
        fields__bar=Field(editable=False, initial='x'),
    ).bind(request=req('get'))
    foo = form.fields.foo
    assert [foo.input._name, foo.label._name, foo.help._name, foo.non_editable_input._name] == [
        'input',
        'label',
        'help',
        'non_editable_input',
    ]
    assert foo.input.__html__() == '<input class="input" id="id_foo" name="foo" type="text" value="">'
    assert foo.label.__html__() == '<label class="label" for="id_foo">Foo</label>'
    assert foo.help.__html__() == '<div class="help helptext">helpful</div>'
    assert (
        form.fields.bar.input.__html__()
        == '<input class="input" disabled id="id_bar" name="bar" type="text" value="x">'
    )


def test_textarea_renders_value_as_text():
    form = Form(
        fields__plain=Field.textarea(initial='hello'),
        fields__with_value_attr=Field.textarea(initial='hello', input__attrs__value='ignored'),
        fields__with_text=Field.textarea(initial='hello', input__children__text='preset'),
    ).bind(request=req('get'))
    assert form.fields.plain.input.__html__() == '<textarea id="id_plain" name="plain">hello</textarea>'
    assert (
        form.fields.with_value_attr.input.__html__()
        == '<textarea id="id_with_value_attr" name="with_value_attr">hello</textarea>'
    )
    assert form.fields.with_text.input.__html__() == '<textarea id="id_with_text" name="with_text">preset</textarea>'


def test_form_instance_evaluate_parameter():
    foo = TFoo(a=7, b='x')
    form = Form(instance=foo, fields__x=Field(initial=lambda instance, **_: f'a is {instance.a}')).bind(
        request=req('get')
    )
    assert form.fields.x.value == 'a is 7'


def test_choice_field_requires_choices():
    with pytest.raises(AssertionError) as e:
        Form(fields__foo=Field.choice()).bind(request=req('get'))

    assert str(e.value) == 'To use Field.choice, you must pass the choices list'


def test_form_attr_only_for_nested_forms():
    with pytest.raises(AssertionError) as e:
        Form(attr='foo', fields__x=Field()).bind(request=req('get'))

    assert str(e.value) == 'Set Form.attr only if the form is nested in another form.'


def test_form_layout_must_have_all_rendered_fields():
    from django.core.exceptions import ImproperlyConfigured

    from iommi.panel import Panel

    form = Form(
        fields__a=Field(),
        fields__b=Field(),
        # non rendered fields don't need to be in the layout
        fields__c=Field.non_rendered(initial=1),
        fields__nested=Form(fields__d=Field()),
        layout=Panel(dict(a=Panel.field())),
    )
    with pytest.raises(ImproperlyConfigured) as e:
        form.bind(request=req('get'))

    assert str(e.value) == (
        'Some fields are missing in self.layout. '
        'Either add them, exclude them, or set self.layout_render_unused_fields=True.\n'
        'Missing fields:\n'
        'b,\n'
        'd'
    )


def test_form_layout_name():
    from iommi.panel import Panel

    form = Form(fields__a=Field(), layout=Panel(dict(a=Panel.field()))).bind(request=req('get'))
    assert form.layout._name == 'layout'

    form = Form(fields__a=Field(), layout__children__a=Panel.field()).bind(request=req('get'))
    assert form.layout._name == 'layout'


def test_post_validation_error_is_reported_on_the_field():
    def post_validation(**_):
        raise ValidationError('nope')

    form = Form(
        fields__a=Field(post_validation=post_validation),
        actions__submit__post_handler=lambda **_: None,
    ).bind(request=req('post', a='1', **{'-submit': ''}))
    assert form.get_errors() == {'fields': {'a': {'nope'}}}


def test_field_errors_config():
    form = Form(
        fields__a=Field.integer(errors__attrs__class__my_errors=True),
        actions__submit__post_handler=lambda **_: None,
    ).bind(request=req('post', a='x', **{'-submit': ''}))
    assert 'my_errors' in form.fields.a.errors.attrs['class']
    assert 'my_errors' in form.fields.a.__html__()


def test_field_needs_a_form():
    with pytest.raises(AssertionError) as e:
        Field().bind(request=req('get'))

    assert str(e.value) == 'Each field needs a form.'
