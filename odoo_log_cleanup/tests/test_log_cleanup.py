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
        # on when the Odoo config has a logfile, off when it has none
        self.assertEqual(cfg.cron_active, bool(log_cleanup.configured_logfile()))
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

    def test_14_override_cleans_the_chosen_log_not_the_process_log(self):
        """When another Odoo instance picks up this database's cron, the override
        makes sure the database's own log is the one that is cleaned."""
        tmp = tempfile.mkdtemp()
        own = os.path.join(tmp, 'own_instance.log')
        process = os.path.join(tmp, 'process_instance.log')
        today = datetime.date.today()
        _make_log(own, today, 20)
        _make_log(process, today, 20)
        process_before = os.path.getsize(process)
        cfg = self.env['log.cleanup.config']._get_config()
        cfg.logfile_override = own
        with patch.object(log_cleanup, 'configured_logfile', return_value=process), \
                patch.object(log_cleanup, 'uses_rotating_handler', return_value=False):
            res = cfg._run_cleanup(trigger='cron')
        self.assertEqual(res['status'], 'ok', res['message'])
        self.assertEqual(cfg.run_ids[0].logfile, own)
        self.assertEqual(os.path.getsize(process), process_before, 'the process log must stay untouched')
        with open(own) as fh:
            self.assertTrue(fh.readline().startswith(
                (today - datetime.timedelta(days=7)).strftime('%Y-%m-%d')))
        for name in os.listdir(tmp):
            os.remove(os.path.join(tmp, name))
        os.rmdir(tmp)

    def test_17_no_logfile_switches_the_scheduled_action_off_and_back_on(self):
        cfg = self.env['log.cleanup.config']._get_config()
        with patch.object(log_cleanup, 'configured_logfile', return_value='/tmp/x.log'):
            cfg._sync_cron_with_logfile()
            cfg.cron_id.active = True
            cfg.cron_off_no_logfile = False
        # no logfile -> off, remembered
        with patch.object(log_cleanup, 'configured_logfile', return_value=''):
            cfg._sync_cron_with_logfile()
        self.assertFalse(cfg.cron_id.active)
        self.assertTrue(cfg.cron_off_no_logfile)
        # logfile appears again -> back on
        with patch.object(log_cleanup, 'configured_logfile', return_value='/tmp/x.log'):
            cfg._sync_cron_with_logfile()
        self.assertTrue(cfg.cron_id.active)
        self.assertFalse(cfg.cron_off_no_logfile)

    def test_18_action_switched_off_by_an_admin_stays_off(self):
        cfg = self.env['log.cleanup.config']._get_config()
        cfg.cron_id.active = False
        cfg.cron_off_no_logfile = False
        with patch.object(log_cleanup, 'configured_logfile', return_value='/tmp/x.log'):
            cfg._sync_cron_with_logfile()
        self.assertFalse(cfg.cron_id.active, 'must not override a manual switch-off')

    def test_19_run_now_without_logfile_leaves_the_action_off(self):
        cfg = self.env['log.cleanup.config']._get_config()
        cfg.cron_id.active = True
        with patch.object(log_cleanup, 'configured_logfile', return_value=''):
            cfg.action_run_now()
        self.assertFalse(cfg.cron_id.active)
        self.assertEqual(cfg.last_state, 'skipped')

    def test_15_override_does_not_run_without_odoo_logfile(self):
        """The rule stays: if the Odoo config has no logfile, nothing runs."""
        cfg = self.env['log.cleanup.config']._get_config()
        cfg.logfile_override = '/tmp/some_instance.log'
        with patch.object(log_cleanup, 'configured_logfile', return_value=''):
            res = cfg._run_cleanup(trigger='cron')
        self.assertEqual(res['status'], 'skipped')

    def test_16_override_must_be_an_absolute_log_path(self):
        from odoo.exceptions import ValidationError
        cfg = self.env['log.cleanup.config']._get_config()
        for bad in ('relative/odoo.log', '/etc/passwd', '/var/log/odoo/odoo'):
            with self.assertRaises(ValidationError):
                cfg.logfile_override = bad
        cfg.logfile_override = '/var/log/odoo/odoo.log'
        cfg.logfile_override = False
