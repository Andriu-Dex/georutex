"""Trip evaluation record model for GeoRutex (Phase 4).

Complies with RF-26 and RF-30:
- Immutable snapshot of parameters and rules version at evaluation time.
- Preserves both gross compliance (brutto) and adjusted compliance (netto).
- Stores checkpoint metrics, deviations, telemetry loss, and punctuality.
- Idempotent execution and auditable traceability.
"""

from odoo import api, fields, models


class TransportTripEvaluation(models.Model):
    """Audit and evaluation record for a completed or evaluated trip."""

    _name = "transport.trip.evaluation"
    _description = "Evaluación de Cumplimiento de Recorrido"
    _order = "evaluation_date desc, id desc"

    name = fields.Char(
        string="Código de evaluación",
        required=True,
        copy=False,
        readonly=True,
        index=True,
        default=lambda self: self._default_name(),
    )
    trip_id = fields.Many2one(
        comodel_name="transport.trip",
        string="Recorrido evaluado",
        required=True,
        ondelete="cascade",
        index=True,
    )
    vehicle_id = fields.Many2one(
        comodel_name="fleet.vehicle",
        string="Vehículo",
        related="trip_id.vehicle_id",
        store=True,
        readonly=True,
    )
    route_id = fields.Many2one(
        comodel_name="transport.route",
        string="Ruta",
        related="trip_id.route_id",
        store=True,
        readonly=True,
    )
    route_version_id = fields.Many2one(
        comodel_name="transport.route.version",
        string="Versión de ruta",
        related="trip_id.route_version_id",
        store=True,
        readonly=True,
    )
    driver_id = fields.Many2one(
        comodel_name="res.partner",
        string="Conductor",
        related="trip_id.driver_id",
        store=True,
        readonly=True,
    )
    evaluation_date = fields.Datetime(
        string="Fecha de evaluación",
        required=True,
        default=fields.Datetime.now,
        index=True,
    )
    evaluator_user_id = fields.Many2one(
        comodel_name="res.users",
        string="Evaluador / usuario",
        default=lambda self: self.env.user,
        readonly=True,
    )
    rules_version = fields.Char(
        string="Versión de reglas",
        default="v1.0.0-phase4",
        required=True,
        readonly=True,
    )
    parameter_snapshot_json = fields.Text(
        string="Parámetros aplicados en la evaluación",
        readonly=True,
    )

    # Compliance verdicts (RF-26, RF-31)
    integrity_status = fields.Selection(
        selection=[
            ("completed", "Completado"),
            ("incomplete", "Incompleto"),
            ("insufficient_data", "Datos insuficientes"),
        ],
        string="Estado de integridad",
        required=True,
        default="insufficient_data",
        index=True,
    )
    is_compliant_gross = fields.Boolean(
        string="Conforme bruto (sin justificaciones)",
        readonly=True,
        help="Evaluación matemática estricta antes de justificaciones.",
    )
    compliance_determinable = fields.Boolean(
        string="Cumplimiento determinable",
        default=True,
        readonly=True,
        help="Falso cuando un control obligatorio no tiene evidencia GPS: "
        "el recorrido se excluye del cumplimiento (MT-01) como indeterminado.",
    )
    is_compliant_adjusted = fields.Boolean(
        string="Conforme ajustado (con justificaciones)",
        readonly=True,
        help="Evaluación considerando justificaciones operacionales.",
    )

    # Operational metrics
    start_punctuality = fields.Selection(
        selection=[
            ("early", "Anticipado"),
            ("on_time", "Puntual"),
            ("late", "Tardío"),
            ("indeterminate", "Indeterminado"),
        ],
        string="Puntualidad en salida",
        default="indeterminate",
    )
    start_delay_s = fields.Integer(
        string="Diferencia salida (s)",
        help="Diferencia en segundos respecto a la salida programada.",
    )
    arrival_punctuality = fields.Selection(
        selection=[
            ("early", "Anticipado"),
            ("on_time", "Puntual"),
            ("late", "Tardío"),
            ("incomplete", "Incompleto"),
            ("indeterminate", "Indeterminado"),
        ],
        string="Puntualidad en llegada",
        default="indeterminate",
    )
    arrival_delay_s = fields.Integer(
        string="Diferencia llegada (s)",
        help="Diferencia en segundos respecto a la llegada programada.",
    )

    # Checkpoint counts
    stops_total = fields.Integer(string="Total paradas / controles")
    stops_on_time = fields.Integer(string="Paradas puntuales")
    stops_late = fields.Integer(string="Paradas con retraso")
    stops_missed = fields.Integer(string="Paradas omitidas")
    stops_indeterminate = fields.Integer(string="Paradas indeterminadas")

    # Spatial and telemetry counts
    deviation_count = fields.Integer(string="Nº Desvíos confirmados")
    deviation_duration_s = fields.Integer(string="Duración total desvíos (s)")
    max_deviation_distance_m = fields.Float(
        string="Distancia máxima de desvío (m)",
        digits=(8, 2),
    )
    gps_gap_count = fields.Integer(string="Pérdidas de señal GPS")
    gps_gap_duration_s = fields.Integer(string="Tiempo total sin señal GPS (s)")

    evaluation_summary = fields.Text(
        string="Dictamen y detalle de evaluación",
    )

    # Incidents relation
    incident_ids = fields.Many2many(
        comodel_name="transport.incident",
        relation="transport_trip_evaluation_incident_rel",
        column1="evaluation_id",
        column2="incident_id",
        string="Incidencias asociadas",
    )

    @api.model
    def _default_name(self):
        return (
            self.env["ir.sequence"].next_by_code("transport.trip.evaluation")
            or "EVAL-NUEVO"
        )

    def compute_adjusted_compliance(self):
        """Recompute adjusted compliance based on approved justifications."""
        for ev in self:
            if ev.is_compliant_gross:
                ev.write({"is_compliant_adjusted": True})
                if ev.trip_id:
                    ev.trip_id.write({"evaluation_status": "compliant"})
                continue

            if ev.integrity_status == "insufficient_data":
                ev.write({"is_compliant_adjusted": False})
                if ev.trip_id:
                    ev.trip_id.write({"evaluation_status": "indeterminate"})
                continue

            # Check unexcused causes
            # Non-compliant automatic incidents
            unjustified_incidents = ev.incident_ids.filtered(
                lambda inc: inc.state not in ("justified",)
            )

            if unjustified_incidents:
                ev.write({"is_compliant_adjusted": False})
                if ev.trip_id:
                    ev.trip_id.write({"evaluation_status": "non_compliant"})
            else:
                # All non-compliance incidents were approved as justified
                ev.write({"is_compliant_adjusted": True})
                if ev.trip_id:
                    ev.trip_id.write({"evaluation_status": "compliant"})
