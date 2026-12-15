"""Read-only, bounded local search for Hermes. No shell or external index."""
from contextlib import ExitStack, closing
from fnmatch import fnmatchcase
import heapq
from itertools import zip_longest
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import unicodedata

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import document_reader


_ROOTS = ('Documents', 'Desktop', 'Downloads')
_ARGS = {'target', 'pattern', 'path', 'limit', 'offset', 'file_glob', 'order', 'output_mode', 'context'}
_TEXT = frozenset(('md markdown mdx txt rst org csv tsv srt vtt html htm css scss xml json yaml yml toml '
                   'py js jsx ts tsx c h cpp hpp go rs java kt swift m mm rb php sh bash zsh sql lua vue').split())
_CREDENTIAL = re.compile(
    r'(?i)password|passwd|credential|secret|token|keychain|private[ _-]*key|api[ _-]*key|'
    r'access[ _-]*key|auth(?:orization)?\b|cookie|(?:^|[._-])(?:env|netrc|npmrc|id_rsa|id_ed25519|'
    r'keystore|oauth|session|login|wallet|key|pem|p12|pfx)(?:$|[._-])|'
    r'jesnieco voice|密码|口令|验证码|密钥|秘钥|私钥|凭据|助记词|恢复码|令牌|登录信息')
_SECRET = re.compile(
    r'(?i)bearer\s+\S+|(?:sk|ghp|github_pat|xox[bapsr])[-_][\w-]{10,}|[a-z0-9_+-]{32,}|'
    r'(?:akia|asia)[a-z0-9]{16}|\.ts\.net\b|://[^/\s]{1,100}@|'
    r'\b(?:pwd|pass|otp|auth|key|pin)\b[ "\x27]*[:=]|[\u202a-\u202e\u2066-\u2069]')
_BINARY = re.compile(rb'[\x00-\x08\x0b\x0e-\x1f\x7f]')
_EXCLUDE = {'node_modules', 'venv', '__pycache__', 'vendor', 'deriveddata', 'build', 'dist'}
_FILE_BYTES, _ROOT_BYTES, _ENTRIES = 1024**2, 32 * 1024**2, 24000
_REPLY_BYTES = 24000
_SECONDS = 4
_DOCUMENT_SECONDS = 25
_FULL_PDF_SECONDS = 20 * 60
_DOCUMENT_ROOT_BYTES = 256 * 1024**2
_DOCUMENT_QUEUE = 256
_DOCUMENT_GLOB = re.compile(r'[*][.][{](?:pdf|docx?)(?:,(?:pdf|docx?)){1,2}[}]', re.I)
_OPEN = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_HIDDEN = getattr(stat, 'UF_HIDDEN', 0) | getattr(stat, 'SF_DATALESS', 0x40000000)


def _private(text):
    s = unicodedata.normalize('NFKC', text)
    return _CREDENTIAL.search(s) or _SECRET.search(s)


def _safe_name(name):
    return (name.isprintable() and not name.startswith('.') and '\\' not in name
            and name.casefold() not in _EXCLUDE and not _private(name))


def _paths(raw):
    home = Path.home()
    roots = tuple(home / p for p in _ROOTS)
    if raw is None or raw in ('', '.', './', '~', '~/', '$HOME'):
        return roots
    if type(raw) is not str or not raw.isprintable() or len(raw) > 1024 or '\\' in raw:
        return ()
    for prefix in ('~/', '$HOME/'):
        if raw.startswith(prefix):
            raw = str(home) + '/' + raw[len(prefix):]
            break
    path = Path(raw)
    if path == home:
        return roots
    if any(path.is_relative_to(root) for root in roots):
        parts = path.relative_to(home).parts
        if len(parts) <= 40 and all(_safe_name(part) for part in parts):
            return (path,)
    return ()


