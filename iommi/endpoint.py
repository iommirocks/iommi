from collections.abc import Callable

from django.http import HttpResponseNotAllowed

from iommi.base import (
    items,
    keys,
)
from iommi.refinable import (
    EvaluatedRefinable,
    Refinable,
)
from iommi.shortcut import with_defaults
from iommi.traversable import (
    Traversable,
    get_long_path_by_path,
    get_path_by_long_path,
)

DISPATCH_PATH_SEPARATOR = '/'
DISPATCH_PREFIX = DISPATCH_PATH_SEPARATOR
POST_DISPATCH_PREFIX = '-'
DEFAULT_ACTION_FIELD = '_iommi_default_action'


class InvalidEndpointPathException(Exception):
    pass


class Endpoint(Traversable):
    # language=rst
    """
    Class that describes an endpoint in iommi. You can create your own custom
    endpoints on any :doc:`Part`.

    An endpoint can return an `HttpResponse` directly, or a `Part` (which is
    rendered for you); everything else we try to dump to json for you.

    Example:

    .. code-block:: python

        def my_view(request):
            return Page(
                parts__h1=html.h1('Hi!'),
                endpoints__echo__func=lambda value, **_: value,
            )

        # @test
        import json
        request = req('get', **{'/echo': 'foo'})
        response = my_view(request).bind(request=request).render_to_response()
        assert json.loads(response.content) == 'foo'
        # @end

    This page will respond to `?/echo=foo` by returning a json response `"foo"`.

    If you want to allow POST requests, you can set `endpoints__echo__http_methods = {'POST'}` or `{'GET', 'POST'}` to allow both.
    """

    func: Callable = Refinable()
    include: bool = EvaluatedRefinable()
    http_methods: set = EvaluatedRefinable()

    @with_defaults(
        func=None,
        include=True,
        http_methods={"GET"},
    )
    def __init__(self, **kwargs):
        super(Endpoint, self).__init__(**kwargs)

    def on_bind(self) -> None:
        assert callable(self.func)
        assert self.http_methods and isinstance(self.http_methods, set) and self.http_methods.issubset({'GET', 'POST'})

    @property
    def endpoint_path(self):
        return DISPATCH_PREFIX + self.iommi_path

    def own_evaluate_parameters(self):
        return dict(endpoint=self)


def find_target(*, path, root):
    assert path.startswith(DISPATCH_PATH_SEPARATOR)
    p = path[1:]

    long_path = get_long_path_by_path(root).get(p)
    if long_path is None:
        long_path = p
        if long_path not in keys(get_path_by_long_path(root)):

            def format_paths(paths):
                return '\n        '.join(["''" if not x else x for x in keys(paths)])

            raise InvalidEndpointPathException(
                f"Given path {path} not found.\n"
                f"    Short alternatives:\n        {format_paths(get_long_path_by_path(root))}\n"
                f"    Long alternatives:\n        {format_paths(get_path_by_long_path(root))}"
            )

    node = root
    for part in long_path.split('/'):
        if part == '':
            continue
        next_node = node.iommi_bound_members().get(part)
        assert next_node is not None, f"Failed to traverse long path '{long_path}' (No bound value for '{part}')"
        node = next_node

    return node


def perform_ajax_dispatch(*, root, path, value):
    assert root._is_bound

    target = find_target(path=path, root=root)

    func = getattr(target, 'func', None)
    if not isinstance(target, Endpoint) or func is None:
        raise InvalidEndpointPathException(f'Target "{target!r}" is not a valid endpoint handler')

    request = root.get_request()

    if request is not None and request.method not in target.http_methods:  # in tests called without request
        return HttpResponseNotAllowed(list(target.http_methods))

    return target.invoke_callback(func, root=root, value=value)


def post_dispatch_commands(data):
    """
    The post dispatch commands in the request data. This is normally the name of the button that was pressed. If the form
    was submitted without a button (`form.requestSubmit()` in javascript, used by some password managers), it's the default action
    that the form was rendered with.
    """
    commands = {key: value for key, value in items(data) if key.startswith(POST_DISPATCH_PREFIX)}
    if not commands:
        default_action = data.get(DEFAULT_ACTION_FIELD, '')
        if default_action.startswith(POST_DISPATCH_PREFIX):
            return {default_action: ''}
    return commands


def is_post_target(*, node, path, commands):
    """
    Is the part with the (short) path `path` the target of the post dispatch commands? `node` is any part in the same tree.

    This must match all paths that `find_target` accepts, both short and long. Otherwise a post handler can be called on a form
    that doesn't know that it's the target, and so hasn't been fully validated.
    """
    paths = {path, get_long_path_by_path(node).get(path, path)}
    return any(POST_DISPATCH_PREFIX + p in commands for p in paths)


def perform_post_dispatch(*, root, path, value):
    assert root._is_bound
    assert path[0] in ('/', '-')
    path = '/' + path[1:]  # replace initial - with / to convert from post-y paths to ajax-y paths
    target = find_target(path=path, root=root)

    if getattr(target, 'post_handler', None) is None:
        raise InvalidEndpointPathException(f'Target "{target!r}" has no registered post_handler')

    return target.invoke_callback(target.post_handler, value=value)


def path_join(prefix, *args, separator=DISPATCH_PATH_SEPARATOR) -> str:
    if not prefix:
        return separator.join(args)
    return separator.join((prefix,) + args)
