"""
Smoke test for an installed wheel that has the native extension: render a table and a form with
IOMMI_EXPERIMENTAL_RUST on and off, each in its own process, and check that the native extension was
used and that the output is the same.

    python rust/smoke_test.py [--installed]

Run it with the python where the wheel is installed. --installed also checks that it isn't the iommi of
the checkout this file is in that got imported. The full test suite with the extension is
`IOMMI_EXPERIMENTAL_RUST=1 pytest`, in a checkout where rust/build.py has been run.
"""

import json
import re
import subprocess
import sys
from pathlib import Path


def render(experimental_rust):
    import django
    from django.conf import settings

    settings.configure(
        IOMMI_EXPERIMENTAL_RUST=experimental_rust,
        SECRET_KEY='smoke test',
        INSTALLED_APPS=['django.contrib.auth', 'django.contrib.contenttypes', 'iommi'],
        DATABASES={'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}},
        TEMPLATES=[{'BACKEND': 'django.template.backends.django.DjangoTemplates', 'APP_DIRS': True}],
    )
    django.setup()

    from django.test import RequestFactory

    import iommi
    from iommi import (
        Column,
        Field,
        Form,
        Table,
        rust,
    )
    from iommi.struct import Struct

    request = RequestFactory().get('/', dict(name='x'))
    table = Table(
        columns=dict(
            name=Column(cell__attrs__class__name=True),
            size=Column(cell__format=lambda value, **_: f'{value} kB', cell__attrs__style__color=lambda row, **_: 'red' if row.size > 2 else None),
        ),
        rows=[Struct(name=f'file {i}', size=i) for i in range(5)],
        attrs__class__smoke=lambda table, **_: True,
    )
    form = Form(
        fields=dict(
            name=Field(),
            size=Field.integer(initial=lambda **_: 7, attrs__class={'wide': True}),
        ),
    )
    html = table.bind(request=request).__html__() + form.bind(request=request).__html__()
    # The token is random
    html = re.sub(r'(name="csrfmiddlewaretoken" value=)"\w+"', r'\1""', html)
    return dict(html=html, status=rust.status, path=iommi.__file__, python=sys.version.split()[0])


def main():
    results = {}
    for experimental_rust in [True, False]:
        process = subprocess.run([sys.executable, __file__, '--render', str(int(experimental_rust))], capture_output=True, text=True)
        if process.returncode != 0:
            sys.exit(f'Rendering with IOMMI_EXPERIMENTAL_RUST = {experimental_rust} failed:\n{process.stdout}\n{process.stderr}')
        results[experimental_rust] = json.loads(process.stdout.splitlines()[-1])

    on, off = results[True], results[False]
    print(f'python {on["python"]}, iommi at {on["path"]}')
    if '--installed' in sys.argv:
        assert not Path(on['path']).is_relative_to(Path(__file__).resolve().parent.parent), 'This is the iommi of the checkout, not an installed wheel'
    assert on['status'] == 'on', f'The native extension was not used: {on["status"]}'
    assert off['status'] == 'off', off['status']
    assert 'file 4' in on['html'] and '4 kB' in on['html'] and 'smoke' in on['html'] and 'value="7"' in on['html'], on['html']
    assert on['html'] == off['html'], 'The output with the native extension is not the same as without it'
    print('ok: the native extension was used, and the output is the same as without it')


if __name__ == '__main__':
    if sys.argv[1:2] == ['--render']:
        print(json.dumps(render(experimental_rust=sys.argv[2] == '1')))
    else:
        main()
