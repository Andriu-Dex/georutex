"""Transient wizard for fast and user-friendly incident justifications."""

from odoo import fields, models
from odoo.exceptions import UserError


class TransportIncidentJustifyWizard(models.TransientModel):
    """Wizard to allow drivers and operators to submit incident justifications quickly."""

    _name = "transport.incident.justify.wizard"
    _description = "Asistente de Justificación Rápida de Incidencias"

    incident_id = fields.Many2one(
        comodel_name="transport.incident",
        string="Incidencia",
        required=True,
        readonly=True,
    )
    trip_id = fields.Many2one(
        comodel_name="transport.trip",
        string="Recorrido",
        related="incident_id.trip_id",
        readonly=True,
    )
    incident_type = fields.Selection(
        string="Tipo de incidencia",
        related="incident_id.incident_type",
        readonly=True,
    )
    justification_category = fields.Selection(
        selection=[
            ("congestion", "Congestión vehicular severa / tráfico"),
            ("road_block", "Cierre o bloqueo de vía por obras"),
            ("mechanical", "Avería o problema mecánico / eléctrico"),
            ("emergency", "Emergencia médica o asistencia a pasajero"),
            ("weather", "Condiciones climáticas adversas"),
            ("other", "Otra eventualidad justificada"),
        ],
        string="Motivo principal",
        required=True,
        default="congestion",
    )
    justification_notes = fields.Text(
        string="Explicación / detalle operativo",
        required=True,
        help="Detalle los hechos ocurridos para revisión del gestor de transporte.",
    )

    def _format_justification(self, category, notes):
        labels = dict(self._fields["justification_category"]._description_selection(self.env))
        if not isinstance(category, str) or category not in labels:
            raise UserError("Selecciona un motivo válido.")
        if notes is not None and notes is not False and not isinstance(notes, str):
            raise UserError("Ingresa una explicación válida.")
        notes = (notes or "").strip()
        if category == "other" and not notes:
            raise UserError("Describe lo ocurrido al elegir otra eventualidad.")
        return f"[{labels[category]}] {notes}".rstrip()

    def action_confirm_justification(self):
        """Save notes and submit justification on the incident record."""
        self.ensure_one()
        incident = self.incident_id
        if incident.state in ("justified", "rejected"):
            raise UserError(
                "No se puede justificar una incidencia que ya ha sido resuelta (Aprobada o Rechazada)."
            )

        incident.write({
            "justification_notes": self._format_justification(
                self.justification_category, self.justification_notes
            ),
            "justification_submitted_by": self.env.user.id,
            "justification_submitted_at": fields.Datetime.now(),
            "state": "pending",
        })
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Justificación Enviada",
                "message": (
                    f"El descargo para la incidencia '{incident.name}' fue "
                    "registrado correctamente y queda pendiente de revisión."
                ),
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.act_window_close"},
            },
        }