def can_search(args):
    """A pure routing decision: file swaps cannot change which tool handles this request."""
    if (type(args) is not dict or set(args) - _ARGS or args.get('target', 'content') not in ('content', 'grep')
            or args.get('order', 'discovery') != 'discovery'
            or args.get('output_mode', 'content') not in ('content', 'files_only', 'count')):
        return False
    for name, low, high in (('limit', 1, 100), ('offset', 0, 500), ('context', 0, 3)):
        if name in args and (type(args[name]) is not int or not low <= args[name] <= high):
            return False
    glob = args.get('file_glob')
    if glob is not None and glob != '':
        if type(glob) is not str or len(glob) > 100:
            return False
        glob = glob.removeprefix('**/')
        if (not glob or not _safe_name(glob) or glob.count('*') > 3
                or not (re.fullmatch(r'[\w .?*()-]+', glob) or _DOCUMENT_GLOB.fullmatch(glob))):
            return False
    pattern = args.get('pattern')
    if type(pattern) is not str or not 1 <= len(pattern) <= 160 or not pattern.isprintable() or _private(pattern):
        return False
    # Literal terms, alternation, anchors and optional case folding. No user
    # quantifiers, groups, lookarounds, character classes or backreferences.
    terms = pattern.removeprefix('(?i)').split('|')
    if len(terms) > 8:
        return False
    for term in terms:
        literal = re.sub(r'\\[.\\^$*+?{}()\[\]b]', '', term)
        if re.search(r'[\[\]{}()*+?\\]', literal) or not any(c.isalnum() for c in literal):
            return False
    return bool(_paths(args.get('path')))


class _Stop(Exception):
    pass


class _RootLimit(Exception):
    pass


