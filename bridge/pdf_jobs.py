"""A single cancellable, read-only PDF lookup per paired voice session."""
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time

import content_search

FOREGROUND = 18
KEEP_RESULT = 300
_FAILED = '文档搜索中断了，结果不完整。请指定文件重试。'


def requested(question, args):
    return (bool(re.search(r'pdf|扫描件|扫描版', question, re.I))
            and content_search.can_search(args))


class Job:
    """Only page counts and bounded search hits leave the isolated search worker."""
    def __init__(self, args):
        self.args = args
        self.done = threading.Event()
        self.stopped = threading.Event()
        self.progress = (0, 0)
        self.result = None
        self.expires = float('inf')
        self.proc = None

    def start(self):
        threading.Thread(target=self._run, daemon=True, name='pdf-search').start()

    def stop(self):
        self.stopped.set()
        self.result = None
        proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def _run(self):
        guard = threading.Timer(content_search._FULL_PDF_SECONDS + 12, self.stop)
        guard.daemon = True
        guard.start()
        try:
            with subprocess.Popen([sys.executable, '-I', '-S', '-B', content_search.__file__, '--full-pdf'],
                                  cwd='/', env={'HOME': str(Path.home())}, start_new_session=True,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL) as proc:
                self.proc = proc
                if self.stopped.is_set():
                    self.stop()
                    return
                proc.stdin.write(json.dumps(self.args).encode())
                proc.stdin.close()
                try:
                    for line in proc.stdout:
                        row = json.loads(line)
                        if set(row) == {'scanned', 'total'}:
                            self.progress = (row['scanned'], row['total'])
                        elif len(line) <= content_search._REPLY_BYTES and 'total_count' in row:
                            if proc.wait(timeout=3) == 0 and not self.stopped.is_set():
                                self.result = row
                            return
                finally:
                    if proc.poll() is None:
                        self.stop()
        except (OSError, ValueError, subprocess.SubprocessError):
            self.stop()
        finally:
            guard.cancel()
            self.proc = None
            if self.stopped.is_set():
                self.result = None
            self.expires = time.monotonic() + KEEP_RESULT
            self.done.set()

    def status(self):
        if not self.done.is_set():
            scanned, total = self.progress
            progress = f'已查 {scanned} 页，已打开的文档共 {total} 页。' if total else ''
            return '文档还在搜索。' + progress + '稍后请说“查看搜索结果”。'
        if self.result is None:
            return _FAILED
        data = self.result
        pages = data.get('pdf_pages_scanned', 0)
        lead = '搜索范围不完整。' if data.get('truncated') else ''
        if pages:
            lead += f'已查 {pages} 页。'
        if not data['total_count']:
            return lead + '已查内容里没找到关键词。'
        hits = [m for m in data.get('matches', []) if m.get('matched', True)]
        if not hits:
            return lead + f"有 {data['total_count']} 处结果。请指定文件查询详情。"
        hit = hits[0]
        numbers = list(dict.fromkeys(m['page'] for m in hits if m.get('page') and m['path'] == hit['path']))
        page = ('第 ' + '、'.join(map(str, numbers[:5])) + ' 页') if numbers else ''
        if len(numbers) > 5 or any(m['path'] != hit['path'] for m in hits):
            lead += '部分命中如下。'
        name = Path(hit['path']).name
        if len(name) > 16:
            name = name[:12] + '…'
        return lead + f"《{name}》{page}，{hit['content']}"


def followup(access, question):
    """Called under the active grant's condition lock. Never start another read here."""
    q = re.sub(r'[\s，。！？,.!?、]', '', question)
    if not re.fullmatch(r'(?:请|帮我|请帮我)?(?:查看|查询|看看|查一下|停止|取消)?'
                        r'(?:上次|上一个)?(?:PDF|文档|扫描件)?(?:搜索|检索|识别|扫描)(?:结果|进度|到哪了|完了吗)?', q, re.I):
        return None
    cancel = '停止' in q or '取消' in q
    if not cancel and not q.endswith(('结果', '进度', '到哪了', '完了吗')):
        return None
    job = access.pdf_job
    if job is None:
        return '目前没有可查询的文档搜索任务。'
    if cancel:
        job.stop()
        access.pdf_job = None
        return '已停止文档搜索并清除本次结果。'
    return job.status()


def lookup(access, grant, args, end, cancel):
    """Return (tool result, immediate voice answer). No general agent runs in the background."""
    with access.cv:
        if not access.valid(grant) or cancel.is_set():
            return None, _FAILED
        old = access.pdf_job
        if old is not None and not old.done.is_set():
            return None, '已有文档搜索正在进行。可说“查看搜索结果”或“停止文档搜索”。'
        job = access.pdf_job = Job(args)
        job.start()
    until = min(time.monotonic() + FOREGROUND, end - 12)
    while not job.done.wait(0.15):
        if cancel.is_set() or not access.valid(grant):
            job.stop()
            return None, _FAILED
        if time.monotonic() >= until:
            return None, job.status()
    with access.cv:
        if not access.valid(grant) or cancel.is_set() or access.pdf_job is not job:
            job.stop()
            return None, _FAILED
        access.pdf_job = None
        if not job.result:
            return None, _FAILED
        return job.result, None
