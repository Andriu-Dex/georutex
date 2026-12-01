"""Manager entry points for the live demonstration."""

from odoo import api, fields, models
from odoo.exceptions import AccessError

from ..domain.simulation import (
    SCENARIO_DEVIATION, SCENARIO_LATE, SCENARIO_MISSED_STOP, SCENARIO_ON_TIME,
)


class TransportDemoWizard(models.TransientModel):
    _name = "transport.demo.wizard"
    _description = "Demostración en vivo"

    _vehicle_domain = [("active", "=", True), ("traccar_unique_id", "!=", False)]
    _route_domain = [
        ("current_version_id.state", "=", "approved"),
        ("current_version_id.demo_base_version_id", "=", False),
    ]

    @api.model
    def _default_vehicle(self):
        service = self.env["transport.trip.simulation.service"]
        positions = self.env["transport.vehicle.position"].sudo()
        for vehicle in self.env["fleet.vehicle"].search(self._vehicle_domain, order="id"):
            if not positions.search_count([
                ("vehicle_id", "=", vehicle.id),
            ] + service._recent_real_gps_domain()):
                return vehicle
        return False

    vehicle_id = fields.Many2one(
        "fleet.vehicle", string="Vehículo", domain=_vehicle_domain,
        default=_default_vehicle,
    )
    base_route_id = fields.Many2one(
        "transport.route", string="Ruta base", domain=_route_domain,
        default=lambda self: self.env["transport.route"].search(self._route_domain, limit=1),
    )
    scenario = fields.Selection([
        (SCENARIO_ON_TIME, "Recorrido puntual"),
        (SCENARIO_DEVIATION, "Con desvío de ruta"),
        (SCENARIO_MISSED_STOP, "Con parada omitida"),
        (SCENARIO_LATE, "Con retraso"),
    ], string="Escenario", default=SCENARIO_ON_TIME, required=True)
    length_km = fields.Float(string="Longitud (km)", default=2.0, required=True, digits=(4, 2))

    def _check_manager(self):
        if not self.env.user.has_group("uta_transport_monitor.group_transport_manager"):
            raise AccessError("Solo los administradores de transporte pueden gestionar demostraciones.")

    def action_start_demo(self):
        self._check_manager()
        self.ensure_one()
        self.check_access_rule("write")
        trip = self.env["transport.trip.simulation.service"]._start_demo(
            self.vehicle_id, self.base_route_id, self.length_km, self.scenario,
        )
        return {
            "type": "ir.actions.act_window",
            "name": "Recorrido simulado",
            "res_model": "transport.trip",
            "res_id": trip.id,
            "views": [(False, "form")],
            "target": "current",
        }

    def action_cleanup_demo(self):
        self._check_manager()
        self.ensure_one()
        self.check_access_rule("write")
        count = self.env["transport.trip.simulation.service"]._cleanup_demo()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Limpieza de demostraciones",
                "message": f"Recorridos de demostración eliminados: {count}.",
                "type": "success",
            },
        }
