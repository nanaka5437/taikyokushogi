#!/usr/bin/env python3
"""Build the static HTML5 (WebAssembly) version of the Web GUI.

The page markup is taken from HTML_PAGE in web_gui.py so the desktop and
browser versions share one frontend; api-shim.js redirects its /api/* calls
to the engine in engine-worker.js.

Requires wasm-pack and the wasm32-unknown-unknown Rust target.

    python web/build.py [OUT_DIR]   # default: site/
"""

import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / 'web'


def extract_html():
    src = (ROOT / 'web_gui.py').read_text(encoding='utf-8')
    m = re.search(r'^HTML_PAGE = r"""(.*?)^"""', src, re.S | re.M)
    if not m:
        sys.exit('HTML_PAGE not found in web_gui.py')
    html = m.group(1)
    # Load the shim before the GUI script so its initial fetchState() is intercepted
    html, n = re.subn(r'<script>', '<script src="api-shim.js"></script>\n<script>', html, count=1)
    if n != 1:
        sys.exit('<script> tag not found in HTML_PAGE')
    return html


# Written into every build output so a later build knows it may replace it.
MARKER = '.taikyoku-site'
# Files of a build made before MARKER existed.
LEGACY_OUTPUT = ('index.html', 'api-shim.js', 'engine-worker.js', 'pkg')


def _is_previous_build(path: Path) -> bool:
    if (path / MARKER).is_file():
        return True
    return all((path / name).exists() for name in LEGACY_OUTPUT)


def _validate_out_dir(out: Path):
    """Refuse output directories whose replacement would delete unrelated files.

    The output is deleted and recreated, so it must not be the filesystem root,
    the repository root or one of its ancestors, and if it already exists it
    must be empty or the output of an earlier build.
    """
    if out == out.parent or out == ROOT or out in ROOT.parents:
        sys.exit(f'Refusing unsafe output directory: {out}')
    if out.exists():
        if not out.is_dir():
            sys.exit(f'Output path exists and is not a directory: {out}')
        if any(out.iterdir()) and not _is_previous_build(out):
            sys.exit(f'Refusing to replace {out}: it is not empty and was not '
                     f'created by this script (no {MARKER} file)')


def main():
    out = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / 'site'
    _validate_out_dir(out)

    staging = out.parent / f'.{out.name}.staging'
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)

    try:
        subprocess.run(
            ['wasm-pack', 'build', '--target', 'web', '--release', '--no-pack',
             '--out-dir', str(staging / 'pkg'), str(ROOT), '--', '--features', 'wasm'],
            check=True,
        )
        (staging / 'pkg' / '.gitignore').unlink(missing_ok=True)

        (staging / 'index.html').write_text(extract_html(), encoding='utf-8')
        for name in ('api-shim.js', 'engine-worker.js'):
            shutil.copy(WEB / name, staging / name)
        (staging / '.nojekyll').touch()
        (staging / MARKER).touch()

        if out.exists():
            shutil.rmtree(out)
        staging.rename(out)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    print(f'Built static site in {out}')


if __name__ == '__main__':
    main()
