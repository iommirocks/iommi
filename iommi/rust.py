"""
Experimental: native implementations, written in Rust, of the hottest functions in iommi.

Turn it on with `IOMMI_EXPERIMENTAL_RUST = True` in your settings. The setting is read when iommi is
imported, so changing it later (for example with `override_settings`) has no effect.

The native code is the extension module `iommi._rust`, which is a part of the wheels for the
common platforms. Where it isn't available the Python implementations are used.
"""

import warnings
from importlib import import_module

python_implementations = {}


def _load():
    from django.conf import settings
    from django.core.exceptions import ImproperlyConfigured

    try:
        enabled = getattr(settings, 'IOMMI_EXPERIMENTAL_RUST', False)
    except ImproperlyConfigured:
        # iommi.declarative is used without django, or iommi is imported before settings.configure()
        return None, 'settings not configured'

    if not enabled:
        return None, 'off'

    try:
        return import_module('iommi._rust'), 'on'
    except ImportError as e:
        warnings.warn(
            f'IOMMI_EXPERIMENTAL_RUST is on, but the native extension of iommi is not available for this platform, so the Python implementations are used. ({e})',
            category=RuntimeWarning,
            stacklevel=2,
        )
        return None, 'not available'


native, status = _load()


def accelerate(module_globals, *names):
    """
    Replace functions of a module with their native twins. Call it at the end of the module, after
    the native code has been handed what it needs from the module.
    """
    if native is None:
        return

    for name in names:
        python_implementations[f'{module_globals["__name__"]}.{name}'] = module_globals[name]
        module_globals[name] = getattr(native, name)


def check_setting():
    """
    Called when the apps are ready: warn if the setting is on but was not seen when iommi was imported.
    """
    from django.conf import settings

    if getattr(settings, 'IOMMI_EXPERIMENTAL_RUST', False) and status in ('off', 'settings not configured'):
        warnings.warn(
            'IOMMI_EXPERIMENTAL_RUST is on, but it was not set when iommi was imported, so the Python implementations are used. If your settings module imports iommi, set IOMMI_EXPERIMENTAL_RUST above that import.',
            category=RuntimeWarning,
            stacklevel=2,
        )
