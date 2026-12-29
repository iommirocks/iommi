import re
import warnings
from collections.abc import Callable
from contextlib import contextmanager
from datetime import (
    datetime,
    timedelta,
)
from decimal import (
    Decimal,
    InvalidOperation,
)
from functools import reduce
from itertools import groupby
from operator import or_
from typing import (
    Any,
)
from urllib.parse import urlparse

from django.conf import settings
from django.core.exceptions import NON_FIELD_ERRORS, ImproperlyConfigured, ObjectDoesNotExist, ValidationError
from django.core.validators import EMPTY_VALUES, URLValidator, validate_email
from django.db import (
    IntegrityError,
    models,
    transaction,
)
from django.db.models import (
    Case,
    IntegerField,
    ManyToManyField,
    Model,
    Q,
    QuerySet,
    When,
)
from django.http import HttpResponseRedirect
from django.http.response import HttpResponseBase
from django.template import Context
from django.template.context_processors import csrf as csrf_
from django.templatetags.static import static
from django.utils import timezone
from django.utils.functional import Promise
from django.utils.timezone import now
from django.utils.translation import gettext_lazy

from iommi._web_compat import (
    Template,
    format_html,
    get_template_types,
    render_template,
    safe_redirect_url,
)
from iommi.action import (
    Action,
    Actions,
    group_actions,
)
from iommi.attrs import Attrs
from iommi.base import (
    MISSING,
    NOT_BOUND_MESSAGE,
    build_as_view_wrapper,
    capitalize,
    get_display_name,
    items,
    keys,
    values,
)
from iommi.datetime_parsing import (
    parse_relative_date,
    parse_relative_datetime,
)
from iommi.declarative import declarative
from iommi.declarative.dispatch import dispatch
from iommi.declarative.namespace import EMPTY, Namespace, flatten, getattr_path, setattr_path, setdefaults_path
from iommi.endpoint import (
    DEFAULT_ACTION_FIELD,
    DISPATCH_PREFIX,
    is_post_target,
    post_dispatch_commands,
)
from iommi.error import Errors
from iommi.evaluate import (
    evaluate,
    evaluate_strict,
)
from iommi.fragment import Fragment, Header, Tag, TransientFragment, build_and_bind_h_tag
from iommi.from_model import (
    AutoConfig,
    NoRegisteredSearchFieldException,
    base_defaults_factory,
    create_members_from_model,
    get_search_fields,
    member_from_model,
    model_from_choices,
    related_choices_from_model_field,
)
from iommi.member import (
    bind_member,
    bind_members,
    refine_done_members,
)
from iommi.page import (
    Page,
)
from iommi.panel import Panel
from iommi.part import (
    Part,
    request_data,
)
from iommi.refinable import (
    EvaluatedRefinable,
    Prio,
    Refinable,
    RefinableMembers,
    SpecialEvaluatedRefinable,
    evaluated_refinable,
    refinable,
)
from iommi.shortcut import Shortcut, with_defaults
from iommi.sort_after import sort_after
from iommi.struct import Struct
from iommi.traversable import Traversable

# Prevent django templates from calling That Which Must Not Be Called
Namespace.do_not_call_in_templates = True

def field_defaults_factory(model_field):
    from django.db.models import BooleanField

    r = base_defaults_factory(model_field)

    if hasattr(model_field, 'null') and not isinstance(model_field, BooleanField):
        r['required'] = not model_field.null and not model_field.blank

    if isinstance(model_field, ManyToManyField):
        r['required'] = False

    if hasattr(model_field, 'null'):
        r['parse_empty_string_as_none'] = model_field.null

    return r


FULL_FORM_FROM_REQUEST = 'full_form_from_request'  # pragma: no mutate The string is just to make debugging nice
INITIALS_FROM_GET = 'initials_from_get'  # pragma: no mutate The string is just to make debugging nice


class FieldNameError(KeyError):
    pass


class NestedFormNameError(KeyError):
    pass


@contextmanager
def validation_errors_reported_on(obj):
    try:
        yield
    except ValidationError as e:
        for msg in e.messages:
            obj.add_error(msg)


def validate_object(form):
    """
    Validate `form.instance` before saving a create/edit form.

    Two behaviors are available, selected by the `IOMMI_FULL_CLEAN` setting:

    * `IOMMI_FULL_CLEAN = True` (opt-in): run full Django model validation
      (`Model.full_clean`) via `full_clean_object`, so a model's custom
      `clean()`/`clean_fields()` runs on save.
    * Default (not set / falsy): only run `validate_unique`/`validate_constraints`,
      the legacy behavior. A `DeprecationWarning` is emitted because the default
      will change to full validation in a future release.
    """
    if getattr(settings, 'IOMMI_FULL_CLEAN', False):
        full_clean_object(form)
        return

    warnings.warn(
        'iommi will call Model.full_clean() on form create/edit in a future release, '
        'which runs your model\'s clean()/clean_fields() on save. Set IOMMI_FULL_CLEAN = True '
        'to opt in to the new behavior now and silence this warning. The current behavior only '
        'validates uniqueness and constraints.',
        DeprecationWarning,
        stacklevel=2,
    )
    with validation_errors_reported_on(form):
        form.instance.validate_unique()
        if hasattr(form.instance, 'validate_constraints'):
            form.instance.validate_constraints()


def full_clean_object(form):
    """
    Run Django model validation (`Model.full_clean`) on `form.instance` and on any related
    model instances reached through a nested `attr` (e.g. a field with `attr='artist__name'`
    validates the `artist` instance too, since iommi saves it). Errors are routed onto the
    matching iommi fields (or the form for non-field errors).

    For each instance, model fields that aren't represented by a field on the form are
    excluded, mirroring how Django's `ModelForm` validates the model instance. Fields that
    iommi saves in a second phase (m2m, file fields) are also excluded: their values aren't
    on the instance yet when creating, and iommi handles their validation separately.

    Errors are routed by the model field's name (`field.model_field.name`), which is what
    `full_clean` keys `message_dict` by, so routing works regardless of what the iommi field
    is named. A `clean()` error keyed by a model field that has no corresponding field on the
    form (e.g. an excluded field) falls back to the form's global errors.
    """
    # Group the fields by the attr prefix that points at the model instance they write to.
    # `''` is `form.instance`; `'artist'` is `form.instance.artist`, etc.
    fields_by_prefix = {}
    for field in values(form.fields):
        if field.model_field is None or field.attr is None or field.extra.get('django_related_field', False):
            continue
        prefix, _, _ = field.attr.rpartition('__')
        fields_by_prefix.setdefault(prefix, {})[field.model_field.name] = field

    for prefix, fields_by_model_field_name in fields_by_prefix.items():
        if prefix:
            try:
                instance = getattr_path(form.instance, prefix)
            except (ObjectDoesNotExist, AttributeError):
                instance = None
        else:
            instance = form.instance
        if instance is None:
            continue

        exclude = [
            model_field.name
            for model_field in (*instance._meta.fields, *instance._meta.many_to_many)
            if model_field.name not in fields_by_model_field_name
        ]
        try:
            instance.full_clean(exclude=exclude)
        except ValidationError as e:
            if hasattr(e, 'error_dict'):
                for model_field_name, messages in e.message_dict.items():
                    target = (
                        form
                        if model_field_name == NON_FIELD_ERRORS
                        else fields_by_model_field_name.get(model_field_name, form)
                    )
                    for msg in messages:
                        target.add_error(msg)
            else:
                for msg in e.messages:
                    form.add_error(msg)


def bool_parse(string_value, **_):
    s = string_value.lower()
    if s in ('1', 'true', 't', 'yes', 'y', 'on'):
        return True
    elif s in ('0', 'false', 'f', 'no', 'n', 'off'):
        return False
    else:
        raise ValueError(gettext_lazy('{} is not a valid boolean value').format(string_value))


def related_multiple__read_from_instance(field, instance, **_):
    return getattr_path(instance, field.attr).all()


def related_multiple__write_to_instance(field, instance, value, **_):
    getattr_path(instance, field.attr).set(value or [])


# Backwards compatibility
many_to_many_factory_read_from_instance = related_multiple__read_from_instance
many_to_many_factory_write_to_instance = related_multiple__write_to_instance


_field_factory_by_field_type = {}
_related_field_factory_by_model = {}
_related_multiple_field_factory_by_model = {}


def register_field_factory(django_field_class, *, shortcut_name=MISSING, factory=MISSING, **kwargs):
    assert shortcut_name is not MISSING or factory is not MISSING
    if factory is MISSING:
        factory = Shortcut(call_target__attribute=shortcut_name, **kwargs)
    else:
        assert not kwargs, 'Can not provide both a factory and additional defaults separately'

    _field_factory_by_field_type[django_field_class] = factory


def register_related_field_factory(model, *, shortcut_name=MISSING, factory=MISSING, **kwargs):
    assert shortcut_name is not MISSING or factory is not MISSING
    if factory is MISSING:
        factory = Shortcut(call_target__attribute=shortcut_name, **kwargs)
    else:
        assert not kwargs, 'Can not provide both a factory and additional defaults separately'

    _related_field_factory_by_model[model] = factory


def register_related_multiple_field_factory(model, *, shortcut_name=MISSING, factory=MISSING, **kwargs):
    assert shortcut_name is not MISSING or factory is not MISSING
    if factory is MISSING:
        factory = Shortcut(call_target__attribute=shortcut_name, **kwargs)
    else:
        assert not kwargs, 'Can not provide both a factory and additional defaults separately'

    _related_multiple_field_factory_by_model[model] = factory


def create_object__post_handler(*, form, **kwargs):
    return create_or_edit_object__post_handler(form=form, is_create=True, **kwargs)


def edit_object__post_handler(*, form, **kwargs):
    return create_or_edit_object__post_handler(form=form, is_create=False, **kwargs)


def find_unique_prefixes(attributes):
    result = set()
    for attribute in attributes:
        prefix, _, _ = attribute.rpartition('__')
        parts = prefix.split('__')
        for i in range(len(parts)):
            result.add(tuple(parts[: i + 1]))
    return ['__'.join(p) for p in sorted(sorted(result), key=len)]


