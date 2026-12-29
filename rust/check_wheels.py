"""
Check the wheels that rust/build_wheels.sh built against the pure python wheel: a wheel with the native
extension must be the pure python wheel plus the extension, and nothing else.

    uv run python rust/check_wheels.py dist

setuptools builds the pure python wheel and maturin builds the others, and they don't decide what to
include in the same way.
"""

import sys
import zipfile
from pathlib import Path

EXTENSIONS = {'iommi/_rust.abi3.so', 'iommi/_rust.pyd'}
PLATFORMS = ['macosx', 'manylinux', 'musllinux', 'win']


def contents(path):
    with zipfile.ZipFile(path) as wheel:
        return {name: wheel.read(name) for name in wheel.namelist() if '.dist-info/' not in name}


def check(pure, native_wheel):
    native = contents(native_wheel)
    errors = []

    extensions = EXTENSIONS & set(native)
    if len(extensions) != 1:
        errors.append(f'expected one native extension, found {sorted(extensions)}')

    if missing := sorted(set(pure) - set(native)):
        errors.append(f'missing files: {missing}')
    if extra := sorted(set(native) - set(pure) - EXTENSIONS):
        errors.append(f'files that are not in the pure python wheel: {extra}')
    if different := sorted(name for name in set(pure) & set(native) if pure[name] != native[name]):
        errors.append(f'files with other contents than in the pure python wheel: {different}')

    return errors


def main(dist):
    dist = Path(dist)
    pure_wheels = list(dist.glob('iommi-*-py3-none-any.whl'))
    if len(pure_wheels) != 1:
        sys.exit(f'Expected one pure python wheel in {dist}, found {len(pure_wheels)}. Run `uv build` first.')
    pure_wheel = pure_wheels[0]
    version = pure_wheel.name.split('-')[1]
    pure = contents(pure_wheel)

    failed = False
    if in_pure := sorted(name for name in pure if name.startswith('iommi/_rust.')):
        print(f'{pure_wheel.name}: has a native extension: {in_pure}')
        failed = True

    native_wheels = sorted(set(dist.glob(f'iommi-{version}-*.whl')) - {pure_wheel})
    for platform in PLATFORMS:
        if not any(platform in wheel.name for wheel in native_wheels):
            print(f'No wheel for {platform}')
            failed = True

    for wheel in native_wheels:
        errors = check(pure, wheel)
        print(f'{wheel.name}: {"; ".join(errors) if errors else "ok"}')
        failed = failed or bool(errors)

    if failed:
        sys.exit(1)
    print(f'{len(native_wheels)} wheels with the native extension match {pure_wheel.name}')


if __name__ == '__main__':
    main(*sys.argv[1:])
