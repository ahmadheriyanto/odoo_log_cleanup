# -*- coding: utf-8 -*-
import logging
import os
import time
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import config

from . import log_trim

_logger = logging.getLogger(__name__)

KEEP_RUNS = 200  # run history rows kept


def configured_logfile():
    """The ``logfile`` of the Odoo config, or ``''`` when Odoo logs to stdout/syslog."""
    path = config.get('logfile')
    if not path or path is True:
        return ''
    if config.get('syslog'):
        return ''
    return str(path)


def uses_rotating_handler(path):
    """True if this process logs to ``path`` through a handler that does not
    follow a replaced file (Odoo 12's built-in ``logrotate``)."""
    import logging.handlers
    watched = (logging.handlers.WatchedFileHandler,)
    for handler in logging.getLogger().handlers:
        base = getattr(handler, 'baseFilename', None)
        if base and os.path.abspath(base) == os.path.abspath(path):
            if isinstance(handler, logging.handlers.BaseRotatingHandler) and not isinstance(handler, watched):
                return True
    return False


class LogCleanupRun(models.Model):
    _name = 'log.cleanup.run'
    _description = 'Log Cleanup Run'
    _order = 'id desc'

    name = fields.Char(string='Run', required=True)
    config_id = fields.Many2one('log.cleanup.config', ondelete='cascade')
    run_date = fields.Datetime(string='Date', default=fields.Datetime.now, readonly=True)
    trigger = fields.Selection([('cron', 'Scheduled'), ('manual', 'Manual')], string='Trigger', readonly=True)
    state = fields.Selection([('ok', 'OK'), ('skipped', 'Skipped'), ('error', 'Error')],
                             string='Result', readonly=True)
    days = fields.Integer(string='Days kept', readonly=True)
    logfile = fields.Char(string='Log file', readonly=True)
    size_before = fields.Char(string='Size before', readonly=True)
    size_after = fields.Char(string='Size after', readonly=True)
    duration = fields.Float(string='Seconds', readonly=True)
    message = fields.Text(string='Message', readonly=True)