def save_nested_forms(form, request, **_):
    did_fail = False

    abort_on_fail = getattr(form.extra_evaluated, "nested_forms_abort_save_on_fail", False)

    class CallbackInvokingFailed(Exception):
        pass

    try:
        with transaction.atomic():
            for nested_form in form.nested_forms.values():
                for action in nested_form.actions.values():
                    if action.post_handler is None:
                        continue
                    if action.post_handler and action.invoke_callback(action.post_handler) is None:
                        did_fail = True
                        if abort_on_fail:
                            raise CallbackInvokingFailed()

                # Handle EditTables
                for action in getattr(nested_form, 'edit_actions', {}).values():
                    if action.post_handler is None:
                        continue
                    if action.post_handler and action.invoke_callback(action.post_handler) is None:
                        did_fail = True
                        if abort_on_fail:
                            raise CallbackInvokingFailed()

    except CallbackInvokingFailed:
        pass

    if not did_fail:
        if 'post_save' in form.extra:
            form.invoke_callback(form.extra.post_save)

        request.method = 'GET'

        return create_or_edit_object_redirect(
            is_create=False,
            redirect_to=form.extra.get('redirect_to', lambda **_: safe_redirect_url(request.POST.get('next', '.'), request, fallback='.')),
            redirect=form.extra.get('redirect', lambda redirect_to, **_: HttpResponseRedirect(redirect_to)),
            form=form,
        )


def create_or_edit_object__post_handler(*, form, is_create=None, **_):
    if not form.is_valid():
        return

    if is_create is None:
        is_create = form.instance is None

    form.extra.is_create = is_create

    if is_create:
        assert form.instance is None
        form.instance = form.invoke_callback(form.extra.new_instance)

        # `own_evaluate_parameters` can't be used here because it is calculated too early when the instance doesn't exist yet. So instead we have to insert it manually when we get it.
        # noinspection PyProtectedMember
        form._evaluate_parameters['instance'] = form.instance

        for field in values(form.fields):
            # two phase save for creation in django, have to save main object before related stuff
            if not field.extra.get('django_related_field', False):
                form.apply_field(field=field, instance=form.instance)

        validate_object(form)
        if not form.is_valid():
            return

        # two phase save for creation in django...
        form.invoke_callback(form.extra.pre_save_all_but_related_fields)
        form.invoke_callback(form.extra.save, model_object=form.instance)
        form.invoke_callback(form.extra.on_save_all_but_related_fields)

    form.apply(form.instance)

    if not is_create:
        validate_object(form)
        if not form.is_valid():
            return

    attributes = filter(None, [f.attr for f in form.fields.values()])

    form.invoke_callback(form.extra.pre_save)
    for prefix in find_unique_prefixes(attributes):
        model_object = form.instance
        if prefix:  # Might be ''
            model_object = getattr_path(model_object, prefix)
        form.invoke_callback(form.extra.save, model_object=model_object)
    form.invoke_callback(form.extra.on_save)

    return create_or_edit_object_redirect(is_create, form.extra.redirect_to, form.extra.redirect, form)


def default_endpoints__config(field: 'Field', **_) -> dict:
    return dict(
        name=field._name,
    )


def default_endpoints__validate(field: 'Field', **_) -> dict:
    return dict(
        valid=not bool(field._errors),
        errors=list(field._errors),
    )


def float_parse(string_value: str, **_):
    try:
        return float(string_value)
    except ValueError:
        # Acrobatics so we get equal formatting in python 2/3
        raise ValueError(gettext_lazy("Could not convert string to float: {}").format(string_value))


def int_parse(string_value: str, **_) -> int:
    try:
        return int(string_value)
    except ValueError:
        raise ValueError(gettext_lazy("Could not convert string to int: {}").format(string_value))


def choice_is_valid(field, parsed_data, **_):
    if not field.parse_empty_string_as_none and parsed_data == "":
        # django models.CharField(choices=..., blank=True, null=False) does not need to have an empty choice
        return True, ''
    return parsed_data in field.choices, gettext_lazy('{} not in available choices').format(parsed_data)


def choice_parse(form, field, string_value, **_):
    for choice in field.choices:
        if string_value == field.invoke_callback(field.choice_id_formatter, choice=choice):
            return choice

    if string_value in [None, '']:
        return None if field.parse_empty_string_as_none else ''

    return string_value


def choice_queryset__is_valid(field, parsed_data, **_):
    value = ", ".join(field.raw_data) if field.is_list else field.raw_data
    return (
        field.choices.filter(pk=parsed_data.pk).exists(),
        gettext_lazy('{} not in available choices').format(value),
    )


def choice_queryset__endpoint_handler(*, form, field, value, page_size=40, **_):
    from django.core.paginator import (
        EmptyPage,
        Paginator,
    )

    page = int(form.get_request().GET.get('page', 1))
    choices = field.extra.filter_and_sort(form=form, field=field, value=value)
    try:
        paginator = Paginator(choices, page_size)
        result = paginator.page(page)
        has_more = result.has_next()
    except EmptyPage:
        result = []
        has_more = False

    return dict(
        results=field.extra.model_from_choices(form, field, result),
        page=page,
        pagination=dict(
            more=has_more,
        ),
    )


def choice_queryset__extra__model_from_choices(form, field, choices):
    def traverse():
        for choice in choices:
            yield Struct(
                id=field.invoke_callback(field.choice_id_formatter, choice=choice),
                text=field.invoke_callback(field.choice_display_name_formatter, choice=choice),
            )

    return list(traverse())


def choice_queryset__extra__filter_and_sort(field, value, **_):
    assert field.search_fields is not None, f'There are no search_fields specified for {field._name}'
    assert isinstance(field.search_fields, tuple | list)
    if not value:
        return field.choices.order_by(*field.search_fields)

    q_objects = []

    def create_q_objects(suffix):
        q_objects.extend([Q(**{search_field + suffix: value}) for search_field in field.search_fields])

    create_q_objects(suffix='')
    create_q_objects(suffix='__istartswith')
    create_q_objects(suffix='__icontains')

    when_clauses = [When(q, then=rank) for rank, q in enumerate(q_objects)]
    choices = field.choices.annotate(
        iommi_ranking=Case(*when_clauses, default=len(q_objects) + 1, output_field=IntegerField())
    )

    return choices.filter(reduce(or_, q_objects)).order_by('iommi_ranking', *field.search_fields)


def choice_queryset__parse(field, string_value, **_):
    model = field.model or field.choices.model
    try:
        return field.choices.get(pk=string_value) if string_value else None
    except model.DoesNotExist as e:
        raise ValidationError(str(e))


datetime_iso_formats = [
    '%Y-%m-%d %H:%M:%S',
    '%Y-%m-%d %H:%M',
    '%Y-%m-%d %H',
    '%Y-%m-%dT%H:%M:%S',
    '%Y-%m-%dT%H:%M',
    '%Y-%m-%dT%H',
]


def datetime_parse(string_value, traversable=None, **_):
    def make_tz_aware_when_needed(value):
        if traversable is not None and evaluate_strict(
            traversable.extra_evaluated.is_tz_aware,
            **traversable.iommi_evaluate_parameters(),
        ):
            return timezone.make_aware(value)
        return value

    for iso_format in datetime_iso_formats:
        try:
            return make_tz_aware_when_needed(datetime.strptime(string_value, iso_format))
        except ValueError:
            pass
    result = parse_relative_datetime(string_value)
    if result is None:
        formats = ', '.join('"%s"' % x for x in datetime_iso_formats)
        raise ValidationError(
            gettext_lazy(
                'Time data "{string_value}" does not match any of the formats "now", {formats}, '
                'and is not a relative date like "2d" or "2 weeks ago"'
            ).format(
                string_value=string_value,
                formats=formats,
            )
        )
    return make_tz_aware_when_needed(result)


def datetime_render_value(field, value, **_):
    is_tz_aware = evaluate_strict(field.extra_evaluated.is_tz_aware, **field.iommi_evaluate_parameters())
    if field is not None and is_tz_aware:
        dt = timezone.localtime(value)
    else:
        dt = value
    return dt.strftime(datetime_iso_formats[0]) if value else ''


date_iso_format = '%Y-%m-%d'


def date_parse(string_value, **_):
    extra_information = ''
    try:
        return datetime.strptime(string_value, date_iso_format).date()
    except ValueError as e:
        msg = str(e)
        if False:  # so `makemessages` can find it
            gettext_lazy("out of range")
            gettext_lazy("unexpected extra characters")
        if 'out of range' in msg or 'must be in' in msg:
            extra_information = f' ({gettext_lazy("out of range")})'
        elif 'unconverted data remains' in msg:
            extra_information = f' ({gettext_lazy("unexpected extra characters")})'

    result = parse_relative_date(string_value)
    if result is None:
        formats = ', '.join('"%s"' % x for x in datetime_iso_formats)
        raise ValidationError(
            gettext_lazy(
                'Time data "{string_value}" does not match any of the formats "now", {formats}, '
                'and is not a relative date like "2d" or "2 weeks ago"{extra_information}'
            ).format(
                string_value=string_value,
                formats=formats,
                extra_information=extra_information,
            )
        )
    return result


def date_render_value(value, **_):
    return value.strftime(date_iso_format) if value else ''


time_iso_formats = [
    '%H:%M:%S',
    '%H:%M',
    '%H',
]


def time_parse(string_value, **_):
    if string_value.lower() == 'now':
        return now().time()
    for time_iso_format in time_iso_formats:
        try:
            return datetime.strptime(string_value, time_iso_format).time()
        except ValueError:
            pass
    formats = ', '.join('"%s"' % x for x in time_iso_formats)
    raise ValidationError(
        gettext_lazy('Time data "{string_value}" does not match any of the formats "now" or {formats}').format(
            string_value=string_value,
            formats=formats,
        )
    )


def time_render_value(value, **_):
    return value.strftime(time_iso_formats[0]) if value else ''


def decimal_parse(string_value, **_):
    try:
        return Decimal(string_value)
    except InvalidOperation:
        raise ValidationError(
            gettext_lazy("Invalid literal for Decimal: '{string_value}'").format(string_value=string_value)
        )


def url_parse(string_value, field=None, **_):
    if string_value == '' and field is not None and not field.required:
        return string_value
    return URLValidator()(string_value) or string_value


def file_write_to_instance(field, instance, value, **kwargs):
    Field.write_to_instance(field=field, instance=instance, value=value, **kwargs)