class _Search:
    def __init__(self, args, *, progress=None, seconds=None):
        self.progress = progress
        self.document_seconds = _DOCUMENT_SECONDS if seconds is None else seconds
        self.pattern = re.compile(args['pattern'], re.MULTILINE)
        glob = (args.get('file_glob') or '*').removeprefix('**/').casefold()
        self.globs = (['*.' + ext for ext in glob[3:-1].split(',')]
                      if _DOCUMENT_GLOB.fullmatch(glob) else [glob])
        self.mode = args.get('output_mode', 'content')
        self.context = args.get('context', 0)
        self.skip = args.get('offset', 0)
        self.limit = args.get('limit', 50)
        self.result = {'total_count': 0}
        self.left = _REPLY_BYTES - 512  # Reserve metadata and a possible truncation warning.
        self.partial = False
        self.incomplete_documents = 0

    def add(self, path, number=0, text='', count=1, page=None):
        self.result['total_count'] += count
        if self.skip:
            self.skip -= 1
            return
        self.left -= len(json.dumps([path, text], ensure_ascii=False).encode()) + (120 if page else 60)
        if not self.limit or self.left < 0:
            if page:
                # Bound the spoken result, not the number of PDF pages searched.
                self.result['results_limited'] = True
                return
            raise _Stop
        self.limit -= 1
        if self.mode == 'files_only':
            self.result.setdefault('files', []).append(path)
        elif self.mode == 'count':
            self.result.setdefault('counts', {})[path] = count
        else:
            row = {'path': path, 'line': number, 'content': text}
            if page:
                row.update(page=page['page'], ocr=page['ocr'],
                           matched=bool(self.pattern.search(text)))
            self.result.setdefault('matches', []).append(row)

    def match_pdf(self, path, data):
        count = 0
        incomplete = False
        try:
            with closing(document_reader.stream_pdf(data, self.deadline - time.monotonic())) as pages:
                for page, total in pages:
                    if page['page'] == 1:
                        self.result['pdf_pages_total'] = self.result.get('pdf_pages_total', 0) + total
                    incomplete |= page['partial']
                    body = page['text']
                    if '-----BEGIN ' not in body and self.pattern.search(body):
                        count += self.match_lines(path, body, page)
                    self.result['pdf_pages_scanned'] = self.result.get('pdf_pages_scanned', 0) + 1
                    if self.progress:
                        self.progress(self.result['pdf_pages_scanned'], self.result['pdf_pages_total'])
        except (OSError, ValueError, subprocess.SubprocessError, _RootLimit):
            incomplete = True
        if incomplete:
            self.partial = True
            self.incomplete_documents += 1
        if count and self.mode == 'files_only':
            self.add(str(path))
        if count and self.mode == 'count':
            self.add(str(path), count=count)

    def match(self, path, data):
        ext = path.suffix[1:].lower()
        if ext == 'pdf':
            return self.match_pdf(path, data)
        if ext in document_reader.FORMATS:
            try:
                pages, partial = document_reader.extract(ext, data, self.deadline - time.monotonic())
            except (OSError, ValueError, subprocess.SubprocessError):
                pages, partial = [], True
            if partial:
                self.partial = True
                self.incomplete_documents += 1
        else:
            if _BINARY.search(data):
                return
            try:
                pages = [{'text': data.decode('utf-8-sig')}]
            except UnicodeDecodeError:
                return
        count = 0
        for page in pages:
            body = page['text']
            if '-----BEGIN ' in body or not self.pattern.search(body):
                continue
            count += self.match_lines(path, body, None)
            if count and self.mode == 'files_only':
                return self.add(str(path))
        if count and self.mode == 'count':
            self.add(str(path), count=count)

    def match_lines(self, path, body, page):
        lines = body.splitlines()
        count = end = 0
        for i, line in enumerate(lines):
            if i % 128 == 0 and time.monotonic() >= self.deadline:
                raise _RootLimit
            if not self.pattern.search(line) or _private(line):
                continue
            if self.mode == 'files_only':
                return 1
            if self.mode == 'count':
                count += 1
                continue
            for j in range(max(end, i - self.context), min(len(lines), i + self.context + 1)):
                text = lines[j]
                if _private(text):
                    continue
                if len(text) > 320:
                    hit = self.pattern.search(text)
                    start = min(len(text) - 320, max(0, hit.start() - 80)) if hit else 0
                    text = ('…' if start else '') + text[start:start + 320] + ('…' if start + 320 < len(text) else '')
                self.add(str(path), j + 1, text, page=page)
            end = i + self.context + 1
        return count

    def visit(self, parent, path, depth=0, *, queued=False):
        if self.entries <= 0 or time.monotonic() >= self.deadline:
            raise _RootLimit
        self.entries -= 1
        if not _safe_name(path.name):
            return
        try:
            st = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            if getattr(st, 'st_flags', 0) & _HIDDEN:
                self.partial = True
                return
            directory = stat.S_ISDIR(st.st_mode)
            if directory and queued:  # A queued file was replaced.
                self.partial = True
                return
            if not directory:
                ext = path.suffix[1:].lower()
                document = ext in document_reader.FORMATS
                if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1
                        or (not document and ext not in _TEXT)
                        or not any(fnmatchcase(path.name.casefold(), g) for g in self.globs)):
                    if depth == 0:
                        self.partial = True
                    return
                maximum = (document_reader.PDF_MAX_BYTES if ext == 'pdf' else
                           document_reader.MAX_BYTES if document else _FILE_BYTES)
                if document and not queued:
                    if st.st_size > maximum:
                        self.incomplete_documents += 1
                        self.partial = True
                        return
                    heapq.heappush(self.queue, (st.st_mtime_ns, path))
                    if len(self.queue) > _DOCUMENT_QUEUE:
                        heapq.heappop(self.queue)
                        self.partial = True
                    return
                if st.st_size > min(self.bytes_left, maximum):
                    self.partial = True
                    return
            # Never follow links, even if an entry was swapped after stat.
            fd = os.open(path.name, _OPEN | (os.O_DIRECTORY if directory else 0), dir_fd=parent)
            try:
                current = os.fstat(fd)
                if not os.path.samestat(st, current) or st.st_ctime_ns != current.st_ctime_ns:
                    self.partial = True
                    return
                if directory:
                    if depth >= 24:
                        self.partial = True
                        return
                    with os.scandir(fd) as entries:
                        for child in entries:
                            self.visit(fd, path / child.name, depth + 1)
                else:
                    self.bytes_left -= st.st_size
                    data = os.read(fd, st.st_size)
                    if len(data) == st.st_size and os.fstat(fd).st_ctime_ns == st.st_ctime_ns:
                        self.match(path, data)
                    else:
                        self.partial = True
            finally:
                os.close(fd)
        except OSError:
            self.partial = True

    def visit_path(self, path, *, queued=False):
        # Reopen every component without following links, including in the document pass.
        with ExitStack() as stack:
            fd = None
            base = next(root for root in _paths(None) if path.is_relative_to(root))
            for i, part in enumerate(path.parts[:-1], start=1):
                fd = os.open(part, _OPEN | os.O_DIRECTORY, dir_fd=fd)
                stack.callback(os.close, fd)
                if i >= len(base.parts) and getattr(os.fstat(fd), 'st_flags', 0) & _HIDDEN:
                    raise _RootLimit
            self.visit(fd, path, queued=queued)

    def scan(self, paths):
        stop = time.monotonic() + _SECONDS
        queues = []
        for index, path in enumerate(paths):
            now = time.monotonic()
            self.deadline = now + (stop - now) / (len(paths) - index)
            self.entries, self.bytes_left = _ENTRIES, _ROOT_BYTES
            self.queue = []
            try:
                self.visit_path(path)
            except (_RootLimit, OSError):
                self.partial = True
            queues.append(sorted(self.queue, reverse=True))

        # Slow importers must not consume the text budget or starve other roots.
        # Inspect recent documents first and rotate between the requested roots.
        remaining = [_DOCUMENT_ROOT_BYTES] * len(paths)
        self.deadline = time.monotonic() + self.document_seconds
        self.entries = sum(map(len, queues))
        for group in zip_longest(*queues):
            for index, item in enumerate(group):
                if item is None:
                    continue
                if time.monotonic() >= self.deadline:
                    raise _RootLimit
                self.bytes_left = remaining[index]
                try:
                    self.visit_path(item[1], queued=True)
                except (_RootLimit, OSError):
                    self.partial = True
                remaining[index] = self.bytes_left

    def run(self, paths):
        try:
            self.scan(paths)
        except (_RootLimit, _Stop):
            self.partial = True
        if self.incomplete_documents:
            self.result['incomplete_documents'] = self.incomplete_documents
        if self.partial:
            self.result.update(truncated=True, total_count_is_lower_bound=True,
                               warning='部分文件或内容未能搜索，结果可能不全。可指定更小的目录或文件。')
        elif self.result.get('results_limited'):
            self.result.update(truncated=True, warning='命中较多，仅列出部分片段。请缩小关键词或翻页。')
        return self.result