class LogCleanupConfig(models.Model):
    _name = 'log.cleanup.config'
    _description = 'Log Cleanup Settings'

    name = fields.Char(default='Odoo Log Cleanup', required=True)
    days = fields.Integer(
        string='Days to keep', default=7, required=True,
        help='Log entries dated before (today - this many days) are deleted. '
             'Use 7 or 14, or any number >= 1.')
    logfile_override = fields.Char(
        string='Log file to clean (optional)',
        help='Leave empty to clean the log file of the Odoo process that runs the scheduled action. '
             'Fill it with the full path of this database\'s own log when several Odoo instances share '
             'the same database server: a scheduled action can then be picked up by another instance, '
             'and this makes sure the right log is always cleaned. It must be an absolute path ending in .log.')
    cron_id = fields.Many2one('ir.cron', string='Scheduled action', readonly=True, ondelete='set null')
    cron_active = fields.Boolean(related='cron_id.active', readonly=False, string='Scheduled action active')
    cron_nextcall = fields.Datetime(related='cron_id.nextcall', readonly=False, string='Next run')
    logfile = fields.Char(string='Log file in use', compute='_compute_logfile')
    logfile_size = fields.Char(string='Current size', compute='_compute_logfile')
    last_run = fields.Datetime(string='Last run', readonly=True)
    last_state = fields.Selection([('ok', 'OK'), ('skipped', 'Skipped'), ('error', 'Error')],
                                  string='Last result', readonly=True)
    last_message = fields.Text(string='Last message', readonly=True)
    run_ids = fields.One2many('log.cleanup.run', 'config_id', string='Run history', readonly=True)
    cron_off_no_logfile = fields.Boolean(
        string='Switched off: no logfile', readonly=True,
        help='Set when this module switched the scheduled action off because the Odoo config has no logfile. '
             'The action is switched on again automatically when a logfile appears in the config.')

    @api.constrains('days')
    def _check_days(self):
        for rec in self:
            if rec.days < 1:
                raise ValidationError('Days to keep must be at least 1.')

    @api.constrains('logfile_override')
    def _check_logfile_override(self):
        for rec in self:
            path = (rec.logfile_override or '').strip()
            if path and (not os.path.isabs(path) or not path.endswith('.log')):
                raise ValidationError('The log file must be an absolute path that ends in ".log".')

    def _effective_logfile(self):
        """File this record cleans: the override if set, else the log of the running
        Odoo process. Empty when the Odoo config has no ``logfile`` at all (then the
        scheduled action must not run)."""
        self.ensure_one()
        base = configured_logfile()
        if not base:
            return ''
        return (self.logfile_override or '').strip() or base

    def _compute_logfile(self):
        for rec in self:
            path = rec._effective_logfile()
            if not path:
                rec.logfile = 'NOT CONFIGURED - the scheduled action will be skipped'
                rec.logfile_size = ''
            else:
                rec.logfile = path
                try:
                    rec.logfile_size = log_trim.human_size(os.path.getsize(path))
                except OSError:
                    rec.logfile_size = 'file not found'

    # ------------------------------------------------------------------
    def _sync_cron_with_logfile(self):
        """No ``logfile`` in the Odoo config means the system does not want a log file, so
        the scheduled action is switched off. It is switched on again only when this method
        switched it off earlier (an action that an administrator switched off stays off).

        Runs when the registry loads and on "Run now". It is never called from the
        scheduled action itself: the running cron row is locked by the cron runner."""
        has_logfile = bool(configured_logfile())
        for cfg in self.sudo().search([]):
            cron = cfg.cron_id
            if not cron:
                continue
            if not has_logfile and cron.active:
                cron.write({'active': False})
                cfg.write({'cron_off_no_logfile': True})
                _logger.info('Log cleanup: no logfile in the Odoo config, scheduled action switched off')
            elif has_logfile and not cron.active and cfg.cron_off_no_logfile:
                cron.write({'active': True})
                cfg.write({'cron_off_no_logfile': False})
                _logger.info('Log cleanup: a logfile is configured again, scheduled action switched on')

    def _register_hook(self):
        super(LogCleanupConfig, self)._register_hook()
        try:
            with self.env.cr.savepoint():
                self._sync_cron_with_logfile()
        except Exception:  # never block the registry from loading
            _logger.exception('Log cleanup: could not check the logfile setting')

    @api.model
    def _get_config(self):
        cfg = self.search([], limit=1)
        if not cfg:
            cfg = self.create({'name': 'Odoo Log Cleanup', 'days': 7})
        return cfg

    @api.model
    def _cron_run(self):
        """Entry point of the scheduled action."""
        self._get_config()._run_cleanup(trigger='cron')

    def action_run_now(self):
        self.ensure_one()
        self._sync_cron_with_logfile()
        self._run_cleanup(trigger='manual')
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def _run_cleanup(self, trigger='manual'):
        self.ensure_one()
        started = time.time()
        path = self._effective_logfile()
        if not path:
            res = {'status': 'skipped', 'size_before': 0, 'size_after': 0, 'message': (
                'No logfile is set in the Odoo config (Odoo logs to stdout/syslog); nothing to clean. '
                'The scheduled action is switched off while there is no logfile.')}
        elif path == configured_logfile() and uses_rotating_handler(path):
            res = {'status': 'skipped', 'size_before': 0, 'size_after': 0, 'message': (
                'This Odoo uses its built-in logrotate handler; replacing the file would break it. '
                'Skipped.')}
        else:
            _logger.info('Log cleanup: trimming %s to the last %d days', path, self.days)
            res = log_trim.trim_log(path, self.days)
        duration = time.time() - started
        log_level = logging.ERROR if res['status'] == 'error' else logging.INFO
        _logger.log(log_level, 'Log cleanup %s: %s', res['status'], res['message'])

        now = fields.Datetime.now()
        self.env['log.cleanup.run'].create({
            'name': fields.Datetime.to_string(now),
            'config_id': self.id,
            'run_date': now,
            'trigger': trigger,
            'state': res['status'],
            'days': self.days,
            'logfile': path,
            'size_before': log_trim.human_size(res['size_before']) if res['size_before'] else '',
            'size_after': log_trim.human_size(res['size_after']) if res['size_after'] else '',
            'duration': round(duration, 2),
            'message': res['message'],
        })
        self.write({'last_run': now, 'last_state': res['status'], 'last_message': res['message']})
        self._prune_history()
        return res

    def _prune_history(self):
        runs = self.env['log.cleanup.run'].search([], order='id desc')
        if len(runs) > KEEP_RUNS:
            runs[KEEP_RUNS:].unlink()