def email_parse(string_value, field=None, **_):
    if string_value == '' and field is not None and not field.required:
        return string_value
    string_value = string_value.lower()
    return validate_email(string_value) or string_value


def phone_number_is_valid(parsed_data, **_):
    return (
        # Groups of digits must have a separator between them. With an optional separator there are very many ways to
        # split a run of digits into groups, and for a number that doesn't match, the regex engine tries them all.
        re.match(r'^\+\d{1,3}([ \-]?\(\d+\))?[ \-]?\d+([ \-]\d+)*$', parsed_data),
        gettext_lazy(
            'Please use format +<country code> (XX) XX XX. Example of US number: +1 (212) 123 4567 or +1 212 123 4567'
        ),
    )


def duration_parse(string_value, **_):
    string_value = string_value.strip()
    if not string_value:
        return None

    suffix_to_kwarg = {
        's': 'seconds',
        'm': 'minutes',
        'h': 'hours',
        'd': 'days',
    }

    kwargs = {}

    for part in string_value.split(' '):
        m = re.match(r'(?P<number>\d+\.?\d*?)(?P<suffix>[a-zA-Z])', part)
        if not m:
            raise ValidationError(
                f'Invalid duration pattern "{part}". Durations are a number followed by a time unit, like d for days'
            )
        suffix = m.groupdict()['suffix']
        number = m.groupdict()['number']
        if suffix not in suffix_to_kwarg:
            raise ValidationError(f'Invalid suffix {suffix}. Valid suffixes: {", ".join(suffix_to_kwarg.keys())}')

        if suffix in kwargs:
            raise ValidationError(f'{suffix} specified twice')

        kwargs[suffix_to_kwarg[suffix]] = float(number) if '.' in number else int(number)

    return timedelta(**kwargs)


def duration_render_value(value, **_):
    if value is None:
        return ''
    s = value.total_seconds()
    hours, remainder = divmod(s, 3600)
    minutes, seconds = divmod(remainder, 60)
    result = []
    if hours:
        result.append(f'{hours:.2f}h')
    if minutes:
        result.append(f'{minutes:.2f}m')
    if seconds:
        result.append(f'{seconds:.2f}s')
    return ' '.join(result).replace('.00', '')


def default_input_id(field, **_):
    return f'id_{field.iommi_path.replace("/", "__")}'


def file__raw_data(form, field, **_):
    request = form.get_request()

    # delete__{field_name} are hidden inputs created by iommi.js when a user deletes files
    delete_field_name = f'delete__{field.iommi_path}'

    if field.is_list:
        existing_files = []
        if field.initial:
            deleted_files = request.POST.getlist(delete_field_name)
            for initial_file in field.initial:
                if initial_file.name not in deleted_files:
                    existing_files.append(initial_file)
        return existing_files + request.FILES.getlist(field.iommi_path)

    if field.iommi_path not in request.FILES:
        if field.initial and request.POST.get(delete_field_name) != field.initial.name:
            return field.initial
        return ''  # has to return '' and not None because of Field._validate()

    return request.FILES[field.iommi_path]


def boolean_tristate__parse(string_value, **_):
    if not string_value:
        return None
    return bool_parse(string_value)


def related__choices(traversable, **_):
    return related_choices_from_model_field(traversable.model_field)


