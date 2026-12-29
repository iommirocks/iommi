"""
Build the native extension for this machine and put it into the source tree, as iommi/_rust.*

    uv run python rust/build.py

It is used when settings.IOMMI_EXPERIMENTAL_RUST is on. The wheels for a release are built by
rust/build_wheels.sh.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent


def main():
    env = {
        **os.environ,
        'PYO3_PYTHON': sys.executable,
        # Don't link to libpython
        'PYO3_BUILD_EXTENSION_MODULE': '1',
    }
    subprocess.run(['cargo', 'build', '--release', '--locked'], cwd=HERE, env=env, check=True)

    release = HERE / 'target' / 'release'
    if sys.platform == 'win32':
        source, target = release / '_rust.dll', '_rust.pyd'
    elif sys.platform == 'darwin':
        source, target = release / 'lib_rust.dylib', '_rust.abi3.so'
    else:
        source, target = release / 'lib_rust.so', '_rust.abi3.so'

    target = HERE.parent / 'iommi' / target
    # Copy to a new file and move it into place: writing into a library that a running process has loaded crashes it
    temporary = target.with_name(target.name + '.new')
    shutil.copyfile(source, temporary)
    os.replace(temporary, target)
    print(f'Built {target.relative_to(HERE.parent)}')


if __name__ == '__main__':
    main()
