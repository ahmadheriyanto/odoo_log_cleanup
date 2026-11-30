# -*- coding: utf-8 -*-
import datetime
import os
import tempfile
from unittest.mock import patch

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from ..models import log_cleanup, log_trim


def _line(day, n=0):
    return '%s 10:%02d:00,123 1 INFO db odoo.test: entry %d\n' % (day, n % 60, n)


def _make_log(path, today, span_days, with_traceback=True):
    """One entry per hour for ``span_days`` days before ``today`` (inclusive)."""
    with open(path, 'w') as fh:
        for back in range(span_days, -1, -1):
            day = (today - datetime.timedelta(days=back)).strftime('%Y-%m-%d')
            for hour in range(24):
                fh.write('%s %02d:00:00,000 1 INFO db odoo.test: entry\n' % (day, hour))
                if with_traceback and hour == 5:
                    fh.write('%s %02d:00:01,000 1 ERROR db odoo.test: boom\n' % (day, hour))
                    fh.write('Traceback (most recent call last):\n  File "x.py", line 1\nValueError: x\n')


@tagged('post_install', '-at_install', 'log_cleanup')
class TestLogTrim(TransactionCase):

    def setUp(self):
        super().setUp()
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, 'odoo.log')
        self.today = datetime.date(2026, 11, 30)

    def tearDown(self):
        for name in os.listdir(self.dir):
            os.remove(os.path.join(self.dir, name))
        os.rmdir(self.dir)
        super().tearDown()

    def _dates(self):
        with open(self.path, 'rb') as fh:
            return sorted({m.group(1).decode() for m in
                           (log_trim.TS_RE.match(l) for l in fh) if m})

    def test_01_removes_only_older_than_days(self):
        _make_log(self.path, self.today, 20)
        res = log_trim.trim_log(self.path, 7, today=self.today)
        self.assertEqual(res['status'], 'ok', res['message'])
        dates = self._dates()
        self.assertEqual(dates[0], '2026-11-23')     # today - 7 kept
        self.assertEqual(dates[-1], '2026-11-30')
        self.assertLess(res['size_after'], res['size_before'])

    def test_02_keeps_traceback_lines_of_kept_entries_only(self):
        _make_log(self.path, self.today, 20)
        log_trim.trim_log(self.path, 7, today=self.today)
        with open(self.path) as fh:
            content = fh.read()
        self.assertTrue(content.startswith('2026-11-23 00:00:00'))   # no orphan traceback first
        self.assertEqual(content.count('Traceback'), 8)              # 23..30 inclusive

    def test_03_14_days(self):
        _make_log(self.path, self.today, 30)
        log_trim.trim_log(self.path, 14, today=self.today)
        self.assertEqual(self._dates()[0], '2026-11-16')

    def test_04_nothing_to_trim(self):
        _make_log(self.path, self.today, 3)
        before = open(self.path, 'rb').read()
        res = log_trim.trim_log(self.path, 7, today=self.today)
        self.assertEqual(res['status'], 'ok')
        self.assertEqual(open(self.path, 'rb').read(), before)

    def test_05_refuses_to_empty_the_log(self):
        _make_log(self.path, self.today - datetime.timedelta(days=60), 3)
        res = log_trim.trim_log(self.path, 7, today=self.today)
        self.assertEqual(res['status'], 'skipped')
        self.assertGreater(os.path.getsize(self.path), 0)

    def test_06_missing_file_and_foreign_format(self):
        self.assertEqual(log_trim.trim_log(self.path, 7)['status'], 'skipped')
        with open(self.path, 'w') as fh:
            fh.write('hello\nworld\n')
        res = log_trim.trim_log(self.path, 7, today=self.today)
        self.assertEqual(res['status'], 'skipped')
        self.assertEqual(open(self.path).read(), 'hello\nworld\n')

    def test_07_large_file_binary_search(self):
        # ~40 MB so the binary search (1 MiB window) really runs
        with open(self.path, 'w') as fh:
            for back in range(40, -1, -1):
                day = (self.today - datetime.timedelta(days=back)).strftime('%Y-%m-%d')
                for n in range(12000):
                    fh.write('%s %02d:%02d:%02d,000 1 INFO db odoo.test: padding padding padding %d\n' % (
                        day, n // 3600 % 24, n // 60 % 60, n % 60, n))
        self.assertGreater(os.path.getsize(self.path), 30 * 1024 * 1024)
        res = log_trim.trim_log(self.path, 7, today=self.today)
        self.assertEqual(res['status'], 'ok', res['message'])
        dates = self._dates()
        self.assertEqual((dates[0], dates[-1]), ('2026-11-23', '2026-11-30'))

    def test_08_days_validation(self):
        self.assertEqual(log_trim.trim_log(self.path, 0)['status'], 'error')


@tagged('post_install', '-at_install', 'log_cleanup')
class TestLogCleanupModel(TransactionCase):

    def test_10_default_config_and_cron(self):
        cfg = self.env['log.cleanup.config']._get_config()
        self.assertEqual(cfg.days, 7)
        self.assertTrue(cfg.cron_id, 'scheduled action must exist')
        self.assertTrue(cfg.cron_active)
        self.assertEqual(cfg.cron_id.interval_type, 'days')

    def test_11_no_logfile_means_skipped(self):
        cfg = self.env['log.cleanup.config']._get_config()
        with patch.object(log_cleanup, 'configured_logfile', return_value=''):
            res = cfg._run_cleanup(trigger='cron')
        self.assertEqual(res['status'], 'skipped')
        self.assertEqual(cfg.last_state, 'skipped')
        self.assertTrue(cfg.run_ids)

    def test_12_run_trims_configured_logfile(self):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, 'o.log')
        today = datetime.date.today()
        _make_log(path, today, 20)
        cfg = self.env['log.cleanup.config']._get_config()
        cfg.days = 14
        with patch.object(log_cleanup, 'configured_logfile', return_value=path), \
                patch.object(log_cleanup, 'uses_rotating_handler', return_value=False):
            cfg._cron_run()
        self.assertEqual(cfg.last_state, 'ok')
        with open(path) as fh:
            first = fh.readline()
        self.assertTrue(first.startswith((today - datetime.timedelta(days=14)).strftime('%Y-%m-%d')))
        os.remove(path)
        os.rmdir(tmp)

    def test_13_days_must_be_positive(self):
        from odoo.exceptions import ValidationError
        cfg = self.env['log.cleanup.config']._get_config()
        with self.assertRaises(ValidationError):
            cfg.days = 0