def search(args):
    """Run the same policy in a short-lived stdlib worker. Bound even stalled file I/O."""
    if not can_search(args):
        return json.dumps({'error': 'Unsupported local content search'})
    try:
        child = subprocess.run([sys.executable, '-I', '-S', '-B', os.path.abspath(__file__)],
                               cwd='/', env={'HOME': str(Path.home())}, input=json.dumps(args).encode(),
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=_SECONDS + _DOCUMENT_SECONDS + 1, check=True)
        return child.stdout.decode('utf-8')
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return json.dumps({'error': 'Local content search interrupted or timed out'})


if __name__ == '__main__':
    request = json.loads(sys.stdin.buffer.read(16384))
    if not can_search(request):
        raise SystemExit(1)
    def progress(scanned, total):
        print(json.dumps({'scanned': scanned, 'total': total}), flush=True)

    full = sys.argv[1:] == ['--full-pdf']
    if full:
        import signal
        import threading

        # Exit through the reader's finally blocks on cancellation, including
        # when a service restart abruptly orphans this isolated worker.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
        owner = os.getppid()

        def watch_owner():
            while os.getppid() == owner and owner != 1:
                time.sleep(1)
            os.kill(os.getpid(), signal.SIGTERM)

        threading.Thread(target=watch_owner, daemon=True).start()
    worker = _Search(request, progress=progress if full else None,
                     seconds=_FULL_PDF_SECONDS if full else _DOCUMENT_SECONDS)
    response = worker.run(_paths(request.get('path')))
    sys.stdout.buffer.write(json.dumps(response, ensure_ascii=False).encode('utf-8') + b'\n')
