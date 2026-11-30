# -*- coding: utf-8 -*-
"""Install / uninstall hooks.

The scheduled action, access rights and list view differ between Odoo
versions (cron fields numbercall/doall disappeared in 18, ``ir.model.access``
became ``ir.access`` in 20, ``tree`` became ``list`` in 18, hook signatures
changed in 17). Creating them from Python lets one module serve all versions.
"""
import logging
from datetime import datetime, timedelta, time as dtime

from odoo import SUPERUSER_ID, api, release

_logger = logging.getLogger(__name__)

MODULE = 'odoo_log_cleanup'
RUN_HOUR = 1  # 01:00 local time


def _env(args):
    first = args[0]
    if isinstance(first, api.Environment):
        return first
    return api.Environment(first, SUPERUSER_ID, {})


def _register(env, name, record):
    """Bind ``record`` to ``odoo_log_cleanup.<name>`` so uninstall removes it."""
    data = env['ir.model.data'].sudo()
    existing = data.search([('module', '=', MODULE), ('name', '=', name)], limit=1)
    vals = {'module': MODULE, 'name': name, 'model': record._name,
            'res_id': record.id, 'noupdate': True}
    if existing:
        existing.write(vals)
    else:
        data.create(vals)


def _lookup(env, name):
    rec = env['ir.model.data'].sudo().search([('module', '=', MODULE), ('name', '=', name)], limit=1)
    if not rec:
        return env['ir.model.data'].browse()
    target = env[rec.model].sudo().browse(rec.res_id)
    return target if target.exists() else env[rec.model].browse()


def _system_tz():
    try:
        with open('/etc/timezone') as fh:
            return fh.read().strip()
    except (IOError, OSError):
        return ''


def _next_run_utc(env):
    """Next 01:00 in the admin user's timezone (fallback: server timezone)."""
    import pytz
    tzname = ''
    try:
        tzname = env.ref('base.user_admin').sudo().tz or ''
    except Exception:
        pass
    for candidate in (tzname, _system_tz(), 'UTC'):
        try:
            tz = pytz.timezone(candidate) if candidate else None
        except Exception:
            tz = None
        if tz:
            break
    now_local = datetime.now(pytz.utc).astimezone(tz)
    run = tz.localize(datetime.combine(now_local.date(), dtime(RUN_HOUR, 0)))
    if run <= now_local:
        run = tz.localize(datetime.combine(now_local.date() + timedelta(days=1), dtime(RUN_HOUR, 0)))
    return run.astimezone(pytz.utc).replace(tzinfo=None)


def _ensure_config(env):
    Config = env['log.cleanup.config'].sudo()
    cfg = _lookup(env, 'config_default')
    if not cfg:
        cfg = Config.search([], limit=1) or Config.create({'name': 'Odoo Log Cleanup', 'days': 7})
        _register(env, 'config_default', cfg)
    return cfg


def _ensure_cron(env, cfg):
    cron = _lookup(env, 'cron_log_cleanup')
    if cron:
        return cron
    from .models.log_cleanup import configured_logfile
    has_logfile = bool(configured_logfile())
    Cron = env['ir.cron'].sudo()
    model = env['ir.model'].sudo().search([('model', '=', 'log.cleanup.config')], limit=1)
    vals = {
        'name': 'Odoo Log Cleanup: trim the log file',
        'model_id': model.id,
        'state': 'code',
        'code': 'model._cron_run()',
        'user_id': SUPERUSER_ID,
        'interval_number': 1,
        'interval_type': 'days',
        'nextcall': _next_run_utc(env),
        # no logfile in the Odoo config = the system does not want a log file: start switched off
        'active': has_logfile,
    }
    fields_ = Cron._fields
    if 'numbercall' in fields_:
        vals['numbercall'] = -1
    if 'doall' in fields_:
        vals['doall'] = False
    cron = Cron.create(vals)
    _register(env, 'cron_log_cleanup', cron)
    cfg.sudo().write({'cron_id': cron.id, 'cron_off_no_logfile': not has_logfile})
    return cron


def _ensure_access(env):
    """Full access to the two models for Settings administrators only."""
    group = env.ref('base.group_system')
    for model_name in ('log.cleanup.config', 'log.cleanup.run'):
        key = 'access_%s_system' % model_name.replace('.', '_')
        if _lookup(env, key):
            continue
        model = env['ir.model'].sudo().search([('model', '=', model_name)], limit=1)
        if 'ir.model.access' in env:
            record = env['ir.model.access'].sudo().create({
                'name': key, 'model_id': model.id, 'group_id': group.id,
                'perm_read': True, 'perm_write': True, 'perm_create': True, 'perm_unlink': True,
            })
        else:  # Odoo 20+: ir.access
            record = env['ir.access'].sudo().create({
                'name': key, 'model_id': model.id, 'group_id': group.id, 'operation': 'crud',
            })
        _register(env, key, record)


def _ensure_list_view(env):
    """Run-history list view: the root tag is ``tree`` up to 17 and ``list`` from 18."""
    if _lookup(env, 'view_log_cleanup_run_list'):
        return
    tag = 'list' if release.version_info[0] >= 18 else 'tree'
    arch = (
        '<%(t)s string="Log cleanup runs" create="false" edit="false" delete="false" '
        'decoration-danger="state == \'error\'" decoration-warning="state == \'skipped\'">'
        '<field name="run_date"/><field name="trigger"/><field name="state"/>'
        '<field name="days"/><field name="size_before"/><field name="size_after"/>'
        '<field name="duration"/><field name="message"/>'
        '</%(t)s>' % {'t': tag}
    )
    view = env['ir.ui.view'].sudo().create({
        'name': 'log.cleanup.run.list',
        'model': 'log.cleanup.run',
        'type': tag,
        'arch': arch,
    })
    _register(env, 'view_log_cleanup_run_list', view)


def post_init_hook(*args):
    env = _env(args)
    cfg = _ensure_config(env)
    _ensure_access(env)
    _ensure_list_view(env)
    _ensure_cron(env, cfg)
    _logger.info('odoo_log_cleanup installed: scheduled action created')


def uninstall_hook(*args):
    env = _env(args)
    for name in ('cron_log_cleanup', 'view_log_cleanup_run_list',
                 'access_log_cleanup_config_system', 'access_log_cleanup_run_system'):
        record = _lookup(env, name)
        if record:
            record.sudo().unlink()
