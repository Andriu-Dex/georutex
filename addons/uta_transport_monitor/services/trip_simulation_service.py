"""Generate labelled simulated trips that run through the real GPS pipeline.

Trips are created against existing vehicles, approved routes and driver users,
their synthetic positions are ingested with the same code path as Traccar data
(``transport.gps.sync.service._ingest_positions``) and evaluated by the real
engine, so every KPI is computed rather than written.
"""

from datetime import datetime, timedelta, timezone
import json
import logging
import random
import zoneinfo

from psycopg2.errors import LockNotAvailable

from odoo import api, fields, models
from odoo.exceptions import UserError

from ..domain.simulation import SCENARIO_ON_TIME, build_track, pick_scenario
from ..integrations import osmand_sender
from ..integrations.traccar_client import TraccarError
from .trip_service import AUTO_FINISH_MIN_DURATION

LOCAL_TZ = zoneinfo.ZoneInfo("America/Guayaquil")
SERVICE_START_HOUR = 6
SERVICE_END_HOUR = 20
TURNAROUND = timedelta(minutes=15)
_logger = logging.getLogger(__name__)


class TransportTripSimulationService(models.AbstractModel):
    _name = "transport.trip.simulation.service"
    _description = "Simulador de recorridos"

    @api.model
    def _check_access(self):
        if not (
            self.env.su
            or self.env.user.has_group("base.group_system")
            or self.env.user.has_group("uta_transport_monitor.group_transport_manager")
        ):
            raise UserError("Solo los administradores pueden generar recorridos simulados.")

    @api.model
    def _simulation_inputs(self):
        versions = self.env["transport.route.version"].search(
            [("state", "=", "approved")]
        ).filtered(lambda v: v.reference_polyline and len(v.stop_ids) >= 4)
        vehicles = self.env["fleet.vehicle"].search([("active", "=", True)])
        drivers = self.env.ref("uta_transport_monitor.group_transport_driver").users.filtered("active")
        missing = []
        if not versions:
            missing.append("una ruta aprobada con trazado y al menos 4 paradas")
        if not vehicles:
            missing.append("un vehículo activo")
        if not drivers:
            missing.append("un usuario conductor")
        if missing:
            raise UserError("Para simular recorridos falta: " + ", ".join(missing) + ".")
        return versions, vehicles, drivers

    @api.model
    def plan_trips(self, count, days, seed, batch, mix=None):
        """Return non-overlapping trip specs spread over the past ``days`` days."""
        self._check_access()
        versions, vehicles, drivers = self._simulation_inputs()
        rng = random.Random(seed)
        today_local = datetime.now(LOCAL_TZ).date()
        busy_until = {}
        specs = []
        attempts = 0
        while len(specs) < count and attempts < count * 20:
            attempts += 1
            version = rng.choice(versions)
            vehicle = rng.choice(vehicles)
            driver = rng.choice(drivers)
            day = today_local - timedelta(days=rng.randint(1, days))
            minute = rng.randrange(SERVICE_START_HOUR * 60, SERVICE_END_HOUR * 60, 5)
            start_local = datetime(day.year, day.month, day.day, tzinfo=LOCAL_TZ) + timedelta(minutes=minute)
            start_utc = start_local.astimezone(timezone.utc).replace(tzinfo=None)
            duration = timedelta(seconds=max(version.planned_duration_s or 0, 600))
            end_utc = start_utc + duration * 1.6 + TURNAROUND
            keys = (("vehicle", vehicle.id), ("driver", driver.id))
            if any(
                start < end_utc and start_utc < end
                for key in keys
                for start, end in busy_until.get(key, [])
            ):
                continue
            for key in keys:
                busy_until.setdefault(key, []).append((start_utc, end_utc))
            specs.append({
                "version_id": version.id,
                "vehicle_id": vehicle.id,
                "driver_user_id": driver.id,
                "start_utc": start_utc,
                "scenario": pick_scenario(rng, mix),
                "seed": rng.randrange(1 << 30),
                "batch": batch,
            })
        specs.sort(key=lambda spec: spec["start_utc"])
        return specs

    @api.model
    def simulate_trip(self, spec):
        """Create, feed and evaluate one simulated trip from a ``plan_trips`` spec."""
        self._check_access()
        Trip = self.env["transport.trip"]
        version = self.env["transport.route.version"].browse(spec["version_id"])
        vehicle = self.env["fleet.vehicle"].browse(spec["vehicle_id"])
        driver = self.env["res.users"].browse(spec["driver_user_id"])
        trip = Trip.create({
            "vehicle_id": vehicle.id,
            "driver_id": driver.partner_id.id,
            "driver_user_id": driver.id,
            "route_id": version.route_id.id,
            "route_version_id": version.id,
            "scheduled_start_utc": spec["start_utc"],
            "source_type": "simulated",
            "simulation_batch": spec["batch"],
        })
        trip.action_schedule()

        polyline, stops = self._track_inputs(trip)
        track = build_track(
            polyline,
            stops,
            trip.scheduled_start_utc,
            trip.scheduled_duration_s or version.planned_duration_s,
            spec["scenario"],
            random.Random(spec["seed"]),
        )
        payloads = [
            {
                "fixTime": point["fix_time"].isoformat() + "Z",
                "latitude": point["latitude"],
                "longitude": point["longitude"],
                # Traccar reports knots; the ingestion converts back to km/h.
                "speed": point["speed_kmh"] / 1.852,
                "accuracy": point["accuracy"],
                "valid": True,
                "protocol": "simulated",
                "attributes": {"simulated": True},
            }
            for point in track
        ]
        self.env["transport.gps.sync.service"]._ingest_positions(
            vehicle,
            vehicle.traccar_device_id or 0,
            payloads,
            target_trip=trip,
            update_vehicle_state=False,
            force_target_trip=True,
        )
        trip.action_start()
        trip._complete_trip()
        # Lifecycle actions stamp "now" as manual declarations; a simulated
        # historical trip has no manual declaration.
        trip.write({"manual_start_utc": False, "manual_end_utc": False})
        self.env["transport.trip.evaluation.service"].evaluate_trip(trip)
        return trip

    def _track_inputs(self, trip):
        polyline = self.env["transport.trip.evaluation.service"]._get_polyline_coordinates(trip)
        stops = [
            {
                "lat": stop.latitude,
                "lon": stop.longitude,
                "offset_s": stop.planned_offset_seconds,
                "stop_type": stop.stop_type,
            }
            for stop in trip.route_version_id.stop_ids
        ]
        return polyline, stops

    def _start_live_simulation(self, trip):
        vehicle = trip.vehicle_id
        sync = self.env["transport.gps.sync.service"]
        if not sync._lock_vehicle(vehicle):
            raise UserError("El vehículo se está sincronizando. Inténtalo de nuevo.")
        if trip.state != "scheduled" or trip.source_type != "simulated":
            raise UserError(
                "La simulación en vivo solo aplica a recorridos programados como «Simulado»."
            )
        if not vehicle.traccar_unique_id:
            raise UserError("El vehículo debe tener un identificador único de Traccar.")
        if not vehicle.traccar_device_id:
            # Traccar rejects frames from unknown devices.
            vehicle.sudo()._register_traccar_device()
            if not vehicle.traccar_device_id:
                raise UserError(
                    "El vehículo no está registrado en el servidor GPS y no se pudo "
                    "registrar ahora. Revise la conexión con Traccar e intente de nuevo."
                )
        if trip.search_count([
            ("vehicle_id", "=", vehicle.id),
            "|", ("live_simulation_state", "=", "running"), ("state", "=", "in_progress"),
        ]):
            raise UserError("El vehículo ya tiene un recorrido en curso o una simulación activa.")

        now = fields.Datetime.now()
        if self.env["transport.vehicle.position"].sudo().search_count([
            ("vehicle_id", "=", vehicle.id),
            ("source", "=", "real"),
            ("is_valid", "=", True),
            ("fix_time", ">=", now - timedelta(minutes=5)),
        ]):
            raise UserError("El vehículo recibió GPS real en los últimos 5 minutos.")

        start = now + timedelta(seconds=30)
        duration = trip.scheduled_duration_s
        polyline, stops = self._track_inputs(trip)
        if len(polyline) < 2:
            raise UserError("La ruta debe tener un trazado de referencia para simularla.")
        track = build_track(
            polyline, stops, start, duration, SCENARIO_ON_TIME, random.Random(trip.id),
            interval_s=5,
        )
        if len(track) < 2:
            raise UserError("La ruta debe permitir generar al menos dos posiciones GPS.")
        # Remove the scenario's random start delay. Use the actual geofence
        # centers at both ends, even if the reference line ends elsewhere.
        first_fix = track[0]["fix_time"]
        for point in track:
            point["offset_s"] = int((point.pop("fix_time") - first_fix).total_seconds())
        for point, stop_type in ((track[0], "origin"), (track[-1], "destination")):
            stop = next(stop for stop in stops if stop["stop_type"] == stop_type)
            point.update(latitude=stop["lat"], longitude=stop["lon"], accuracy=0.0)
        track[-1]["offset_s"] = max(
            track[-1]["offset_s"], int(AUTO_FINISH_MIN_DURATION.total_seconds()),
        )
        trip.write({
            "scheduled_start_utc": start,
            "scheduled_end_utc": start + timedelta(seconds=duration),
            "live_simulation_state": "running",
            "live_simulation_track": json.dumps(track),
            "live_simulation_started_at": start,
            "live_simulation_sent": 0,
        })
        trip._generate_scheduled_stop_visits()
        return True

    def _advance_live_simulation(self, trip):
        vehicle = trip.vehicle_id
        if not self.env["transport.gps.sync.service"]._lock_vehicle(vehicle):
            return
        # Lock the cursor row before external I/O so a stale concurrent
        # transaction cannot resend positions using an older counter.
        try:
            with self.env.cr.savepoint():
                self.env.cr.execute(
                    "SELECT id FROM transport_trip WHERE id = %s FOR UPDATE NOWAIT",
                    [trip.id],
                )
        except LockNotAvailable:
            return
        if trip.live_simulation_state != "running":
            return
        if trip.source_type != "simulated" or trip.state not in (
            "scheduled", "in_progress", "completed",
        ):
            trip.live_simulation_state = "stopped"
            return

        now = fields.Datetime.now()
        track = json.loads(trip.live_simulation_track)
        sent = trip.live_simulation_sent
        unique_id = vehicle.traccar_unique_id or ""
        for point in track[sent:sent + 30]:
            due = trip.live_simulation_started_at + timedelta(seconds=point["offset_s"])
            if due > now:
                break
            try:
                osmand_sender.send_position(
                    unique_id, latitude=point["latitude"], longitude=point["longitude"],
                    timestamp=int(due.replace(tzinfo=timezone.utc).timestamp()),
                    speed=point["speed_kmh"] / 1.852, accuracy=point["accuracy"],
                    bearing=point.get("bearing"),
                )
            except TraccarError:
                masked_id = "***" + unique_id[-4:] if len(unique_id) > 4 else "***"
                _logger.warning("OsmAnd send failed for device %s on trip %s.", masked_id, trip.id)
                break
            sent += 1
        if sent == len(track):
            trip.write({"live_simulation_sent": sent, "live_simulation_state": "done"})
        elif sent != trip.live_simulation_sent:
            trip.live_simulation_sent = sent

    @api.model
    def purge(self, batch=None):
        """Delete simulator-generated trips (optionally one batch) and their records."""
        self._check_access()
        domain = [("source_type", "=", "simulated"), ("simulation_batch", "!=", False)]
        if batch:
            domain.append(("simulation_batch", "=", batch))
        trips = self.env["transport.trip"].sudo().search(domain)
        count = len(trips)
        self.env["transport.incident"].sudo().search([("trip_id", "in", trips.ids)]).unlink()
        self.env["transport.trip.evaluation"].sudo().search([("trip_id", "in", trips.ids)]).unlink()
        self.env["transport.vehicle.position"].sudo().search([("trip_id", "in", trips.ids)]).unlink()
        trips.mapped("stop_visit_ids").unlink()
        trips.unlink()
        return count