class Field(Part, Tag):
    # language=rst
    """
    Class that describes a field, i.e. what input controls to render, the label, etc.

    See :doc:`Form` for more complete examples.

    The life cycle of the data is:

        1. `raw_data`: will be set if the corresponding key is present in the HTTP request
        2. `parsed_data`: set if parsing is successful, which only happens if the previous step succeeded
        3. `value`: set if validation is successful, which only happens if the previous step succeeded

    """

    tag: str = EvaluatedRefinable()
    attr: str = EvaluatedRefinable()
    display_name: str | None = EvaluatedRefinable()

    # raw_data/raw_data contains the strings grabbed directly from the request data
    # It is useful that they are evaluated for example when doing file upload. In that case the data is on request.FILES, not request.POST so we can use this to grab it from there
    raw_data: str = Refinable()  # raw_data is evaluated, but in a special way

    parse_empty_string_as_none: bool = EvaluatedRefinable()
    # parsed_data/parsed_data contains data that has been interpreted, but not checked for validity or access control
    parsed_data: Any = SpecialEvaluatedRefinable()

    initial: Any = SpecialEvaluatedRefinable()
    template: str | Template = EvaluatedRefinable()

    attrs: Attrs = SpecialEvaluatedRefinable()
    required: bool = EvaluatedRefinable()

    input: Fragment = Refinable()
    label: Fragment | None = Refinable()
    non_editable_input: Fragment = Refinable()
    help: Fragment | str = Refinable()

    is_list: bool = EvaluatedRefinable()
    is_boolean: bool = EvaluatedRefinable()
    model: type[Model] | None = SpecialEvaluatedRefinable()
    model_field: models.Field | None = Refinable()
    model_field_name = Refinable()
    # Set by `from_model()`/`auto__` to a Namespace of deferred `_from_model` arguments; resolved
    # by `resolve_config_from_model` when the container is refined. See `iommi/from_model.py`.
    config_from_model: Namespace = Refinable()

    editable: bool = EvaluatedRefinable()
    strip_input: bool = EvaluatedRefinable()

    choices: Callable[..., list[Any]] = SpecialEvaluatedRefinable()
    choice_id_formatter: Callable[..., str] = Refinable()
    choice_display_name_formatter: Callable[..., str] = Refinable()
    choice_to_optgroup: Callable[..., str | None] | None = Refinable()

    search_fields = Refinable()
    errors: Errors = Refinable()

    empty_label: str = EvaluatedRefinable()

    group: str = EvaluatedRefinable()

    class Meta:
        attrs__class = EMPTY
        attrs__style = EMPTY
        errors = EMPTY

    @with_defaults(
        tag='div',
        input__attrs__type='text',
        input__tag='input',
        label__tag='label',
        help__attrs__class__helptext=True,
        help__tag='div',
        attr=MISSING,
        display_name=MISSING,
        parse_empty_string_as_none=True,
        required=True,
        is_list=False,
        is_boolean=False,
        editable=True,
        strip_input=True,
        endpoints__config__func=default_endpoints__config,
        endpoints__validate__func=default_endpoints__validate,
        label__call_target=Fragment,
        label__attrs__for=default_input_id,
        help__call_target=Fragment,
        input__call_target=Fragment,
        input__attrs__id=default_input_id,
        input__attrs__name=lambda field, **_: field.iommi_path,
        input__extra__placeholder='',
        non_editable_input=dict(
            call_target=Fragment,
            children__text=lambda fragment, field, **_: None if fragment.tag == 'input' else field.rendered_value,
            attrs__value=lambda fragment, field, **_: field.rendered_value if fragment.tag == 'input' and not fragment.template else None,
        ),
        initial=MISSING,
        choice_to_optgroup=None,
        choice_id_formatter=lambda choice, **_: '%s' % choice,
        choice_display_name_formatter=lambda choice, **_: '%s' % choice,
        group=MISSING,
        empty_label='---',
    )
    def __init__(self, **kwargs):
        # language=rst
        """
        Note that, in addition to the parameters with the defined behavior below, you can pass in any keyword argument you need yourself, including callables that conform to the protocol, and they will be added and evaluated as members.

        All these parameters can be callables, and if they are, will be evaluated with the keyword arguments form and field. The only exceptions are `is_valid` (which gets `form`, `field` and `parsed_data`), `render_value` (which takes `form`, `field` and `value`) and `parse` (which gets `form`, `field`, `string_value`). Example of using a lambda to specify a value:

        .. code-block:: python

                Field(attrs__id=lambda form, field: 'my_id_%s' % field._name)

        :param after: Set the order of fields, see the `howto <https://docs.iommi.rocks/cookbook_forms.html#how-do-i-change-the-order-of-the-fields>`_ for an example.
        :param initial: Initial value of the field
        :param attr: The attribute path to apply or get the data from. For example using `foo__bar__baz` will result in `your_instance.foo.bar.baz` being set by the `apply()` function. Setting this to `None` will mean no attribute is read or written by `apply()`. Defaults to same as `name`.
        :param attrs: A dict containing any custom html attributes to be sent to the `input__template`.
        :param display_name: The text in the HTML label tag. Default: `capitalize(name).replace('_', ' ')`
        :param template: Django template filename or `Template` instance for the entire row. Normally you shouldn't need to override on this level. Prefer overriding `input__template`, `label__template` or `error__template` as needed.
        :param input__template: Django template filename or `Template` instance for the template for just the input control.
        :param label__template: Django template filename or `Template` instance for the template for just the label tag.
        :param required: If the field is a required field. Default: `True`
        :param help_text: The help text will be grabbed from the django model if specified and available.

        :param editable: Is this field editable.
        :param strip_input: Runs the input data through standard python .strip() before passing it to the parse function (can NOT be callable). Default: `True`
        :param is_list: Interpret request data as a list (can NOT be a callable). Default: `False`
        :param read_from_instance: Callback to retrieve value from edited instance. Invoked with parameters field and instance.
        :param write_to_instance: Callback to write value to instance. Invoked with parameters field, instance and value.
        :param choice_id_formatter: Callback given the keyword argument `choice` in addition to standard parameters, to obtain the string value to represent the identity of a given `choice`. Default implementation will use `str(choice)`
        :param choice_display_name_formatter: Callback given the keyword argument `choice` in addition to standard parameters, to obtain the display name representing a given choice to the end user. Default implementation will use `str(choice)`
        :param choice_to_optgroup: Callback to generate the optgroup for the given choice. It will get the keyword argument `choice`. It should return None if the choice should not be grouped.
        """
        super(Field, self).__init__(**kwargs)

    def on_refine_done(self):
        model_field = self.model_field
        if model_field and model_field.remote_field:
            self.model = model_field.remote_field.model
        elif isinstance(self.model, SpecialEvaluatedRefinable):
            self.model = None

        # value/value_data_list is the final step that contains parsed and valid data
        self.value = None

        self.iommi_namespace.set(
            'non_editable_input',
            Namespace(
                {
                    **flatten(self.iommi_namespace.get('input', Namespace())),
                    **self.iommi_namespace.get('non_editable_input', Namespace()),
                }
            ),
        )
        self.non_editable_input = self.iommi_namespace.get('non_editable_input')(
            _name='non_editable_input',
        ).refine_done(parent=self)
        self.input = self.input(_name='input').refine_done(parent=self)
        self.label = self.label(_name='label').refine_done(parent=self)
        self.help = self.help(_name='help').refine_done(parent=self)
        self._parsed_data = self.parsed_data
        self._raw_data = self.raw_data

        super(Field, self).on_refine_done()

        if 'choice' in getattr(self, 'iommi_shortcut_stack', []):
            assert (
                self.iommi_namespace.get('choices') is not None
            ), 'To use Field.choice, you must pass the choices list'

    @property
    def form(self):
        return self.iommi_evaluate_parameters().get('form')

    # noinspection PyUnusedLocal
    @staticmethod
    @refinable
    def is_valid(form: 'Form', field: 'Field', parsed_data: Any, **_) -> tuple[bool, str]:
        # language=rst
        """
        Validation function. Should return a tuple of `(bool, reason_for_failure_if_bool_is_false)` or raise `ValidationError`.

        .. code-block:: python

            form = Form.create(
                auto__model=Artist,
                fields__name__is_valid=lambda parsed_data, **_: (parsed_data.startswith('H'), 'Must start with H!'),
            )

            # @test
            show_output(form.bind(request=req('post', **{'-submit': '', 'name': 'blizzard of ozz'})))
            # @end
        """
        # this code is based on django.forms.fields.Field.validate()
        if field.model_field and field.model_field.validators:
            if parsed_data not in EMPTY_VALUES:
                for validator in field.model_field.validators:
                    validator(parsed_data)

        return True, ''

    # noinspection PyUnusedLocal
    @staticmethod
    @refinable
    def parse(form: 'Form', field: 'Field', string_value: str, **_) -> Any:
        # language=rst
        """
        Parse function. Default just returns the string input unchanged. This function can raise `ValueError` or `ValidationError` to produce a field error message.
        """

        del form, field
        return string_value

    @staticmethod
    @refinable
    def post_validation(form: 'Form', field: 'Field', **_) -> None:
        pass

    @staticmethod
    @refinable
    def render_value_on_error(field, **_) -> str:
        return field.raw_data

    @staticmethod
    @refinable
    def render_value(form: 'Form', field: 'Field', value: Any, **kwargs) -> str:
        # language=rst
        """
        Render the parsed and validated value into a string. Default just converts to `str`.

        .. code-block:: python

            sentinel = '!!custom!!'
            form = Form(
                fields__foo=Field(
                    initial='not sentinel value',
                    render_value=lambda form, field, value, **_: sentinel,
                )
            )

            # @test
            show_output(form)
            assert sentinel in form.bind(request=req('get')).__html__()
            # @end
        """

        if isinstance(value, list | QuerySet):
            return ', '.join(field.render_value(form=form, field=field, value=v, **kwargs) for v in value)
        else:
            return f'{value}' if value is not None else ''

    # grab help_text from model if applicable
    # noinspection PyProtectedMember
    @staticmethod
    @evaluated_refinable
    def help_text(field, **_):
        if field.model_field is None:
            return ''
        return getattr(field.model_field, 'help_text', '')

    @staticmethod
    @refinable
    def read_from_instance(field: 'Field', instance: Any, **_) -> Any:
        return getattr_path(instance, field.attr)

    @staticmethod
    @refinable
    def write_to_instance(field: 'Field', instance: Any, value: Any, **_) -> None:
        setattr_path(instance, field.attr, value)

    def add_error(self, msg):
        assert msg
        self._errors.add(msg)
        self.form._valid = False

    def bind_from_instance(self):
        self.raw_data = self._raw_data
        self.parsed_data = self._parsed_data
        self._errors = set()
        self.choices = evaluate_strict(self.choices, **self.iommi_evaluate_parameters())
        if isinstance(self.choices, QuerySet):
            # Clone queryset to avoid accidental caching across requests. After evaluating, since
            # a callable can hand back a shared queryset too, like a Column's filter and bulk fields do.
            self.choices = self.choices.all()
        self.editable = evaluate_strict(self.editable, **self.iommi_evaluate_parameters())
        self.initial = evaluate_strict(self.initial, **self.iommi_evaluate_parameters())
        self._read_initial()

        if not self.editable:
            self.value = self.initial
            self.parsed_data = MISSING
        else:
            self._read_raw_data()

            self.parsed_data = evaluate_strict(self.parsed_data, **self.iommi_evaluate_parameters())
            self._parse()

            self._validate()

        if not self.editable:
            self.input = self.non_editable_input
        bind_member(self, name='input')

        if self.is_boolean:
            if 'checked' not in self.input.attrs and self.value:
                self.input.attrs.checked = ''
                self.input.attrs.pop('value', None)
        else:
            if self.input.tag == 'textarea':
                if 'value' in self.input.attrs:
                    self.input.attrs.pop('value')
                if not self.input.children.get('text'):
                    self.input.children['text'] = self.rendered_value
            elif 'value' not in self.input.attrs:
                self.input.attrs.value = self.rendered_value

    def on_bind(self) -> None:
        self._errors: set[str] = set()

        form = self.form
        assert form is not None, "Each field needs a form."

        form.all_fields[self._name] = self

        if self.attr is MISSING:
            self.attr = self._name
        if self.display_name is MISSING:
            self.display_name = get_display_name(self)

        self.errors = Errors(parent=self, **self.errors)

        if not form.editable:
            self.editable = False

        # Not strict evaluate on purpose
        self.model = evaluate(self.model, **self.iommi_evaluate_parameters())

        self.required = evaluate_strict(self.required, **self.iommi_evaluate_parameters())

        self.bind_from_instance()

        bind_member(self, name='label')
        if self.label is not None:
            self.label.children.text = evaluate_strict(
                self.display_name,
                **self.iommi_evaluate_parameters(),
            )

        if self.display_name is None:
            self.label = None

        bind_member(self, name='non_editable_input')

        bind_member(self, name='help')
        if self.help is not None:
            help_text = evaluate_strict(self.help_text, **self.iommi_evaluate_parameters())
            self.help.children = dict(text=help_text)
        else:
            help_text = ''
        if not help_text:
            # To render cleanly in templates:
            self.help = ''

        if self.model and self.include and not self.search_fields:
            try:
                self.search_fields = get_search_fields(model=self.model)
            except NoRegisteredSearchFieldException:
                self.search_fields = ['pk']

    def _parse(self):
        if self.parsed_data is not None:
            return

        if self.form.mode is INITIALS_FROM_GET and self.raw_data is None:
            return

        if self.is_list:
            if self.raw_data is not None:
                self.parsed_data = [self._parse_raw_value(x) for x in self.raw_data]
            else:
                self.parsed_data = None
        elif self.is_boolean:
            self.parsed_data = self._parse_raw_value('0' if self.raw_data is None else self.raw_data)
        else:
            if self.raw_data == '' and self.parse_empty_string_as_none:
                self.parsed_data = None
            elif self.raw_data is not None:
                self.parsed_data = self._parse_raw_value(self.raw_data)
            else:
                self.parsed_data = None

    def _parse_raw_value(self, raw_data):
        with validation_errors_reported_on(self):
            try:
                return self.invoke_callback(self.parse, string_value=raw_data)
            except ValueError as e:
                msg = str(e)
                assert msg != ''
                self.add_error(msg)

    def _validate(self):
        form = self.form
        if form.mode is INITIALS_FROM_GET and (self.raw_data is None or (self.raw_data == [] and self.is_list)):
            self.value = self.initial
            return

        value = None
        if self.is_list:
            if self.parsed_data is not None:
                value = [self._validate_parsed_data(x) for x in self.parsed_data if x is not None]
        else:
            if self.parsed_data is not None:
                value = self._validate_parsed_data(self.parsed_data)

        assert not callable(self.required)

        if not self._errors:
            if (
                form.mode is FULL_FORM_FROM_REQUEST
                and self.required
                and (value == [] if self.is_list else value in [None, ''])
            ):
                self.add_error(gettext_lazy('This field is required'))
            else:
                self.value = value
        else:
            assert self.form._valid is False

    def _validate_parsed_data(self, value):
        with validation_errors_reported_on(self):
            is_valid, error = self.invoke_callback(self.is_valid, parsed_data=value)
            if is_valid and not self.errors and self.parsed_data is not None and not self.is_list:
                value = self.parsed_data
            elif not is_valid and self.form.mode:
                if not isinstance(error, set):
                    error = {error}
                for e in error:
                    self.add_error(e)
        return value

    def _read_initial(self):
        form = self.form
        if self.initial is MISSING and self.include and self.attr:
            if form.instance is not None:
                try:
                    self.initial = self.invoke_callback(self.read_from_instance, instance=form.instance)
                except (ObjectDoesNotExist, AttributeError, ValueError):
                    if not form.instance._state.adding:
                        raise
            elif form.model is not None:
                try:
                    self.initial = self.invoke_callback(self.read_from_instance, instance=form.model())
                except (ObjectDoesNotExist, AttributeError, ValueError):
                    pass

        if self.initial is MISSING:
            self.initial = None

    def _read_raw_data(self):
        # The client might have refined raw_data. If so evaluate it.
        if self.raw_data is not None:
            self.raw_data = evaluate_strict(self.raw_data, **self.iommi_evaluate_parameters())
            if self.raw_data is not None:
                return

        # Otherwise get it from the request
        form = self.form

        if self.is_list:
            try:
                # django and similar
                # noinspection PyUnresolvedReferences
                raw_data = form._request_data.getlist(self.iommi_path)
            except AttributeError:  # pragma: no cover
                # werkzeug and similar
                raw_data = form._request_data.get(self.iommi_path)

            if raw_data and self.strip_input:
                raw_data = [x.strip() for x in raw_data]

            if raw_data is not None:
                self.raw_data = raw_data
        else:
            self.raw_data = form._request_data.get(self.iommi_path)
            if self.raw_data and self.strip_input:
                self.raw_data = self.raw_data.strip()

    def own_evaluate_parameters(self):
        return dict(field=self)

    def get_errors(self):
        return self._errors

    @property
    def rendered_value(self):
        if self.errors:
            return self.invoke_callback(self.render_value_on_error, value=self.value)
        return self.invoke_callback(self.render_value, value=self.value)

    def _build_option(self, choice):
        # The legacy structure is `(choice, id, display_name, is_selected)`
        return (
            choice,
            self.invoke_callback(self.choice_id_formatter, choice=choice),
            self.invoke_callback(self.choice_display_name_formatter, choice=choice),
            ((choice == self.value) if not self.is_list else (self.value is not None and choice in self.value)),
        )

    @property
    def choice_to_options_selected(self):
        if self.value is None:
            return []

        if self.is_list:
            return [self._build_option(v) for v in self.value]
        else:
            return [self._build_option(self.value)]

    @property
    def choice_tuples(self):
        result = []
        if not self.required and not self.is_list:
            result.append(
                # choice, id, display_name, selected, index
                (None, '', (self.empty_label), (not bool(self.value)), 0)
            )
        for i, choice in enumerate(self.choices):
            result.append(self._build_option(choice) + (i + 1,))

        return result

    @property
    def grouped_choice_tuples(self):
        if self.choice_to_optgroup is None:
            return [(None, self.choice_tuples)]
        else:
            groups = []
            current_group_name = None
            current_group = []
            groups.append((current_group_name, current_group))
            for choice_tuple in self.choice_tuples:
                choice = choice_tuple[0]
                group_name = self.invoke_callback(self.choice_to_optgroup, choice=choice)
                if current_group_name != group_name:
                    current_group_name = group_name
                    current_group = []
                    groups.append((current_group_name, current_group))
                current_group.append(choice_tuple)
            return groups

    @classmethod
    @dispatch
    def from_model(cls, model=None, model_field_name=None, model_field=None, **kwargs):
        """
        Create a `Field` from a Django model field.

        When used declaratively inside a `Form`, you normally don't need to pass anything:
        the model is taken from the containing form and the model field name from the field's
        own name. This works because resolution is deferred until the form is bound, by which
        point both are known.

        .. code-block:: python

            class AlbumForm(Form):
                name = Field.from_model()

        Pass `attr` (using `__` to drill down) to read a field from a related model:

        .. code-block:: python

            class AlbumForm(Form):
                artist_name = Field.from_model(attr='artist__name')

        The explicit `model`, `model_field_name` and `model_field` parameters are still
        accepted for the rare cases where the field can't be inferred from context (e.g. when
        not declared on a form), but are no longer required.
        """
        # Resolution is deferred: we store the arguments in `config_from_model` and return a bare
        # placeholder. The actual field type is resolved by `resolve_config_from_model` once the
        # containing `Form` is refined and its model (and this field's name) are known.
        return cls(
            config_from_model=Namespace(
                model=model,
                model_field_name=model_field_name,
                model_field=model_field,
                **kwargs,
            ),
        )

    @classmethod
    @dispatch
    def _from_model(cls, model=None, model_field_name=None, model_field=None, **kwargs):
        return member_from_model(
            cls=cls,
            model=model,
            factory_lookup=_field_factory_by_field_type,
            factory_lookup_register_function=register_field_factory,
            related_factory_lookup=_related_field_factory_by_model,
            related_multiple_factory_lookup=_related_multiple_field_factory_by_model,
            defaults_factory=field_defaults_factory,
            model_field_name=model_field_name,
            model_field=model_field,
            **kwargs,
        )

    @dispatch(
        render=EMPTY,
    )
    def __html__(self, *, render=None):
        assert not render
        if self.template:
            return render_template(
                self.get_request(),
                self.template,
                self.iommi_evaluate_parameters(),
            )

        f = TransientFragment(
            tag=self.tag,
            parent=self,
            attrs=self.attrs,
            children=dict(
                label=self.label,
                input=self.input,
                help=self.help,
                errors=self.errors,
            ),
        )

        f.children = sort_after(f.children)

        return f.__html__()

    @classmethod
    @with_defaults(
        input__attrs__type='hidden',
        attrs__style__display='none',
    )
    def hidden(cls, **kwargs):
        return cls(**kwargs)

    @classmethod
    @with_defaults(
        input__attrs__type='text',
    )
    def text(cls, **kwargs):
        return cls(**kwargs)

    @classmethod
    @with_defaults(
        input__tag='textarea',
        input__attrs__type=None,
        input__attrs__value=None,
        input__children__text=lambda field, **_: field.rendered_value,
    )
    def textarea(cls, **kwargs):
        return cls(**kwargs)

    @classmethod
    @with_defaults
    def number(cls, **kwargs):
        return cls(**kwargs)

    @classmethod
    @with_defaults(
        parse=int_parse,
    )
    def integer(cls, **kwargs):
        return cls.number(**kwargs)

    @classmethod
    @with_defaults(
        parse=float_parse,
    )
    def float(cls, **kwargs):
        return cls.number(**kwargs)

    @classmethod
    @with_defaults(
        input__attrs__type='password',
        render_value=lambda **_: '',
        render_value_on_error=lambda **_: '',
    )
    def password(cls, **kwargs):
        return cls(**kwargs)

    # Boolean field. Tries hard to parse a boolean value from its input.
    @classmethod
    @with_defaults(
        parse=bool_parse,
        required=False,
        is_boolean=True,
    )
    def boolean(cls, **kwargs):
        return cls(**kwargs)

    @classmethod
    @with_defaults(
        required=True,
        is_list=False,
        is_valid=choice_is_valid,
        input__attrs__multiple=lambda field, **_: True if field.is_list else None,
        parse=choice_parse,
    )
    def choice(cls, **kwargs):
        """
        Shortcut for single choice field. If required is false it will automatically add an option first with the value '' and the title '---'. To override that text pass in the parameter empty_label.
        """
        return cls(**kwargs)

    @classmethod
    @with_defaults
    def choice_searchable(cls, **kwargs):
        """
        Shortcut for single choice field, but with select2.
        """
        return cls.choice(**kwargs)

    @classmethod
    @with_defaults(
        choices=[True, False],
        choice_id_formatter=lambda choice, **_: 'true' if choice else 'false',
        choice_display_name_formatter=lambda choice, **_: gettext_lazy('Yes') if choice else gettext_lazy('No'),
        parse=boolean_tristate__parse,
        required=False,
    )
    def boolean_tristate(cls, **kwargs):
        return cls.choice(**kwargs)

    @classmethod
    @with_defaults(
        parse=choice_queryset__parse,
        choice_id_formatter=lambda choice, **_: choice.pk,
        endpoints__choices__func=choice_queryset__endpoint_handler,
        is_valid=choice_queryset__is_valid,
        extra__filter_and_sort=choice_queryset__extra__filter_and_sort,
        extra__model_from_choices=choice_queryset__extra__model_from_choices,
    )
    def choice_queryset(cls, **kwargs):
        choices = kwargs.get('choices')
        if 'model' not in kwargs and choices is not None:
            if isinstance(choices, QuerySet):
                kwargs['model'] = choices.model
            elif 'model_field' not in kwargs:
                model_from_choices(choices)  # will assert with helpful message
        return cls.choice(**kwargs)

    @classmethod
    @with_defaults(
        is_list=True,
    )
    def multi_choice(cls, **kwargs):
        return cls.choice(**kwargs)

    @classmethod
    @with_defaults(
        is_list=True,
    )
    def multi_choice_queryset(cls, **kwargs):
        return cls.choice_queryset(**kwargs)

    @classmethod
    @with_defaults(
        input__attrs__id=None,
        extra_evaluated__id=default_input_id,
    )
    def radio(cls, **kwargs):
        return cls.choice(**kwargs)

    @classmethod
    @with_defaults(
        input__attrs__id=None,
        extra_evaluated__id=default_input_id,
    )
    def checkboxes(cls, **kwargs):
        return cls.multi_choice(**kwargs)

    @classmethod
    @with_defaults(
        parse=datetime_parse,
        render_value=datetime_render_value,
        extra_evaluated__is_tz_aware=lambda **_: settings.USE_TZ,
    )
    def datetime(cls, **kwargs):
        return cls(**kwargs)

    @classmethod
    @with_defaults(
        parse=date_parse,
        render_value=date_render_value,
    )
    def date(cls, **kwargs):
        return cls(**kwargs)

    @classmethod
    @with_defaults(
        parse=time_parse,
        render_value=time_render_value,
    )
    def time(cls, **kwargs):
        return cls(**kwargs)

    @classmethod
    @with_defaults(
        parse=decimal_parse,
    )
    def decimal(cls, **kwargs):
        return cls.number(**kwargs)

    @classmethod
    @with_defaults(
        input__attrs__type='url',
        parse=url_parse,
    )
    def url(cls, **kwargs):
        return cls(**kwargs)

    @classmethod
    @with_defaults(
        input__attrs__type='file',
        raw_data=file__raw_data,
        write_to_instance=file_write_to_instance,
        # Prevent double save. See https://github.com/iommirocks/iommi/issues/419
        extra__django_related_field=True,
        input__attrs__multiple=lambda field, **_: True if field.is_list else None,
        extra_evaluated__show_thumbs=True,
        **{
            'attrs__data-iommi-extended-file-field': True,
            'attrs__data-iommi-extended-file-with-thumbs': lambda field, **_: field.extra_evaluated.show_thumbs,
            # for JS thumb generating when image.size > 1MB:
            'attrs__data-iommi-extended-file-thumb-width': 100,
            'attrs__data-iommi-extended-file-thumb-height': 100,
            'attrs__data-iommi-extended-file-loading-icon': lambda **_: static('images/iommi-icons/spinner.svg'),
        }
    )
    def file(cls, **kwargs):
        return cls(**kwargs)

    @classmethod
    @with_defaults
    def dropfile(cls, **kwargs):
        return cls.file(**kwargs)

    @classmethod
    @with_defaults
    def image(cls, **kwargs):
        return cls.file(**kwargs)

    @classmethod
    @with_defaults
    def dropimage(cls, **kwargs):
        return cls.dropfile(**kwargs)

    # Shortcut to create a fake input that performs no parsing but is useful to separate sections of a form.
    @classmethod
    @with_defaults(
        editable=False,
        attr=None,
    )
    def heading(cls, **kwargs):
        return cls(**kwargs)

    @classmethod
    @with_defaults(
        editable=False,
        attr=None,
    )
    def info(cls, value, **kwargs):
        """
        Shortcut to create an info entry.
        """
        instance = cls(**kwargs)
        instance = instance.refine(
            Prio.shortcut,
            initial=value,
        )
        return instance

    @classmethod
    @with_defaults(
        input__attrs__type='email',
        parse=email_parse,
    )
    def email(cls, **kwargs):
        return cls(**kwargs)

    @classmethod
    @with_defaults(
        is_valid=phone_number_is_valid,
    )
    def phone_number(cls, **kwargs):
        return cls(**kwargs)

    @classmethod
    @with_defaults(
        template=Template(''),
        editable=False,
    )
    def non_rendered(cls, **kwargs):
        return cls(**kwargs)

    @classmethod
    @with_defaults(
        choices=related__choices,
    )
    def related(cls, model_field, model=None, multi_select=None, **kwargs):
        del model
        # `multi_select` is kept for backwards compatibility, it's the same as `is_list`
        if multi_select is not None:
            kwargs.setdefault('is_list', multi_select)
        return cls.choice_queryset(model_field=model_field, **kwargs)

    @classmethod
    @with_defaults
    def foreign_key(cls, model_field, model=None, **kwargs):
        return cls.related(model_field=model_field, model=model, **kwargs)

    @classmethod
    @with_defaults(
        editable=False,
        display_name=lambda field, **_: capitalize(field.model_field.related_model._meta.verbose_name_plural),
        choices=related__choices,
        extra__django_related_field=True,
    )
    def foreign_key_reverse(cls, **kwargs):
        return cls.related_multiple(**kwargs)

    @classmethod
    @with_defaults(
        display_name=lambda field, **_: capitalize(field.model_field.remote_field.model._meta.verbose_name_plural),
        choices=related__choices,
        read_from_instance=related_multiple__read_from_instance,
        write_to_instance=related_multiple__write_to_instance,
        extra__django_related_field=True,
    )
    def related_multiple(cls, **kwargs):
        return cls.multi_choice_queryset(**kwargs)

    @classmethod
    @with_defaults()
    def many_to_many(cls, **kwargs):
        return cls.related_multiple(**kwargs)

    @classmethod
    @with_defaults()
    def many_to_many_reverse(cls, **kwargs):
        return cls.related_multiple(**kwargs)

    @classmethod
    @with_defaults
    def hardcoded(cls, **kwargs):
        assert 'parsed_data' in kwargs, 'Specify a hardcoded value by passing `parsed_data`'
        return cls(template='iommi/blank.html', **kwargs)

    @classmethod
    @with_defaults(
        parse=duration_parse,
        render_value=duration_render_value,
    )
    def duration(cls, **kwargs):
        return cls.text(**kwargs)


