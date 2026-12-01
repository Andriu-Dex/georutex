"""Trip evaluation orchestration service for GeoRutex (Phase 4).

Coordinates extraction of frozen parameters, GPS positions, checkpoints,
calls pure mathematical domain functions, and idempotently persists:
- Departure and arrival inference (RF-20).
- Stop visits punctuality and min distance (RF-22, RF-23).
- Corridor deviations (RF-24).
- Telemetry gaps (RF-25).
- Audit evaluation record (RF-26, RF-30).
- Non-duplicating automatic incident generation (RF-27, RF-28, RF-29).
"""

import json
import logging
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo
from odoo import api, fields, models
from ..domain.evaluation import (
    calculate_travelled_distance,
    detect_gps_gaps,
    detect_route_deviations,
    evaluate_stop_visits,
    evaluate_trip_actual_times,
    evaluate_trip_compliance,
)

from ..domain.geo import is_valid_coordinate, polyline_progress_percent


LOCAL_TZ = ZoneInfo("America/Guayaquil")


def _local_time(value):
    if not value:
        return ""
    return value.replace(tzinfo=timezone.utc).astimezone(LOCAL_TZ).strftime("%H:%M:%S")


_logger = logging.getLogger(__name__)


class TransportTripEvaluationService(models.AbstractModel):
    """Orchestration service for automated trip evaluation."""

    _name = "transport.trip.evaluation.service"
    _description = "Servicio de Evaluación de Recorridos"

    @api.model
    def evaluate_trip(self, trip):
        """Execute full evaluation on a trip record idempotently.

        :param trip: `transport.trip` record.
        :return: `transport.trip.evaluation` record.
        """
        trip.ensure_one()
        _logger.info(
            "Iniciando evaluación para recorrido %s (ID %s)",
            trip.name,
            trip.id,
        )

        # 1. Parse frozen parameters snapshot or fallback to route version
        params = self._get_evaluation_parameters(trip)

        positions = self._get_positions(trip)
        stops = self._get_stops(trip, params)
        origin_stop = next((stop for stop in stops if stop["stop_type"] == "origin"), None)
        destination_stop = next(
            (stop for stop in reversed(stops) if stop["stop_type"] == "destination"), None,
        )

        # 4. Extract reference polyline coordinates
        polyline_coords = self._get_polyline_coordinates(trip)

        # 5. Call pure domain functions
        # 5.1 Determine actual start and end times (RF-20)
        times_eval = evaluate_trip_actual_times(
            positions=positions,
            origin_stop=origin_stop,
            destination_stop=destination_stop,
            default_radius_m=params.get("stop_radius_m", 30.0),
            accuracy_max_m=params.get("geo_accuracy_max_m", 100.0),
        )
        # Keep the exact fixes that triggered an automatic lifecycle transition.
        if trip.actual_start_evidence == "gps_geofence":
            times_eval.update(
                actual_start_utc=trip.actual_start_utc, start_evidence="gps_geofence",
            )
        if trip.actual_end_evidence == "gps_geofence":
            times_eval.update(
                actual_end_utc=trip.actual_end_utc, end_evidence="gps_geofence",
            )

        trip_write_vals = {}
        if times_eval["actual_start_utc"]:
            trip_write_vals["actual_start_utc"] = times_eval[
                "actual_start_utc"
            ]
        if times_eval["actual_end_utc"]:
            trip_write_vals["actual_end_utc"] = times_eval["actual_end_utc"]
        if times_eval["first_gps_fix_utc"] and not trip.first_gps_fix_utc:
            trip_write_vals["first_gps_fix_utc"] = times_eval[
                "first_gps_fix_utc"
            ]
        trip_write_vals["actual_start_evidence"] = times_eval["start_evidence"]
        trip_write_vals["actual_end_evidence"] = times_eval["end_evidence"]
        travelled_m = calculate_travelled_distance(
            positions,
            times_eval["actual_start_utc"],
            times_eval["actual_end_utc"],
            params.get("geo_accuracy_max_m", 100.0),
        )
        trip_write_vals["actual_distance_m"] = round(travelled_m, 2) if travelled_m else 0.0
        trip.write(trip_write_vals)

        # 5.2 Evaluate stop visits (RF-22, RF-23)
        stops_eval = self._evaluate_stops(stops, positions, params)

        # Update transport.stop.visit records
        for s_res in stops_eval:
            sv_rec = trip.stop_visit_ids.browse(s_res["stop_id"])
            if sv_rec:
                sv_vals = {
                    "status": s_res["status"],
                    "delay_s": s_res["delay_s"],
                    "min_distance_m": s_res.get("min_distance_m") or 0.0,
                    "notes": s_res.get("evidence_note") or "",
                }
                if s_res.get("first_arrival_utc"):
                    sv_vals["first_arrival_utc"] = s_res["first_arrival_utc"]
                sv_rec.write(sv_vals)

        # 5.3 Detect route deviations (RF-24)
        deviations = self._detect_deviations(positions, polyline_coords, params)

        # 5.4 Detect GPS gaps (RF-25)
        gaps = detect_gps_gaps(
            positions=positions,
            gap_threshold_s=params.get("gps_gap_threshold_s", 180),
        )

        # 5.5 Aggregate compliance evaluation (RF-26)
        trip_info = {
            "scheduled_start_utc": trip.scheduled_start_utc,
            "scheduled_end_utc": trip.scheduled_end_utc,
            "actual_start_utc": trip.actual_start_utc,
            "actual_end_utc": trip.actual_end_utc,
            "position_count": len(positions),
            "state": trip.state,
        }
        compliance = evaluate_trip_compliance(
            trip_info=trip_info,
            stops_eval=stops_eval,
            deviations=deviations,
            gaps=gaps,
            parameter_snapshot=params,
        )

        # 6. Idempotently generate and link incidents (RF-27, RF-28, RF-30)
        self._sync_automatic_incidents(
            trip=trip,
            compliance=compliance,
            stops_eval=stops_eval,
            deviations=deviations,
            gaps=gaps,
        )

        # 7. Check if justified incidents cover non-compliance (RF-29)
        is_compliant_adjusted = compliance["is_compliant_gross"]
        if (
            not is_compliant_adjusted
            and compliance["integrity_status"] != "insufficient_data"
        ):
            # Check if all unexcused issues have approved justifications
            all_incidents = trip.incident_ids
            unjustified = all_incidents.filtered(
                lambda i: i.state not in ("justified",)
            )
            if not unjustified and all_incidents:
                is_compliant_adjusted = True

        # 8. Create or update evaluation audit record (RF-26, RF-30)
        evaluation = self._persist_evaluation_record(
            trip=trip,
            params=params,
            compliance=compliance,
            is_compliant_adjusted=is_compliant_adjusted,
            incidents=trip.incident_ids,
        )

        # 9. Update trip state and evaluation status
        trip_status_vals = {}
        if compliance["integrity_status"] == "insufficient_data":
            trip_status_vals["evaluation_status"] = "indeterminate"
            if trip.state in ("scheduled", "in_progress", "draft"):
                trip_status_vals["state"] = "insufficient_data"
        elif is_compliant_adjusted:
            trip_status_vals["evaluation_status"] = "compliant"
            if trip.state == "in_progress" and trip.actual_end_utc:
                trip_status_vals["state"] = "completed"
        else:
            trip_status_vals["evaluation_status"] = "non_compliant"
            if trip.state == "in_progress" and not trip.actual_end_utc:
                trip_status_vals["state"] = "incomplete"
            elif trip.state == "in_progress" and trip.actual_end_utc:
                trip_status_vals["state"] = "completed"

        trip.write(trip_status_vals)

        return evaluation

    def _get_positions(self, trip, positions_raw=None):
        if positions_raw is None:
            positions_raw = trip.position_ids.sorted(key=lambda p: (p.fix_time, p.id))
        positions = []
        for p in positions_raw:
            positions.append({
                "latitude": p.latitude,
                "longitude": p.longitude,
                "speed": p.speed or 0.0,
                "altitude": p.altitude or 0.0,
                "accuracy": p.accuracy,
                "fix_time": p.fix_time,
                "is_valid": p.is_valid,
            })

        return positions

    def _get_stops(self, trip, params):
        stops = []
        # Use stop visits attached to trip, sorted by sequence
        for sv in trip.stop_visit_ids.sorted("sequence"):
            route_stop_id = sv.route_stop_id.id if sv.route_stop_id else False
            s_dict = {
                "id": sv.id,
                "route_stop_id": route_stop_id,
                "sequence": sv.sequence,
                "name": sv.stop_name,
                "stop_type": sv.stop_type,
                "required": sv.required,
                "latitude": sv.latitude,
                "longitude": sv.longitude,
                "radius_m": sv.radius_m or params.get("stop_radius_m", 30.0),
                "scheduled_at_utc": sv.scheduled_at_utc,
            }
            stops.append(s_dict)
        return stops

    def _evaluate_stops(self, stops, positions, params):
        return evaluate_stop_visits(
            stops=stops,
            positions=positions,
            default_stop_radius_m=params.get("stop_radius_m", 30.0),
            default_lateness_tolerance_s=params.get(
                "lateness_tolerance_s", 300
            ),
            accuracy_max_m=params.get("geo_accuracy_max_m", 100.0),
            gap_threshold_s=params.get("gps_gap_threshold_s", 180),
        )

    def _detect_deviations(self, positions, polyline_coords, params):
        return detect_route_deviations(
            positions=positions,
            polyline_coords=polyline_coords,
            corridor_m=params.get("route_corridor_m", 40.0),
            min_consecutive_points=params.get(
                "minimum_consecutive_deviation_points", 2
            ),
            min_duration_s=params.get("minimum_deviation_duration_s", 10),
            accuracy_max_m=params.get("geo_accuracy_max_m", 100.0),
        )

    def _build_live_timeline(self, trip, positions, polyline, params, deviations):
        events = []

        def add_event(kind, time, title, detail, status, planned=None):
            event = {
                "kind": kind,
                "time_local": _local_time(time),
                "title": title,
                "detail": detail,
                "status": status,
            }
            if planned:
                event["planned_local"] = _local_time(planned)
            events.append((time or planned, event))

        if trip.scheduled_start_utc:
            add_event(
                "scheduled", trip.scheduled_start_utc,
                "Salida programada", "", "info", trip.scheduled_start_utc,
            )
        if trip.actual_start_utc and trip.state != "scheduled":
            evidence_labels = dict(trip._fields["actual_start_evidence"].selection)
            add_event(
                "started", trip.actual_start_utc, "Inicio del recorrido",
                evidence_labels.get(trip.actual_start_evidence, ""), "ok",
                trip.scheduled_start_utc,
            )

        stops = self._get_stops(trip, params)
        planned_only = trip.state in ("draft", "scheduled") or (
            trip.state == "cancelled" and not trip.actual_start_utc
        )
        stop_results = self._evaluate_stops(stops, positions, params) if not planned_only else []
        accuracy_limit = params.get("geo_accuracy_max_m", 100.0)
        latest_valid = next((
            point for point in reversed(positions)
            if point["is_valid"]
            and (point["accuracy"] or 0.0) <= accuracy_limit
            and is_valid_coordinate(point["latitude"], point["longitude"])
        ), None)
        tolerance = timedelta(seconds=2 * params.get("lateness_tolerance_s", 300))
        reached = 0
        for index, stop in enumerate(stops):
            result = stop_results[index] if stop_results else {}
            arrival = result.get("first_arrival_utc")
            planned = stop["scheduled_at_utc"]
            status = result.get("status", "pending")
            if trip.state == "in_progress" and not arrival and (
                not latest_valid or not planned or latest_valid["fix_time"] < planned + tolerance
            ):
                status = "pending"
            reached += status in ("on_time", "late")
            labels = {
                "on_time": ("ok", "Llegada a tiempo"),
                "late": ("warning", f"Llegada con {result.get('delay_s', 0) / 60:.1f} min de retraso"),
                "missed": ("danger", "Parada omitida"),
                "pending": ("pending", "Pendiente"),
                "indeterminate": ("warning", "Evidencia GPS insuficiente"),
            }
            color, detail = labels[status]
            add_event("stop", arrival, stop["name"], detail, color, planned)

        if not planned_only:
            for episode in deviations:
                add_event(
                    "deviation", episode["start_time"], "Desvío de ruta",
                    f"{episode['duration_s']} s · Distancia máxima: {episode['max_distance_m']:.1f} m",
                    "danger",
                )
            for gap in detect_gps_gaps(positions, params.get("gps_gap_threshold_s", 180)):
                add_event(
                    "gps_gap", gap["start_time"], "Pérdida de señal GPS",
                    f"{gap['duration_s']} s sin posiciones", "warning",
                )
            if trip.actual_end_utc:
                add_event(
                    "finished", trip.actual_end_utc, "Fin del recorrido",
                    "", "ok", trip.scheduled_end_utc,
                )
            evaluation = trip.evaluation_ids.sorted(
                key=lambda item: (item.evaluation_date, item.id), reverse=True,
            )[:1]
            if evaluation:
                # Same wording as the evaluation record: Conforme / No conforme / Indeterminado.
                detail = evaluation.evaluation_summary or ""
                if (
                    evaluation.integrity_status == "insufficient_data"
                    or not evaluation.compliance_determinable
                ):
                    status = "info"
                elif evaluation.is_compliant_gross:
                    status = "ok"
                elif evaluation.is_compliant_adjusted:
                    status = "warning"
                    detail += " · Conforme ajustado por justificaciones aprobadas."
                else:
                    status = "danger"
                add_event(
                    "evaluated", evaluation.evaluation_date, "Evaluación del recorrido",
                    detail, status,
                )

        route_percent = 0 if planned_only else None
        off_route = False
        if positions and not planned_only:
            latest = positions[-1]
            if latest_valid and len(polyline) >= 2:
                route_percent = round(polyline_progress_percent(
                    latest_valid["latitude"], latest_valid["longitude"], polyline,
                ))
            off_route = bool(detect_route_deviations(
                [latest], polyline, corridor_m=params.get("route_corridor_m", 40.0),
                min_consecutive_points=1, min_duration_s=0, accuracy_max_m=accuracy_limit,
            ))

        def event_order(item):
            time, event = item
            if event["status"] == "pending":
                return (2, None)
            return (1, None) if not time else (0, time)

        return {
            "state": trip.state,
            "source_type": trip.source_type,
            "events": [event for _, event in sorted(events, key=event_order)],
            "progress": {
                "stops_reached": reached,
                "stops_total": len(stops),
                "route_percent": route_percent,
                "off_route": off_route,
            },
        }

    def _notify_live_deviations(self, trip, new_fixes):
        params = self._get_evaluation_parameters(trip)
        polyline = self._get_polyline_coordinates(trip)
        positions = self._get_positions(trip)
        candidates = [
            episode for episode in self._detect_deviations(positions, polyline, params)
            if any(episode["start_time"] <= fix <= episode["end_time"] for fix in new_fixes)
        ]
        if not candidates:
            return
        # A batch can include both confirmation and re-entry into the corridor.
        # Compare with the pre-batch trace to detect episodes confirmed in this batch.
        previous_starts = {
            episode["start_time"] for episode in self._detect_deviations(
                [point for point in positions if point["fix_time"] not in new_fixes],
                polyline, params,
            )
        }
        notifications = self.env["transport.notification"].sudo()
        managers = self.env.ref("uta_transport_monitor.group_transport_manager").sudo().users
        driver = trip.sudo().driver_user_id
        if not driver and trip.driver_id:
            driver = self.env["res.users"].sudo().search([
                ("partner_id", "=", trip.driver_id.id),
                ("groups_id", "in", [self.env.ref("uta_transport_monitor.group_transport_driver").id]),
            ])
        recipients = managers | driver
        suffix = " (simulado)" if trip.source_type == "simulated" else ""
        for episode in candidates:
            start = episode["start_time"]
            if start in previous_starts:
                continue
            key = f"live_deviation:{trip.id}:{start.isoformat()}"
            # The shared notification helper also allows repeating read alerts.
            already_notified = notifications.search([("dedup_key", "=", key)])
            notifications.notify_users(
                users=recipients - already_notified.user_id,
                title=f"Desvío detectado en {trip.name}{suffix}",
                message=f"Inicio: {_local_time(start)} · Distancia máxima: {episode['max_distance_m']:.1f} m",
                severity="danger",
                res_model=trip._name,
                res_id=trip.id,
                dedup_key=key,
            )

    @api.model
    def _get_evaluation_parameters(self, trip):
        """Extract evaluation snapshot or build from route version."""
        if trip.parameter_snapshot_json:
            try:
                return json.loads(trip.parameter_snapshot_json)
            except Exception as e:
                _logger.warning("Error parsing parameter_snapshot_json: %s", e)

        ver = trip.route_version_id
        return {
            "route_version_id": ver.id,
            "version_number": ver.version_number,
            "route_code": ver.route_id.code,
            "stop_radius_m": ver.stop_radius_m or 30.0,
            "route_corridor_m": ver.route_corridor_m or 40.0,
            "lateness_tolerance_s": ver.lateness_tolerance_s or 300,
            "gps_gap_threshold_s": ver.gps_gap_threshold_s or 180,
            "minimum_consecutive_deviation_points": (
                ver.minimum_consecutive_deviation_points or 2
            ),
            "minimum_deviation_duration_s": (
                ver.minimum_deviation_duration_s or 10
            ),
            "geo_accuracy_max_m": ver.geo_accuracy_max_m or 100.0,
        }

    @api.model
    def _get_polyline_coordinates(self, trip):
        """Extract polyline coordinate list [[lon, lat], ...] from version."""
        ref_polyline = []
        if trip.route_version_id and trip.route_version_id.reference_polyline:
            try:
                data = json.loads(trip.route_version_id.reference_polyline)
                raw_coords = (
                    data.get("coordinates")
                    if isinstance(data, dict)
                    and data.get("type") == "LineString"
                    else data
                )
                if isinstance(raw_coords, list):
                    for pt in raw_coords:
                        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                            # Preserve GeoJSON order [lon, lat]
                            ref_polyline.append([float(pt[0]), float(pt[1])])
            except Exception as e:
                _logger.warning("Error parsing reference_polyline: %s", e)
        return ref_polyline

    @api.model
    def _sync_automatic_incidents(
        self, trip, compliance, stops_eval, deviations, gaps
    ):
        """Idempotently create automatic incidents without duplicates."""
        incident_model = self.env["transport.incident"]
        # Re-evaluation (e.g. after late GPS history arrives) must not keep
        # findings of the previous run; untouched ones are regenerated below,
        # while justified/reviewed incidents are preserved as the original event.
        incident_model.search([
            ("trip_id", "=", trip.id),
            ("source", "=", "automatic"),
            ("state", "=", "pending"),
            ("justification_submitted_at", "=", False),
        ]).unlink()
        existing_incidents = incident_model.search([
            ("trip_id", "=", trip.id),
            ("source", "=", "automatic"),
        ])

        # 1. Start Delay incident
        if compliance.get("start_punctuality") == "late":
            existing = existing_incidents.filtered(
                lambda i: i.incident_type == "delay_start"
            )
            if not existing:
                incident_model.create({
                    "trip_id": trip.id,
                    "incident_type": "delay_start",
                    "source": "automatic",
                    "severity": "medium",
                    "timestamp_utc": (
                        trip.actual_start_utc or trip.scheduled_start_utc
                    ),
                    "rule_applied": "Retraso en salida",
                    "description": (
                        f"Salida tardía de origen con retraso de "
                        f"{compliance.get('start_delay_s')}s."
                    ),
                })

        # 2. Arrival Delay incident
        if compliance.get("arrival_punctuality") == "late":
            existing = existing_incidents.filtered(
                lambda i: i.incident_type == "delay_arrival"
            )
            if not existing:
                incident_model.create({
                    "trip_id": trip.id,
                    "incident_type": "delay_arrival",
                    "source": "automatic",
                    "severity": "medium",
                    "timestamp_utc": (
                        trip.actual_end_utc or trip.scheduled_end_utc
                    ),
                    "rule_applied": "Retraso en llegada",
                    "description": (
                        f"Llegada tardía a destino con retraso de "
                        f"{compliance.get('arrival_delay_s')}s."
                    ),
                })

        # 3. Checkpoint delays and missed stops
        for s in stops_eval:
            sv_rec = trip.stop_visit_ids.browse(s["stop_id"])
            route_stop = sv_rec.route_stop_id if sv_rec else False

            if s["status"] == "missed" and s.get("required"):
                existing = existing_incidents.filtered(
                    lambda i: (
                        i.incident_type == "stop_missed"
                        and i.stop_id == route_stop
                    )
                )
                if not existing:
                    incident_model.create({
                        "trip_id": trip.id,
                        "incident_type": "stop_missed",
                        "source": "automatic",
                        "severity": "high",
                        "stop_id": route_stop.id if route_stop else False,
                        "timestamp_utc": (
                            s.get("scheduled_at_utc")
                            or trip.scheduled_start_utc
                        ),
                        "latitude": s.get("latitude", 0.0),
                        "longitude": s.get("longitude", 0.0),
                        "rule_applied": "Parada omitida",
                        "description": (
                            f"Parada obligatoria '{s['stop_name']}' omitida. "
                            f"Distancia mín: {s.get('min_distance_m')}m."
                        ),
                    })

            elif s["status"] == "late":
                existing = existing_incidents.filtered(
                    lambda i: (
                        i.incident_type == "delay_checkpoint"
                        and i.stop_id == route_stop
                    )
                )
                if not existing:
                    incident_model.create({
                        "trip_id": trip.id,
                        "incident_type": "delay_checkpoint",
                        "source": "automatic",
                        "severity": "low",
                        "stop_id": route_stop.id if route_stop else False,
                        "timestamp_utc": (
                            s.get("first_arrival_utc")
                            or trip.scheduled_start_utc
                        ),
                        "latitude": s.get("latitude", 0.0),
                        "longitude": s.get("longitude", 0.0),
                        "rule_applied": "Retraso en control",
                        "description": (
                            f"Retraso de {s['delay_s']}s en punto de control "
                            f"'{s['stop_name']}'."
                        ),
                    })

        # 4. Route deviations
        for dev in deviations:
            t_start = dev["start_time"]
            matched = False
            dev_incidents = existing_incidents.filtered(
                lambda i: i.incident_type == "route_deviation"
            )
            for ex in dev_incidents:
                if abs((ex.timestamp_utc - t_start).total_seconds()) <= 60:
                    matched = True
                    break

            if not matched:
                dur = dev["duration_s"]
                pts = dev["point_count"]
                max_d = dev["max_distance_m"]
                incident_model.create({
                    "trip_id": trip.id,
                    "incident_type": "route_deviation",
                    "source": "automatic",
                    "severity": "high",
                    "timestamp_utc": t_start,
                    "latitude": dev["start_latitude"],
                    "longitude": dev["start_longitude"],
                    "rule_applied": "Desvío del corredor de ruta",
                    "description": (
                        f"Desvío de corredor por {dur}s ({pts} puntos). "
                        f"Distancia máxima observada: {max_d}m."
                    ),
                    "evidence_data": json.dumps(dev, default=str),
                })

        # 5. GPS Gaps
        for gap in gaps:
            t_start = gap["start_time"]
            matched = False
            gap_incidents = existing_incidents.filtered(
                lambda i: i.incident_type == "gps_loss"
            )
            for ex in gap_incidents:
                if abs((ex.timestamp_utc - t_start).total_seconds()) <= 60:
                    matched = True
                    break

            if not matched:
                thresh = trip.gps_gap_threshold_s or 180
                incident_model.create({
                    "trip_id": trip.id,
                    "incident_type": "gps_loss",
                    "source": "automatic",
                    "severity": "medium",
                    "timestamp_utc": t_start,
                    "latitude": gap["gap_latitude"],
                    "longitude": gap["gap_longitude"],
                    "rule_applied": "Pérdida prolongada de señal GPS",
                    "description": (
                        f"Interrupción de telemetría por {gap['duration_s']}s "
                        f"(umbral permitido: {thresh}s)."
                    ),
                    "evidence_data": json.dumps(gap, default=str),
                })

        return incident_model.search([("trip_id", "=", trip.id)])

    @api.model
    def _persist_evaluation_record(
        self, trip, params, compliance, is_compliant_adjusted, incidents
    ):
        """Persist immutable trip evaluation audit record."""
        eval_model = self.env["transport.trip.evaluation"]

        eval_vals = {
            "trip_id": trip.id,
            "evaluation_date": fields.Datetime.now(),
            "rules_version": "v1.0.0-phase4",
            "parameter_snapshot_json": json.dumps(params, indent=2),
            "integrity_status": compliance["integrity_status"],
            "is_compliant_gross": compliance["is_compliant_gross"],
            "is_compliant_adjusted": is_compliant_adjusted,
            "start_punctuality": compliance["start_punctuality"],
            "start_delay_s": compliance["start_delay_s"],
            "arrival_punctuality": compliance["arrival_punctuality"],
            "arrival_delay_s": compliance["arrival_delay_s"],
            "stops_total": compliance["stops_total"],
            "stops_on_time": compliance["stops_on_time"],
            "stops_late": compliance["stops_late"],
            "stops_missed": compliance["stops_missed"],
            "stops_indeterminate": compliance["stops_indeterminate"],
            "compliance_determinable": compliance["compliance_determinable"],
            "deviation_count": compliance["deviation_count"],
            "deviation_duration_s": compliance["deviation_duration_s"],
            "max_deviation_distance_m": compliance["max_deviation_distance_m"],
            "gps_gap_count": compliance["gps_gap_count"],
            "gps_gap_duration_s": compliance["gps_gap_duration_s"],
            "evaluation_summary": compliance["evaluation_summary"],
            "incident_ids": [(6, 0, incidents.ids)],
        }

        return eval_model.create(eval_vals)
