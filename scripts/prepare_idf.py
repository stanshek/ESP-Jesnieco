"""Isolate the two configure-time patches from mosaico_module_camera."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from prepare import APP, CACHE, FRAMEWORK, WORK

REV = '7b9cc1ac79f865983f59bb8ff3ff43eb74ff1dbe'
PATCHES = FRAMEWORK / 'submodule/esp-mosaico-bsp/components/mosaico_module_camera/patches'
DVP = PATCHES / 'esp-idf-dvp-frame-capture-stability.patch'
SENSOR = PATCHES / 'esp-cam-sensor-sc101iot-pclk-delay.patch'
PROJECT = WORK / APP


def git(root, *args):
    return subprocess.check_output(
        ['git', '--no-optional-locks', '-C', root, *args], text=True).strip()


def check_idf(root):
    if (root.resolve() != root or not (root / '.git').is_dir() or
            (root / '.git').is_symlink() or git(root, 'rev-parse', '--show-toplevel') != str(root)
            or git(root, 'rev-parse', 'HEAD') != REV):
        raise SystemExit(f'Expected standalone ESP-IDF {REV} at {root}')


def private_idf():
    # A new BSP patch set gets a new SDK and a fresh CMake build.
    digest = hashlib.sha256(DVP.read_bytes() + SENSOR.read_bytes()).hexdigest()
    return CACHE / f'jesnieco-idf-{REV[:8]}-{digest[:12]}'


def clone_idf(source, sdk):
    check_idf(source)
    if source == sdk or source in sdk.parents:
        raise SystemExit('Use the original ESP-IDF checkout as the source')
    if not sdk.exists():
        # On macOS -c requests APFS copy-on-write. Copy the contents, including
        # Git metadata and all populated submodules, into a private staging dir.
        git(source, 'diff', '--quiet', 'HEAD')
        git(source, 'apply', '--no-index', '--check', DVP)
        stage = Path(tempfile.mkdtemp(prefix='jesnieco-idf-stage-', dir=CACHE))
        subprocess.run(['/bin/cp', '-cR', str(source) + '/', stage], check=True)
        check_idf(stage)
        git(stage, 'diff', '--quiet', 'HEAD')
        stage.rename(sdk)
    check_idf(sdk)
    # Never patch through a link into the original SDK.
    for line in DVP.read_text().splitlines():
        if line.startswith('+++ b/'):
            path = sdk / line[6:]
            if path.resolve() != path or path.stat().st_nlink != 1:
                raise SystemExit(f'Unsafe SDK patch target: {path}')


def tools_profile(sdk):
    # ESP-IDF 6.2 selects installed toolchains by absolute SDK path. A private
    # S31 profile lets both export.sh and the build doctor's re-export resolve
    # the existing tools without registering another SDK in ~/.espressif.
    source = Path(os.environ.get('IDF_TOOLS_PATH') or Path.home()/'.espressif').resolve()
    dest = sdk.with_name(sdk.name + '-tools')
    if dest.is_symlink() or source == dest:
        raise SystemExit('Expected the original toolchain directory')
    dest.mkdir(mode=0o700, exist_ok=True)
    for name in ('tools','python_env','espidf.constraints.v6.2.txt'):
        link = dest / name
        if not link.is_symlink() and not link.exists():
            link.symlink_to(source / name)
        if not link.is_symlink() or link.resolve() != (source / name).resolve():
            raise SystemExit('Unexpected IDF toolchain link')
    path = dest / 'idf-env.json'
    profile = {'version':'6.2', 'path':str(sdk), 'features':['core'], 'targets':['esp32s31']}
    text = json.dumps({'idfInstalled': {f'{sdk}-v6.2':profile}})
    if path.is_symlink() or (path.exists() and path.read_text() != text):
        raise SystemExit('Unexpected IDF toolchain profile')
    if not path.exists():
        path.write_text(text)


def isolate_build(project, sdk):
    # CMake (including the bootloader) caches absolute SDK paths. Retain
    # previous products and dependencies without disturbing Gateway state.
    if project.resolve() != project:
        raise SystemExit('Invalid build workspace')
    metadata = project / 'build/project_description.json'
    if metadata.is_file() and json.loads(metadata.read_text()).get('idf_path') == str(sdk):
        return
    old = [project / name for name in ('build', 'build-sim', 'managed_components', 'dependencies.lock')]
    old = [path for path in old if path.exists() or path.is_symlink()]
    if old:
        backup = Path(tempfile.mkdtemp(prefix='previous-jesnieco-build-', dir=CACHE))
        print(f'Previous build retained at {backup}', file=sys.stderr)
        for path in old:
            path.rename(backup / path.name)


def verify(sdk):
    check_idf(sdk)
    description = json.loads((PROJECT / 'build/project_description.json').read_text())
    if os.environ.get('IDF_PATH') != str(sdk) or description.get('idf_path') != str(sdk):
        raise SystemExit('ESP-IDF mismatch in Jesnieco build')
    # The BSP only warns if patching fails. Require both changes for release.
    for root, patch in ((sdk, DVP), (PROJECT, SENSOR)):
        git(root, 'apply', '--no-index', '--reverse', '--check', patch)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--for-build', action='store_true', help='also retire incompatible build artifacts')
    mode.add_argument('--verify', action='store_true', help='verify the SDK and both patches after CMake')
    args = parser.parse_args()
    os.umask(0o077)
    if CACHE.resolve() != CACHE or ' ' in str(CACHE):
        raise SystemExit('Invalid SDK cache directory')
    sdk = private_idf()
    if args.verify:
        verify(sdk)
    else:
        CACHE.mkdir(mode=0o700, parents=True, exist_ok=True)
        source = Path(os.environ.get('IDF_PATH') or Path.home() / 'esp/esp-idf-7b9cc1ac')
        clone_idf(source.resolve(), sdk)
        if args.for_build:
            tools_profile(sdk)
            isolate_build(PROJECT, sdk)
        print(sdk)
