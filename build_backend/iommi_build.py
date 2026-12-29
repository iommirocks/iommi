"""
The build backend: setuptools, and `uv build` also builds the wheels with the native extension.

A build frontend asks for one sdist and one wheel, but a release of iommi is an sdist, a pure python wheel, and a wheel
with the native extension for each platform. So that a plain `uv build` gives a complete release, building the sdist also
builds the native wheels, into the same directory.

Installing iommi never builds an sdist, not even from a git checkout, so that doesn't need a Rust toolchain.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

from setuptools import build_meta
from setuptools.build_meta import *  # noqa: F403

ROOT = Path(__file__).resolve().parent.parent


def build_native_wheels(directory):
    if missing := [tool for tool in ['rustup', 'cargo', 'zig', 'uvx'] if shutil.which(tool) is None]:
        sys.exit(
            f'Building the wheels with the native extension needs {", ".join(missing)}, see rust/build_wheels.sh. '
            'Set IOMMI_PURE_BUILD=1 to build without them. Do not publish that build.'
        )

    # Build somewhere else first, so that a failed build doesn't leave some of the wheels in `directory`
    staging = ROOT / 'build' / 'native_wheels'
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    subprocess.run([ROOT / 'rust' / 'build_wheels.sh', staging], check=True)
    for wheel in staging.glob('*.whl'):
        shutil.move(wheel, Path(directory) / wheel.name)


def build_sdist(sdist_directory, config_settings=None):
    if os.environ.get('IOMMI_PURE_BUILD') != '1':
        build_native_wheels(sdist_directory)
    return build_meta.build_sdist(sdist_directory, config_settings)


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    wheel = build_meta.build_wheel(wheel_directory, config_settings, metadata_directory)
    # `uv build` builds this wheel after the sdist, so now there is a pure python wheel to check the native wheels against
    version = wheel.split('-')[1]
    if any(Path(wheel_directory).glob(f'iommi-{version}-*-abi3-*.whl')):
        subprocess.run([sys.executable, ROOT / 'rust' / 'check_wheels.py', wheel_directory], check=True)
    return wheel
