from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    cron = env.ref("uta_transport_monitor.ir_cron_sync_traccar_positions")
    cron.interval_number = 1