def is_django_promise_with_string_proxy(redirect_to):
    if not isinstance(redirect_to, Promise):
        return False
    # django 5.0+ uses _kw and _args
    kwargs = getattr(redirect_to, '_proxy____kw', getattr(redirect_to, '_kw', None))
    args = getattr(redirect_to, '_proxy____args', getattr(redirect_to, '_args', None))
    return isinstance(redirect_to, Promise) and kwargs == {} and len(args) == 1 and isinstance(args[0], str)


def create_or_edit_object_redirect(is_create, redirect_to, redirect, form):
    if callable(redirect_to):
        redirect_to = form.invoke_callback(redirect_to)
    assert (
        redirect_to is None or isinstance(redirect_to, str) or is_django_promise_with_string_proxy(redirect_to)
    ), 'redirect_to must be a str or callable'
    if redirect_to is None:
        next_url = form.get_request().POST.get('next')
        if next_url:
            redirect_to = safe_redirect_url(next_url, form.get_request(), fallback=None)
    if redirect_to is None:
        if is_create:
            redirect_to = "../"
        else:
            redirect_to = (
                "../../"  # We guess here that the path ends with '<pk>/edit/' so this should end up at a good place
            )
    response = redirect(redirect_to=redirect_to, **form.iommi_evaluate_parameters())
    assert isinstance(response, HttpResponseBase), 'redirect must return a http response'
    return response


