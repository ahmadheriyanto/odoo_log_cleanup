# -*- coding: utf-8 -*-
{
    'name': 'Odoo Log Cleanup',
    'version': '19.0.1.0.1',
    'summary': 'Keep the Odoo log file small: a nightly scheduled action deletes entries older than 7 days (or 14, or your choice)',
    'category': 'Tools',
    'description': """
Odoo Log Cleanup
================
Odoo writes every request and message to one log file and never shrinks it.
After a few months the file is several gigabytes. This module adds a scheduled
action that runs every night at 01:00 and deletes the entries older than the
number of days you choose (7 by default), so the log stays small without
log-rotation tools or server access.

Highlights
----------
* Default 7 days. Change it to 14 or any number >= 1 in Settings > Log Cleanup.
* Runs only when the Odoo configuration has a ``logfile``. Without one the
  scheduled action is switched off (the system does not keep a log file), and
  it is switched on again automatically when a ``logfile`` appears.
* Monitor it from inside Odoo: scheduled action on/off, next run, last result
  and a history of every run (size before / after, seconds, message).
* A "Run now" button for an immediate cleanup.
* Optional "Log file to clean" per database, for servers where several Odoo
  instances share one database server.
* No restart needed: Odoo keeps writing to the cleaned file.
* Same module for Odoo 12, 15, 16, 17, 19 and 20. Community and Enterprise.
* Free. Uninstalling removes the scheduled action and all of its data.

Components to install
---------------------
* Odoo module: base (nothing else required).
* No Python library to install.
* The Odoo user must be able to write to the log file and its folder.
""",
    'author': 'Ahmad Heriyanto',
    'maintainer': 'Ahmad Heriyanto',
    'website': 'https://www.aplikasierp.online',
    'images': ['static/description/banner.png'],
    'license': 'LGPL-3',
    'depends': ['base'],
    'data': [
        'views/log_cleanup_views.xml',
    ],
    'post_init_hook': 'post_init_hook',
    'uninstall_hook': 'uninstall_hook',
    'installable': True,
    'application': False,
    'auto_install': False,
}
