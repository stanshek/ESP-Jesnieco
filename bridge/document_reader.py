"""Local document readers. File selection and descriptor checks belong to content_search."""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time

from docx_text import read_docx

FORMATS = frozenset(('pdf', 'doc', 'docx'))
MAX_BYTES = 16 * 1024**2
PDF_MAX_BYTES = 128 * 1024**2
_READER = Path(__file__).resolve().with_name('DocumentText')
_PROFILE = """(version 1)
(allow default)
(deny network*)
(deny file-write*)
(deny process-fork)
(deny file-read* (subpath "/Users") (subpath "/Volumes"))
(allow file-read* (literal (param "READER")))
(allow file-read* (literal (param "ROOT")))
"""


@contextmanager
def _native(extension):
    if not _READER.is_file() or _READER.is_symlink():
        raise ValueError('Native document reader unavailable')
    command = ['/usr/bin/sandbox-exec', '-D', 'READER=' + str(_READER),
               '-D', 'ROOT=' + str(_READER.parent)]
    with tempfile.TemporaryDirectory() as work:
        scratch = Path(work).resolve()
        profile = _PROFILE
        if extension == 'pdf':
            # Vision needs a private scratch directory for its compiled models.
            (scratch / 'Library/Caches').mkdir(parents=True)
            (scratch / 'tmp').mkdir()
            command.extend(['-D', 'SCRATCH=' + str(scratch)])
            profile += '(allow file-read* file-write* (subpath (param "SCRATCH")))'
        command.extend(['-p', profile, str(_READER), '--' + extension])
        env = {'HOME': str(scratch), 'CFFIXED_USER_HOME': str(scratch), 'TMPDIR': str(scratch / 'tmp')}
        yield command, env


def stream_pdf(data, seconds, start=1):
    """Read one NDJSON record per page; never collect the document's OCR text."""
    if type(start) is not int or start < 1 or not 0 < len(data) <= PDF_MAX_BYTES or seconds <= 0:
        raise ValueError('Unsupported PDF request')
    deadline = time.monotonic() + seconds
    expected = None
    # macOS Vision retains allocations across pages. Recycle the native process
    # in batches, always using the same checked bytes and original page numbers.
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise subprocess.TimeoutExpired('DocumentText', seconds)
        with closing(_pdf_batch(data, left, start)) as pages:
            for page, total in pages:
                if expected is not None and total != expected:
                    raise ValueError('PDF page count changed')
                expected = total
                yield page, total
                if page['page'] == total:
                    continue  # Check final exit status, not just the last record.
                if page['page'] - start + 1 >= 96:
                    start = page['page'] + 1
                    break
            else:
                return


def _pdf_batch(data, seconds, start):
    with _native('pdf') as (command, env):
        with subprocess.Popen([*command, str(start)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, cwd='/', env=env) as proc:
            # The helper consumes the complete input before writing the header.
            # Bound both a stalled write and a hung system PDF / OCR call.
            timer = threading.Timer(seconds, proc.kill)
            timer.daemon = True
            timer.start()
            try:
                proc.stdin.write(data)
                proc.stdin.close()
                header = json.loads(proc.stdout.readline(128))
                total = header.get('total') if isinstance(header, dict) else None
                if type(total) is not int or total < 1 or start > total:
                    raise ValueError('Invalid PDF header')
                for number in range(start, total + 1):
                    # A page has at most 500,000 UTF-8 bytes, even if every byte
                    # needs a six-character JSON escape.
                    line = proc.stdout.readline(3_001_024)
                    if not line.endswith(b'\n'):
                        raise ValueError('Incomplete PDF page')
                    page = json.loads(line)
                    if (not isinstance(page, dict) or type(page.get('page')) is not int
                            or page['page'] != number or type(page.get('text')) is not str
                            or type(page.get('ocr')) is not bool or type(page.get('partial')) is not bool):
                        raise ValueError('Invalid PDF page')
                    yield page, total
                if proc.stdout.read(1) or proc.wait() != 0:
                    raise ValueError('Incomplete PDF stream')
            finally:
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()


def extract(extension, data, seconds):
    """Word only. PDFs use the streaming interface so late matches aren't lost."""
    if extension not in ('doc', 'docx') or not 0 < len(data) <= MAX_BYTES or seconds <= 0:
        raise ValueError('Unsupported document')
    if extension == 'docx':
        text = read_docx(data)
        return [{'text': text}], not text.strip()
    with _native('doc') as (command, env):
        result = subprocess.run(command, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                cwd='/', env=env, timeout=min(3, seconds), check=True)
    obj = json.loads(result.stdout)
    if (not isinstance(obj, dict) or type(obj.get('partial')) is not bool
            or not isinstance(obj.get('pages'), list) or len(obj['pages']) != 1
            or not isinstance(obj['pages'][0], dict) or type(obj['pages'][0].get('text')) is not str):
        raise ValueError('Invalid document response')
    return obj['pages'], obj['partial']
