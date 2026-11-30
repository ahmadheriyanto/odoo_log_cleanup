# -*- coding: utf-8 -*-
"""Pure-Python helpers that trim an Odoo log file to its last N days.

No Odoo imports here, so the logic is unit-testable on its own and stays
compatible with every Odoo version / Python >= 3.6.

Odoo log lines start with ``YYYY-MM-DD HH:MM:SS,mmm``. Lines without that
prefix (tracebacks, multi-line messages) belong to the previous entry.
"""
import datetime
import os
import re
import shutil
import time

try:  # POSIX only; the servers are Linux
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

TS_RE = re.compile(br'^(\d{4}-\d{2}-\d{2}) \d{2}:\d{2}:\d{2}')
COPY_CHUNK = 8 * 1024 * 1024
SEARCH_WINDOW = 1024 * 1024       # binary search stops at 1 MiB windows
MAX_PROBE_LINES = 50000


def human_size(num):
    num = float(num)
    for unit in ('B', 'KB', 'MB', 'GB'):
        if num < 1024 or unit == 'GB':
            return ('%d %s' % (num, unit)) if unit == 'B' else ('%.1f %s' % (num, unit))
        num /= 1024.0


def _align(f, pos):
    """Position ``f`` on the first line start at or after ``pos``."""
    if pos <= 0:
        f.seek(0)
        return
    f.seek(pos - 1)
    if f.read(1) != b'\n':
        f.readline()


def _probe(f, pos):
    """First timestamped line at or after ``pos``: ``(line_start, date)`` or None."""
    _align(f, pos)
    for _ in range(MAX_PROBE_LINES):
        start = f.tell()
        line = f.readline()
        if not line:
            return None
        match = TS_RE.match(line)
        if match:
            return start, match.group(1)
    return None


def find_keep_offset(path, cutoff):
    """Byte offset of the first entry dated >= ``cutoff`` (bytes ``YYYY-MM-DD``).

    Returns ``None`` when the file has no Odoo-style timestamp at all, ``0`` when
    nothing is older than the cutoff and the file size when everything is.
    """
    size = os.path.getsize(path)
    with open(path, 'rb') as f:
        first = _probe(f, 0)
        if first is None:
            return None
        if first[1] >= cutoff:
            return 0
        lo, hi = 0, size
        # Entries are written in time order, so a binary search narrows the
        # candidate window without reading the (possibly multi-GB) old part.
        while hi - lo > SEARCH_WINDOW:
            mid = (lo + hi) // 2
            probe = _probe(f, mid)
            if probe is None or probe[1] >= cutoff:
                hi = mid
            else:
                lo = probe[0] + 1
        _align(f, lo)
        while True:
            start = f.tell()
            line = f.readline()
            if not line:
                return size
            match = TS_RE.match(line)
            if match and match.group(1) >= cutoff:
                return start


def _rewrite_tail(path, keep_offset):
    """Replace ``path`` with its bytes from ``keep_offset`` on.

    The new file is written next to the log and renamed over it. Odoo opens its
    log with ``WatchedFileHandler`` which re-opens the file when the inode
    changes, so no restart is needed. Bytes that reach the old inode during the
    swap are copied over afterwards.
    """
    tmp = path + '.trim.tmp'
    try:
        with open(path, 'rb') as src:
            with open(tmp, 'wb') as dst:
                src.seek(keep_offset)
                while True:
                    chunk = src.read(COPY_CHUNK)
                    if not chunk:
                        break
                    dst.write(chunk)
            try:
                shutil.copymode(path, tmp)
            except OSError:
                pass
            os.replace(tmp, path)
            # catch-up for lines written to the old inode just before the swap
            time.sleep(1.0)
            rest = src.read()
            if rest:
                with open(path, 'ab') as out:
                    out.write(rest)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def trim_log(path, days, today=None):
    """Delete log entries older than ``days`` days. Returns a result dict.

    Keys: ``status`` (ok / skipped / error), ``message``, ``size_before``,
    ``size_after``. Entries dated from ``today - days`` (00:00) on are kept.
    """
    result = {'status': 'ok', 'message': '', 'size_before': 0, 'size_after': 0}
    try:
        days = int(days)
        if days < 1:
            raise ValueError('days must be >= 1')
        if not path or not os.path.isfile(path):
            result.update(status='skipped', message='Log file not found: %s' % path)
            return result
        directory = os.path.dirname(path) or '.'
        if not os.access(path, os.R_OK | os.W_OK) or not os.access(directory, os.W_OK):
            result.update(status='error', message='No write access to %s (or its folder)' % path)
            return result

        today = today or datetime.date.today()
        cutoff = (today - datetime.timedelta(days=days)).strftime('%Y-%m-%d').encode()
        size = os.path.getsize(path)
        result['size_before'] = result['size_after'] = size

        lock = None
        if fcntl is not None:
            lock = open(path, 'rb')
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (IOError, OSError):
                lock.close()
                result.update(status='skipped', message='Another cleanup is running on this log file')
                return result
        try:
            keep = find_keep_offset(path, cutoff)
            if keep is None:
                result.update(status='skipped', message='No Odoo timestamps found in the log; left untouched')
            elif keep == 0:
                result['message'] = 'Nothing older than %s; log left as is (%s)' % (
                    cutoff.decode(), human_size(size))
            elif keep >= size:
                result.update(status='skipped', message=(
                    'Every entry is older than %s; refusing to empty the log' % cutoff.decode()))
            else:
                tail = size - keep
                free = shutil.disk_usage(directory).free
                if free < tail * 1.2 + 10 * 1024 * 1024:
                    result.update(status='error', message=(
                        'Not enough free disk space to rewrite the log (%s needed, %s free)' % (
                            human_size(tail), human_size(free))))
                else:
                    _rewrite_tail(path, keep)
                    after = os.path.getsize(path)
                    result['size_after'] = after
                    result['message'] = 'Removed entries before %s: %s -> %s (freed %s)' % (
                        cutoff.decode(), human_size(size), human_size(after), human_size(max(size - after, 0)))
        finally:
            if lock is not None:
                lock.close()
    except Exception as exc:  # never let the scheduled action crash
        result.update(status='error', message='%s: %s' % (exc.__class__.__name__, exc))
    return result
