"""Read-only SQL views for external BI tools (Power BI, Alternative B).

The views live in a dedicated ``bi`` schema so a read-only database role can
be granted access to them without touching Odoo tables. They are rebuilt on
every module install/update. Every view keeps the real/simulated source.
"""

from odoo import api, models

LOCAL_TZ = "America/Guayaquil"


class TransportBiViews(models.AbstractModel):
    _name = "transport.bi.views"
    _description = "Vistas de solo lectura para Power BI"

    def _label(self, model, field, column):
        """SQL CASE translating a selection value into its Spanish label."""
        selection = self.env[model]._fields[field].selection
        whens = " ".join(
            "WHEN %s THEN %s" % (self._quote(key), self._quote(label))
            for key, label in selection
        )
        return f"CASE {column} {whens} ELSE {column} END"

    @staticmethod
    def _quote(value):
        return "'" + str(value).replace("'", "''") + "'"

    @staticmethod
    def _local(column):
        return f"(({column}) AT TIME ZONE 'UTC' AT TIME ZONE '{LOCAL_TZ}')"

    def _view_sql(self):
        label = self._label
        local = self._local
        return {
            "routes": f"""
                SELECT r.id AS route_id, r.code AS route_code, r.name AS route_name,
                       r.origin_name, r.destination_name,
                       {label('transport.route', 'direction', 'r.direction')} AS direction,
                       v.version_number AS current_version,
                       ROUND(v.estimated_distance_m / 1000.0, 3) AS estimated_distance_km,
                       ROUND(v.planned_duration_s / 60.0, 2) AS planned_duration_min,
                       v.stop_radius_m, v.route_corridor_m,
                       ROUND(v.lateness_tolerance_s / 60.0, 2) AS lateness_tolerance_min
                FROM transport_route r
                LEFT JOIN transport_route_version v ON v.id = r.current_version_id
                WHERE r.active
            """,
            "vehicles": f"""
                SELECT v.id AS vehicle_id, v.name AS vehicle_name,
                       v.license_plate, v.operational_name
                FROM fleet_vehicle v
                WHERE v.id IN (SELECT vehicle_id FROM transport_trip)
            """,
            "trips": f"""
                SELECT t.id AS trip_id, t.name AS trip_code,
                       t.source_type,
                       {label('transport.trip', 'source_type', 't.source_type')} AS source_label,
                       {label('transport.trip', 'state', 't.state')} AS state_label,
                       t.state,
                       t.route_id, rv.version_number AS route_version,
                       t.vehicle_id, p.name AS driver_name,
                       {local('t.scheduled_start_utc')} AS scheduled_start_local,
                       CAST({local('t.scheduled_start_utc')} AS date) AS scheduled_date,
                       EXTRACT(HOUR FROM {local('t.scheduled_start_utc')})::int AS scheduled_hour,
                       {local('t.actual_start_utc')} AS actual_start_local,
                       {local('t.actual_end_utc')} AS actual_end_local,
                       ROUND(t.scheduled_duration_s / 60.0, 2) AS scheduled_duration_min,
                       CASE WHEN t.actual_start_utc IS NOT NULL AND t.actual_end_utc IS NOT NULL
                            THEN ROUND(EXTRACT(EPOCH FROM t.actual_end_utc - t.actual_start_utc) / 60.0, 2)
                       END AS actual_duration_min,
                       ROUND(t.scheduled_distance_m / 1000.0, 3) AS scheduled_distance_km,
                       ROUND(t.actual_distance_m / 1000.0, 3) AS actual_distance_km,
                       t.simulation_batch
                FROM transport_trip t
                LEFT JOIN transport_route_version rv ON rv.id = t.route_version_id
                LEFT JOIN res_partner p ON p.id = t.driver_id
            """,
            "evaluations": f"""
                SELECT e.trip_id, e.id AS evaluation_id, e.name AS evaluation_code,
                       {local('e.evaluation_date')} AS evaluation_local,
                       e.rules_version,
                       e.integrity_status,
                       {label('transport.trip.evaluation', 'integrity_status', 'e.integrity_status')} AS integrity_label,
                       COALESCE(e.compliance_determinable, TRUE) AS compliance_determinable,
                       (e.integrity_status IN ('completed', 'incomplete')
                        AND COALESCE(e.compliance_determinable, TRUE)) AS is_compliance_evaluable,
                       e.is_compliant_gross, e.is_compliant_adjusted,
                       CASE
                           WHEN NOT (e.integrity_status IN ('completed', 'incomplete')
                                     AND COALESCE(e.compliance_determinable, TRUE)) THEN 'Indeterminado'
                           WHEN e.is_compliant_gross THEN 'Conforme'
                           WHEN e.is_compliant_adjusted THEN 'Conforme ajustado'
                           ELSE 'No conforme'
                       END AS compliance_label,
                       e.start_punctuality,
                       {label('transport.trip.evaluation', 'start_punctuality', 'e.start_punctuality')} AS start_punctuality_label,
                       e.arrival_punctuality,
                       {label('transport.trip.evaluation', 'arrival_punctuality', 'e.arrival_punctuality')} AS arrival_punctuality_label,
                       (e.start_punctuality IN ('on_time', 'early')
                        AND e.arrival_punctuality IN ('on_time', 'early')) AS is_punctual,
                       (e.start_punctuality NOT IN ('indeterminate', 'incomplete')
                        AND e.arrival_punctuality NOT IN ('indeterminate', 'incomplete')) AS is_punctuality_evaluable,
                       ROUND(e.start_delay_s / 60.0, 2) AS start_delay_min,
                       ROUND(e.arrival_delay_s / 60.0, 2) AS arrival_delay_min,
                       ROUND(GREATEST(e.arrival_delay_s, 0) / 60.0, 2) AS arrival_lateness_min,
                       e.stops_total, e.stops_on_time, e.stops_late,
                       e.stops_missed, e.stops_indeterminate,
                       e.deviation_count,
                       ROUND(e.deviation_duration_s / 60.0, 2) AS deviation_duration_min,
                       e.max_deviation_distance_m,
                       e.gps_gap_count,
                       ROUND(e.gps_gap_duration_s / 60.0, 2) AS gps_gap_duration_min,
                       e.evaluation_summary
                FROM transport_trip_evaluation e
                JOIN transport_trip t ON t.last_evaluation_id = e.id
            """,
            "stop_visits": f"""
                SELECT sv.id AS stop_visit_id, sv.trip_id, sv.sequence,
                       sv.stop_name,
                       sv.stop_type,
                       {label('transport.stop.visit', 'stop_type', 'sv.stop_type')} AS stop_type_label,
                       sv.required,
                       sv.status,
                       {label('transport.stop.visit', 'status', 'sv.status')} AS status_label,
                       ROUND(sv.delay_s / 60.0, 2) AS delay_min,
                       sv.min_distance_m, sv.radius_m
                FROM transport_stop_visit sv
            """,
            "incidents": f"""
                SELECT i.id AS incident_id, i.name AS incident_code, i.trip_id,
                       i.incident_type,
                       {label('transport.incident', 'incident_type', 'i.incident_type')} AS incident_type_label,
                       i.source,
                       {label('transport.incident', 'source', 'i.source')} AS source_label,
                       {label('transport.incident', 'severity', 'i.severity')} AS severity_label,
                       i.state,
                       {label('transport.incident', 'state', 'i.state')} AS state_label,
                       {local('COALESCE(i.timestamp_utc, i.create_date)')} AS occurred_local,
                       CAST({local('COALESCE(i.timestamp_utc, i.create_date)')} AS date) AS occurred_date
                FROM transport_incident i
            """,
        }

    @api.model
    def init(self):
        cr = self.env.cr
        cr.execute("CREATE SCHEMA IF NOT EXISTS bi")
        for name, body in self._view_sql().items():
            # DROP keeps column changes safe; grants are restored by the
            # schema default privileges set in scripts/create_bi_user.sh.
            cr.execute("DROP VIEW IF EXISTS bi.%s CASCADE" % name)
            cr.execute("CREATE VIEW bi.%s AS %s" % (name, body))