def delete_object__post_handler(form, **_):
    instance = form.instance
    form.invoke_callback(form.extra.on_delete)
    if instance.pk is not None:  # Check if already deleted by the callback
        try:
            instance.delete()
        except IntegrityError as e:
            objects = getattr(e, 'restricted_objects', None)
            if objects is None:
                objects = getattr(e, 'protected_objects', None)
            if objects is None:
                # This message must match the one in Django exactly to get translations for free
                form.add_error(f'{gettext_lazy("Cannot delete %(name)s") % {"name": str(instance)}}: {e}')
                return

            # This message must match the one in Django exactly to get translations for free
            # language=html
            form.add_error(
                Template(
                    """
                        {% load i18n %}
                        <p>{% blocktrans with escaped_object=object %}Deleting the {{ object_name }} '{{ escaped_object }}' would require deleting the following protected related objects:{% endblocktrans %}</p>

                        <ul>
                            {% for obj in restricted_objects %}
                                <li>
                                    {% if obj.get_absolute_url %}
                                        <a href="{{ obj.get_absolute_url }}">{{ obj }}</a>
                                    {% else %}
                                        {{ obj }}
                                    {% endif %}
                                </li>
                            {% endfor %}
                        </ul>
                    """
                ).render(
                    context=Context(
                        dict(
                            restricted_objects=objects,
                            object=instance,
                            object_name=instance._meta.verbose_name,
                        )
                    )
                )
            )
            return None

    return create_or_edit_object_redirect(
        is_create=False,
        redirect_to=form.extra.redirect_to,
        redirect=form.extra.redirect,
        form=form,
    )


# noinspection PyUnreachableCode
if False:
    # These are needed to make makemessages collect these strings
    gettext_lazy('create')
    gettext_lazy('edit')
    gettext_lazy('delete')


class FormAutoConfig(AutoConfig):
    """
    :param instance: An instance of a Django model. If this field is specified, the `model` attribute will be automatically derived. This cannot be a callable, in that case set `model` and use `instance=lambda...` instead of `auto__instance`.
    """

    instance = Refinable()
    type = Refinable()  # one of 'create', 'edit', 'delete'


class FieldGroup(Fragment):
    group = Refinable()

    def own_evaluate_parameters(self):
        return dict(group=self.group, **super().own_evaluate_parameters())


