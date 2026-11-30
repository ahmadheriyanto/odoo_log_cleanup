# Odoo Log Cleanup (Odoo 20.0)

Keeps the Odoo log file small. A scheduled action runs every night at 01:00 and
deletes the log entries older than N days (default 7).

* Module folder: `odoo_log_cleanup/`
* Odoo version: 20.0 (branch `20.0`). Other branches: 12.0, 15.0, 16.0, 17.0, 19.0, 20.0
* License: LGPL-3
* Price: free
* Requires: only `base`. No Python library to install.

## How it works

1. Install the module. Settings > Log Cleanup > Settings shows the days to keep (7),
   the schedule, the log file and its size.
2. Every night at 01:00 (the timezone of the Administrator user) the scheduled action
   deletes the entries dated before `today - days` from the file set as `logfile` in the
   Odoo configuration. If there is no `logfile` the scheduled action is switched off (it switches on again by itself when a `logfile` appears).
3. Every run is recorded under Settings > Log Cleanup > Run history.

Full description, screenshots and FAQ: `odoo_log_cleanup/static/description/index.html`
(shown on the Odoo App Store page).

## Notes

* The Odoo user needs write access to the log file and to its folder.
* If Odoo 12 uses its built-in `logrotate` option, the module skips (that handler
  cannot follow a replaced file). Use one or the other.
* Entries are deleted for good. Keep the days high enough for your support needs.