@declarative(
    member_class=Part,
    parameter='_fields_dict',
    add_init_kwargs=False,
    is_member=lambda obj: isinstance(obj, (Part, str) + get_template_types()),
)
class Form(Part, Tag):
    # language=rst
    """
    Describe a Form. Example:

    .. code-block:: python

        class MyForm(Form):
            a = Field()
            b = Field.email()

        form = MyForm().bind(request=request)

    You can also create an instance of a form with this syntax if it's more convenient:

    .. code-block:: python

        form = Form(
            fields=dict(
                a=Field(),
                b=Field.email(),
            ),
        ).bind(request=request)

    In the common case the fields namespace will contain only instances of `Field`, but
    iommi actually supports arbitrary `Part` objects. For example:

    .. code-block:: python

        form = Form(
            fields=dict(
                # Display a and b inside a box
                box=html.div(
                    attrs__class__box=True,
                    children__a=Field(),
                    children__b=Field.email(),
                ),
                # And c regularly
                c=Field(),
            )
        )

    So that writing the application logic (e.g. validation and post handlers) is independent
    of minor changes to the layout, after bind the `fields` namespace of the form will contain
    only instances of `Field` keyed by their `_name` independently of how deep they are in the
    hierarchy. Given the above, an appropriate post_handler would be:

    .. code-block:: python

        def post_handler(form, **_):
            if not form.is_valid():
                return

            print(form.fields.a.value, form.fields.b.value, form.fields.c.value)
            # And not:
            # print(form.fields.box.a.value, form.fields.box.b.value, form.fields.c.value)

        # @test
        assert post_handler(form=Struct(is_valid=lambda: False)) is None

        post_handler(form.bind(request=req('post')))
        # @end

    Use of Form.layout:

    .. code-block:: python
        from django.contrib.auth import get_user_model
        from django.utils.translation import gettext_lazy
        from iommi._web_compat import Template

        class UserForm(Form):
            class Meta:
                auto__model = get_user_model()
                layout = Panel(dict(
                    p_main=Panel.fieldset(dict(
                        username=Panel.field(),
                        p_fullname=Panel.row(dict(
                            first_name=Panel.field(col__attrs__class__firstname=True),
                            last_name=Panel.field(),
                        )),
                        # examples of custom html parts:
                        p_foo=Panel.row(dict(
                            p_bar=gettext_lazy('Some plain text'),
                            p_baz=Template('{% load i18n %}<span>{% translate "Foobar!" %}</span>'),
                        )),
                        p_qux=Fragment(template='path/to/template.html'),
                        p_quux=html.h3('Quux'),
                        p_corge__template='path/to/another_template.html',
                    )),
                    p_permissions=Panel.fieldset(dict(
                        # ...
                    )),
                    p_error=Panel.alert('Error!', level='error'),
                ))

    .. _form-save-callbacks:

    Save callbacks
    ~~~~~~~~~~~~~~

    Saving a model in Django mirrors SQL quite closely, and `Form.create`/`Form.edit`
    have hooks for all the steps in a multi-step commit. They are called in this
    order:

    - `extra__new_instance`: called to create a new instance of the model. By default it just calls `form.model()`.
    - `extra__save`: called to save each `model_object`. By default it calls `model_object.save()`. Note that the keyword argument is `model_object`, *not* `instance`, and that it is called once per model when the form spans more than one (e.g. `auto__include=['name', 'artist__name']`), so always check `isinstance` before applying model specific behavior.
    - `extra__pre_save_all_but_related_fields` (only called for `Form.create`)
    - `extra__on_save_all_but_related_fields` (only called for `Form.create`)
    - `extra__pre_save` (before `instance.save()`)
    - `extra__on_save` (after `instance.save()`)

    Note that `Form.create` saves twice, because Django needs a pk before related
    fields can be written. The first save happens between
    `pre_save_all_but_related_fields` and `on_save_all_but_related_fields`, which
    means `extra__pre_save` runs *after* the row already exists and is too late to
    fill in a `NOT NULL` column. `Form.edit` saves once, before `extra__on_save`.

    After a POST completes, `extra__redirect` is called if present, otherwise
    `extra__redirect_to` determines where to redirect to.

    See :ref:`the cookbook <form-save-hooks>` for worked examples.
    """

    actions: Namespace = RefinableMembers()
    actions_template: str | Template = EvaluatedRefinable()
    # Only for nested forms: The attribute of the parent forms instance to use as this forms instance (default _name)
    attr: str = EvaluatedRefinable()
    attrs: Attrs = SpecialEvaluatedRefinable()
    editable: bool = Refinable()
    h_tag: Fragment | str = SpecialEvaluatedRefinable()
    title: Fragment | str = SpecialEvaluatedRefinable()
    template: str | Template = EvaluatedRefinable()
    errors: Errors = Refinable()

    model: type[Model] | None = SpecialEvaluatedRefinable()
    member_class: type[Field] = Refinable()
    action_class: type[Action] = Refinable()
    page_class: type[Page] = Refinable()
    auto: FormAutoConfig = Refinable()
    fields: Namespace = RefinableMembers()
    instance: Any = Refinable()
    field_group: Namespace = Refinable()
    fields_template: str | Template = EvaluatedRefinable()

    layout_unused_fields: dict | None = None
    layout_render_unused_fields: bool = EvaluatedRefinable()
    layout: Panel | None = EvaluatedRefinable()
    layout_template: str | Template | None = EvaluatedRefinable()

    class Meta:
        member_class = Field
        action_class = Action
        page_class = Page
        fields = EMPTY
        actions = EMPTY
        auto = EMPTY
        errors = EMPTY

    @with_defaults(
        model=None,
        instance=None,
        editable=True,
        attrs__action='',
        attrs__method='post',
        attrs__enctype='multipart/form-data',
        h_tag__call_target=Header,
        field_group__call_target=FieldGroup,
        template='iommi/form/form.html',
        actions_template='iommi/form/actions.html',
        attr=MISSING,
        fields_template=None,
        extra__save=lambda model_object, **_: model_object.save(),
        layout__call_target=Panel,
        layout_template=lambda form, **_: 'iommi/form/layout.html' if form.layout is not None else None,
        layout_render_unused_fields=False,
    )
    def __init__(self, **kwargs):
        super(Form, self).__init__(
            **kwargs,
        )

    def on_refine_done(self):
        if self.auto:
            auto = FormAutoConfig(**self.auto).refine_done(parent=self)
            assert not self.model, "You can't use the auto feature and explicitly pass model. Either pass auto__model, or we will set the model for you from auto__instance"
            if auto.model is None:
                auto.model = auto.instance.__class__

            model, fields_from_auto = self._from_model(
                model=auto.model,
                include=auto.include,
                exclude=auto.exclude,
                default_included=auto.default_included,
            )
            if auto.instance is not None:
                self.instance = auto.instance

            self.model = model
        else:
            fields_from_auto = None

        extra_action_defaults = Namespace()
        crud_type = self.extra.get('crud_type')
        if 'title' not in self.iommi_namespace and crud_type is not None:
            def default_title(form, **_):
                model = (form.model or form.instance)
                if model is None:
                    return capitalize(gettext_lazy(form.extra.crud_type))

                return capitalize(
                    gettext_lazy('%(crud_type)s %(model_name)s')
                    % dict(
                        crud_type=gettext_lazy(form.extra.crud_type),
                        model_name=model._meta.verbose_name,
                    )
                )
            self.title = default_title
            extra_action_defaults = setdefaults_path(
                extra_action_defaults,
                submit__display_name=lambda form, **_: gettext_lazy('Save')
                if form.extra.crud_type == 'edit'
                else capitalize(gettext_lazy(form.extra.crud_type)),
            )

        # Submit is special.
        # We used to have an automatic action submit button. Now instead if something is in
        # the actions submit space, assume you want to define it as a primary button (unless you
        # explicitly specify differently). That way we get no button if you don't explicitly opt
        # into it, by either directly defining something inside the submit namespace or using
        # Form.edit/delete/...
        if 'submit' in self.actions:
            setdefaults_path(self.actions, submit__call_target__attribute='primary')

        assert isinstance(self.fields, dict)

        refine_done_members(
            self,
            name='actions',
            members_from_namespace=self.actions,
            extra_member_defaults=extra_action_defaults,
            cls=self.action_class,
            members_cls=Actions,
        )

        # First we have to up sample parts that aren't Part into Fragment
        def as_fragment_if_needed(k, v):
            if v is None:
                return None
            if not isinstance(v, dict | Traversable):
                return Fragment(children__text=v, _name=k)
            else:
                return v

        _fields_dict = {k: as_fragment_if_needed(k, v) for k, v in items(self.get_declared('_fields_dict'))}
        self.fields = Namespace({k: as_fragment_if_needed(k, v) for k, v in items(self.fields)})

        refine_done_members(
            self,
            name='fields',
            members_from_namespace=self.fields,
            members_from_declared=_fields_dict,
            members_from_auto=fields_from_auto,
            cls=self.member_class,
        )

        super(Form, self).on_refine_done()

        if isinstance(self.layout, Panel):
            self.layout._name = 'layout'
            self.layout = self.layout.refine_done(parent=self)
        elif isinstance(self.layout, Namespace):
            if getattr(self.layout, 'children', None) is not None:
                self.layout = self.layout.call_target(_name='layout', **{k:v for k,v in self.layout.items() if k != 'call_target'}).refine_done(parent=self)
            else:
                self.layout = None

    def on_bind(self) -> None:
        self._errors: set[str] = set()
        self._valid = None
        self.mode = INITIALS_FROM_GET
        self.parent_form = None

        request = self.get_request()
        self._request_data = request_data(request)

        self.instance = evaluate_strict(self.instance, **self.iommi_evaluate_parameters())

        if 'crud_type' in self.extra:
            self.extra['crud_type'] = evaluate_strict(self.extra['crud_type'], **self.iommi_evaluate_parameters())

        # If this is a nested form register it with the parent, need
        # to do this early because is_target needs self.parent_form
        if self.iommi_parent() is not None:
            self.parent_form = self.iommi_parent().iommi_evaluate_parameters().get('form', None)
            if self.parent_form is not None:
                self.parent_form.nested_forms[self._name] = self
            if self.attr is MISSING:
                self.attr = self._name
        else:
            assert self.attr is MISSING, "Set Form.attr only if the form is nested in another form."

        if self.instance is None and self.parent_form is not None and self.parent_form.instance is not None:
            self.instance = self.invoke_callback(
                self.read_nested_form_from_instance,
                form=self,
                instance=self.parent_form.instance,
            )

        self._evaluate_parameters['instance'] = self.instance
        self.editable = evaluate_strict(self.editable, **self.iommi_evaluate_parameters())
        if self.parent_form is not None and self.parent_form.editable is False:
            self.editable = False

        self.title = evaluate_strict(self.title, **self.iommi_evaluate_parameters())
        build_and_bind_h_tag(self)

        # Actions have to be bound first because is_target() needs it
        bind_members(self, name='actions')

        if self._request_data is not None and self.is_target():
            self.mode = FULL_FORM_FROM_REQUEST

        self.all_fields = Namespace()
        self.nested_forms = Namespace()
        bind_members(self, name='fields', lazy=False)
        bind_members(self, name='endpoints')

        self.parts = self.fields
        self.fields = self.all_fields

        self.errors = Errors(parent=self, **self.errors)

        self.validate()

        if self.layout is not None:
            bind_member(self, name='layout')

            self.layout_unused_fields = {}

            layout_used_fields = self.layout.get_fields()

            from iommi.edit_table import EditTable

            form_fields = items(self.fields)
            if self.nested_forms:
                for nested_form in values(self.nested_forms):
                    if isinstance(nested_form, EditTable) or isinstance(nested_form.iommi_parent(), EditTable):
                        # nested_form.iommi_parent() because there are 'bulk', 'create_form', 'edit_form'
                        # idk how to validate these, because they can be rendered automatically via Panel.nested_form()
                        # form_fields |= items(nested_form.edit_form.fields)
                        pass
                    else:
                        form_fields |= items(nested_form.fields)

            for field_name, field in form_fields:
                if field_name not in layout_used_fields and 'non_rendered' not in getattr(field, 'iommi_shortcut_stack', []):
                    self.layout_unused_fields[field_name] = field

            if self.layout_unused_fields:
                if not self.layout_render_unused_fields:
                    missing_fields = ",\n".join(sorted(self.layout_unused_fields.keys()))
                    raise ImproperlyConfigured(
                        'Some fields are missing in self.layout. '
                        'Either add them, exclude them, or set self.layout_render_unused_fields=True.\n'
                        'Missing fields:\n'
                        f'{missing_fields}'
                    )

    def own_evaluate_parameters(self):
        return dict(form=self, instance=self.instance)

    @property
    def is_nested_form(self) -> bool:
        """Is this form nested in a parent form?"""
        return self.parent_form is not None

    @property
    def tag(self) -> str:
        if self.is_nested_form:
            return "div"
        else:
            return "form"

    @property
    def default_action(self):
        """The action that is used if the form is submitted without a button: `submit` if it has a post handler, otherwise the first action that has one."""
        candidates = {name: action for name, action in items(self.actions) if action.post_handler is not None}
        return candidates.get('submit') or next(iter(values(candidates)), None)

    # property for jinja2 compatibility
    @property
    def render_default_action(self):
        action = self.default_action
        if action is None:
            return ''
        return format_html(
            '<input type="hidden" name="{}" value="{}">', DEFAULT_ACTION_FIELD, action.own_target_marker()
        )

    # property for jinja2 compatibility
    @property
    def render_actions(self):
        # For now we do not support actions in child forms.
        if self.is_nested_form:
            return ''
        assert self._is_bound, NOT_BOUND_MESSAGE
        non_grouped_actions, grouped_actions = group_actions(self.actions)
        return render_template(
            self.get_request(),
            self.actions_template,
            dict(
                actions=self.iommi_bound_members().actions,
                non_grouped_actions=non_grouped_actions,
                grouped_actions=grouped_actions,
                form=self,
            ),
        )

    @classmethod
    @dispatch()
    def fields_from_model(cls, **kwargs):
        return create_members_from_model(
            member_class=cls.get_meta().member_class,
            **kwargs,
        )

    @classmethod
    @dispatch()
    def _from_model(cls, model, *, include=None, exclude=None, default_included=True):
        fields = cls.fields_from_model(model=model, include=include, exclude=exclude, default_included=default_included)
        return model, fields

    def is_target(self):
        self.iommi_path  # Make sure path tree is calculated top down.
        declared_members = object.__getattribute__(self.actions, '_declared_members')
        commands = post_dispatch_commands(self._request_data)
        this_form_is_target = any(
            is_post_target(node=self, path=action.iommi_path, commands=commands) for action in values(declared_members)
        )

        if this_form_is_target:
            return True
        if self.parent_form is not None:
            return self.parent_form.is_target()
        return False

    def is_valid(self):
        """
        Is the form valid?  Can be called inside forms post_validation hook to determine if the
        individual fields were all valid.
        """
        assert self._is_bound, NOT_BOUND_MESSAGE
        assert self._valid is not None, "Internal error: Once a form is bound we should know if it is valid or not"
        return self._valid

    def validate(self):
        # When validate is called at the end of bind, self._valid will be either
        # False because a field's add_error was called during the fields bind.
        # Or it will still be None. In that latter case set it to True here,
        # so that we can call is_valid inside post_validation hook to check if
        # everything up until this point was valid.
        if self._valid is None:
            self._valid = True
        for field in values(self.fields):
            with validation_errors_reported_on(field):
                field.invoke_callback(field.post_validation)

        for nested_form in values(self.nested_forms):
            # At this point the nested forms are already validated, because
            # their on_bind has run.
            if not nested_form.is_valid():
                self._valid = False

        if self.mode is FULL_FORM_FROM_REQUEST:
            with validation_errors_reported_on(self):
                self.invoke_callback(self.post_validation)

        return self

    @staticmethod
    @refinable
    def post_validation(form, **_):
        pass

    def add_error(self, msg):
        # language=rst
        """
        Explicitly add an error message to the form's global error set.

        Example:

        .. code-block:: python

            def post_validation(form, **_):
                form.add_error('global error')

            form = Form.create(
                auto__model=Album,
                post_validation=post_validation,
            )
            # @test
            form = form.bind(request=req('post', **{'-submit': '',}))
            assert form.get_errors()['global'] == {'global error'}
            show_output(form)
            # @end
        """
        assert msg
        self._errors.add(msg)
        self._valid = False

    def next_value(self):
        # The value to redirect to after a successful save. Only relevant for forms that redirect
        # (create/edit/delete), and never for nested forms (the redirect is handled by the parent).
        if self.is_nested_form or 'crud_type' not in self.extra:
            return None
        request = self.get_request()
        # An explicit `next` from the query string or a re-submitted POST wins, otherwise fall
        # back to the referrer so the user is returned to wherever they came from.
        explicit = request.POST.get('next') or request.GET.get('next')
        if explicit:
            return explicit
        referer = request.META.get('HTTP_REFERER')
        # Don't use the referrer if it points back at this same page (e.g. a reload), since
        # redirecting there after save would just dump the user back on the form.
        if referer and urlparse(referer).path != request.path:
            return referer
        return None

    # property for jinja2 compatibility
    @property
    def render_fields(self):
        assert self._is_bound, NOT_BOUND_MESSAGE

        if self.fields_template is None and self.layout is None:
            r = []
        else:
            context = self.iommi_evaluate_parameters().copy()
            if self.layout is None:
                context['fields'] = {}

        if self.layout is None:
            for group, parts in groupby(values(self.parts), key=lambda x: getattr(x, 'group', MISSING)):
                if group is not MISSING:
                    # using groups with fields_template doesn't really make sense
                    assert self.fields_template is None

                    current_group = self.field_group(_name=f'iommi_field_group_{group}', group=group).bind(parent=self)
                    r.append(current_group.iommi_open_tag())

                    r.extend([part.__html__() for part in parts])

                    r.append(current_group.iommi_close_tag())
                else:
                    if self.fields_template is None:
                        r.extend([part.__html__() for part in parts])
                    else:
                        for part in parts:
                            context['fields'][part._name] = part

        # We need to preserve all other GET parameters, so we can e.g. filter in two forms on the same page, and keep sorting after filtering
        own_field_paths = {f.iommi_path for f in values(self.fields)}

        # On CRUD forms we render `next` explicitly below (with the referrer fallback), so don't let the generic GET parameter preservation render it a second time.
        next_url = self.next_value()
        hidden_fields = []
        for k, v in items(self.get_request().GET):
            if k == 'next' and next_url:
                continue
            if k == DEFAULT_ACTION_FIELD:
                continue
            if k not in own_field_paths and not k.startswith('-') and not k.startswith(DISPATCH_PREFIX):
                hidden_fields.append(format_html('<input type="hidden" name="{}" value="{}">', k, v))

        if next_url:
            hidden_fields.append(format_html('<input type="hidden" name="next" value="{}">', next_url))

        if self.layout is not None:
            html = render_template(request=self.get_request(), template=self.layout_template, context=context)
        elif self.fields_template is None:
            html = format_html('{}\n' * len(r), *r)
        else:
            html = render_template(request=self.get_request(), template=self.fields_template, context=context)

        if hidden_fields:
            html = format_html('{}\n' * (len(hidden_fields) + 1), html, *hidden_fields)

        return html

    @dispatch(
        render__call_target=render_template,
    )
    def __html__(self, *, render=None):
        assert self._is_bound, NOT_BOUND_MESSAGE
        setdefaults_path(
            render,
            template=self.template,
            context=self.iommi_evaluate_parameters().copy(),
        )

        request = self.get_request()
        render.context.update({} if request is None else csrf_(request))

        return render(request=request)

    def apply(self, instance):
        """
        Write the new values specified in the form into the instance specified.
        """
        # TODO: Add child form errors to the assert message?
        assert self.is_valid(), f'errors: {self.get_errors()}'
        for field in values(self.fields):
            self.apply_field(instance=instance, field=field)
        for nested_form in values(self.nested_forms):
            nested_form.write_nested_form_to_instance(form=nested_form, instance=instance)

        return instance

    @staticmethod
    @refinable
    def write_nested_form_to_instance(form, instance):
        """
        Write the nested_form to the instance.

        This is analogous to `Field.write_to_instance` but for nested forms.
        """
        if form.attr == '':
            i = instance
        else:
            i = getattr_path(instance, form.attr)
        form.apply(instance=i)

    @staticmethod
    @refinable
    def read_nested_form_from_instance(form: 'Form', instance: Any, **_) -> Any:
        """
        Read the nested forms instance from the parent forms instance.

        This is analogous to `Field.read_from_instance` but for nested forms.
        """
        if form.attr == '':
            return instance
        else:
            return getattr_path(instance, form.attr)

    @staticmethod
    def apply_field(instance, field):
        if not field.editable:
            field.value = field.initial

        if field.attr is not None:
            field.invoke_callback(field.write_to_instance, instance=instance, value=field.value)

    def get_errors(self):
        """
        Get a dict containing two keys:

        - `global` for errors global to the entire form.
        - `fields` for errors specific to fields. This is itself a dict with a key for each field.
        """
        assert self._is_bound, NOT_BOUND_MESSAGE
        r = {}
        if self._errors:
            r['global'] = self._errors
        field_errors = {x._name: x.get_errors() for x in values(self.fields) if x.get_errors()}
        if field_errors:
            r['fields'] = field_errors
        return r

    @classmethod
    @with_defaults(
        extra__pre_save_all_but_related_fields=lambda **kwargs: None,  # pragma: no mutate
        extra__on_save_all_but_related_fields=lambda **kwargs: None,  # pragma: no mutate
        extra__pre_save=lambda **kwargs: None,  # pragma: no mutate
        extra__on_save=lambda **kwargs: None,  # pragma: no mutate
        extra__on_delete=lambda **kwargs: None,  # pragma: no mutate
        extra__redirect=lambda redirect_to, **_: HttpResponseRedirect(redirect_to),
        extra__redirect_to=None,
        auto=EMPTY,
        extra__crud_type=lambda form, **_: 'create' if form.instance is None else 'edit',
        extra__new_instance=lambda form, **_: form.model(),
    )
    def crud(cls, **kwargs):
        return cls(**kwargs)

    @classmethod
    @with_defaults(
        actions__submit__post_handler=create_object__post_handler,
        extra__is_create=True,
    )
    def create(cls, **kwargs):
        return cls.crud(**kwargs)

    @classmethod
    @with_defaults(
        actions__submit__post_handler=edit_object__post_handler,
        extra__is_create=False,
    )
    def edit(cls, **kwargs):
        return cls.crud(**kwargs)

    @classmethod
    @with_defaults(
        actions__submit__post_handler=create_or_edit_object__post_handler,
        extra__is_create=None,
    )
    def create_or_edit(cls, **kwargs):
        return cls.crud(**kwargs)

    @classmethod
    @with_defaults(
        actions__submit__call_target__attribute='delete',
        actions__submit__post_handler=delete_object__post_handler,
        extra__crud_type='delete',
        editable=False,
        fields__iommi_default_text=dict(
            call_target=Fragment,
            include=lambda form, **_: list(keys(form.iommi_namespace.get('fields', {}))) == ['iommi_default_text'],
            after=0,
            tag='p',
            children__text=lambda instance, **_: (
                gettext_lazy('Are you sure you want to delete the %(model_name)s "%(instance)s"?')
                % dict(model_name=instance._meta.verbose_name, instance=str(instance))
            ),
        ),
    )
    def delete(cls, **kwargs):
        return cls.crud(**kwargs)

    def as_view(self):
        return build_as_view_wrapper(self)

    def get_field(self, name):
        if name in self.fields:
            return self.fields[name]

        elif self.nested_forms:
            if '__' in name:
                nested_form_name, field_name = name.split('__', 1)
                return self.get_nested_form(nested_form_name).get_field(field_name)

            for nested_form in values(self.nested_forms):  # find the first field with the name in nested forms
                try:
                    return nested_form.get_field(name)
                except FieldNameError:
                    pass

        raise FieldNameError(f'Field {name} not found in the form')

    def get_nested_form(self, name):
        if name in self.nested_forms:
            return self.nested_forms[name]
        elif self.parent_form is not None:
            return self.parent_form.get_nested_form(name)
        else:
            raise NestedFormNameError(f'Nested form {name} not found')
