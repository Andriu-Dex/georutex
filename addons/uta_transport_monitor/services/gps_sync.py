"""GPS synchronization orchestration service for GeoRutex.

Bridges Traccar Client data with Odoo Fleet vehicles and historical positions,
guaranteeing idempotency, UTC timestamp integrity, and safe error handling.
"""

from datetime import datetime, timedelta, timezone
import logging
import os

from psycopg2.errors import LockNotAvailable

from odoo import fields, models

from ..integrations.traccar_client import TraccarClient, TraccarError

_logger = logging.getLogger(__name__)
LIVE_SYNC_LOOKBACK = timedelta(minutes=15)


class TransportGpsSyncService(models.AbstractModel):
    """Orchestration service for scheduled and manual GPS synchronization."""

    _name = "transport.gps.sync.service"
    _description = "Servicio de Sincronización GPS"

    def _get_traccar_client(self) -> TraccarClient:
        """Instantiate TraccarClient using system parameters or defaults."""
        params = self.env["ir.config_parameter"].sudo()
        base_url = params.get_param(
            "traccar.api_base_url",
            os.environ.get("TRACCAR_API_BASE_URL", "http://traccar:8082"),
        )
        username = params.get_param(
            "traccar.api_username",
            os.environ.get("TRACCAR_API_USERNAME", "admin"),
        )
        password = params.get_param(
            "traccar.api_password",
            os.environ.get("TRACCAR_API_PASSWORD", "admin"),
        )
        return TraccarClient(
            base_url=base_url,
            username=username,
            password=password,
            timeout=10,
        )

    def _parse_utc_datetime(self, iso_string: str) -> datetime:
        """Parse ISO string and convert to naive UTC datetime for Odoo."""
        cleaned = iso_string.replace("Z", "+00:00")
        dt_aware = datetime.fromisoformat(cleaned)
        dt_utc = dt_aware.astimezone(timezone.utc)
        return dt_utc.replace(tzinfo=None)

    def _lock_vehicle(self, vehicle):
        """Serialize ingestion and live simulation for the same vehicle."""
        try:
            with self.env.cr.savepoint():
                self.env.cr.execute(
                    "SELECT id FROM fleet_vehicle WHERE id = %s FOR UPDATE NOWAIT",
                    [vehicle.id],
                )
        except LockNotAvailable:
            _logger.info(
                "Vehicle %s is locked by a concurrent sync process; skipping.",
                vehicle.name,
            )
            return False
        return True

    def sync_vehicle_positions(
        self, vehicle, from_time=None, to_time=None, target_trip=None, live_poll=False,
        simulation_start=None,
    ) -> int:
        """Synchronize positions for a single vehicle."""
        vehicle.ensure_one()
        if not self._lock_vehicle(vehicle):
            return 0

        is_live_sync = not (from_time and to_time)
        if is_live_sync:
            now = fields.Datetime.now()
            last_sync = vehicle.last_live_sync_at
            if live_poll and last_sync and now - last_sync < timedelta(seconds=4):
                return 0
            vehicle.sudo().write({"last_live_sync_at": now})
            # Without a window Traccar returns only the latest fix, and a car
            # crosses a 30 m geofence in seconds: fetch everything since the
            # last stored fix (bounded) so automatic start/finish is not missed.
            since = now - LIVE_SYNC_LOOKBACK
            if simulation_start:
                # A paused sender may be delivering fixes older than the normal lookback.
                since = min(since, simulation_start)
            if vehicle.last_gps_fix_time and vehicle.last_gps_fix_time > since:
                since = vehicle.last_gps_fix_time
            from_time = since.strftime("%Y-%m-%dT%H:%M:%SZ")
            to_time = (now + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")

        try:
            client = self._get_traccar_client()
            device_id = vehicle.traccar_device_id
            if not device_id and vehicle.traccar_unique_id:
                device = client.get_device_by_unique_id(vehicle.traccar_unique_id)
                if device and "id" in device:
                    device_id = device["id"]
                    vehicle.sudo().write({"traccar_device_id": device_id})
            if not device_id:
                _logger.warning("Vehicle %s has no Traccar binding.", vehicle.name)
                return 0

            raw_positions = client.get_positions(
                device_id=device_id,
                from_time=from_time,
                to_time=to_time,
            )
        except TraccarError as exc:
            _logger.error(
                "Error fetching positions for %s: %s", vehicle.name, exc
            )
            return 0

        with self.env.cr.savepoint():
            return self._ingest_positions(
                vehicle, device_id, raw_positions, target_trip=target_trip,
                update_vehicle_state=is_live_sync,
            )

    def _ingest_positions(
        self,
        vehicle,
        device_id,
        raw_positions,
        target_trip=None,
        update_vehicle_state=True,
        force_target_trip=False,
    ) -> int:
        """Persist Traccar-shaped position payloads with dedup and trip association.

        Shared by Traccar synchronization and the trip simulator so that both
        data sources follow identical classification and association rules.
        Simulated history must not overwrite the vehicle's live position, hence
        ``update_vehicle_state``. ``force_target_trip`` attaches every payload to
        ``target_trip`` even outside its scheduled window (late or early runs),
        for callers that know the positions belong to that trip.
        """
        position_model = self.env["transport.vehicle.position"].sudo()
        trip_service = self.env["transport.trip.service"]
        new_count = 0
        latest_position = None
        affected_trips = self.env["transport.trip"]

        live_fixes_by_trip = {}
        fixes = [
            (self._parse_utc_datetime(pos["fixTime"]), pos)
            for pos in raw_positions if pos.get("fixTime")
        ]
        if update_vehicle_state:
            fixes.sort(key=lambda fix: fix[0])
        for fix_time, pos in fixes:
            pos_id = pos.get("id")

            dedup_domain = [
                ("traccar_device_id", "=", device_id),
                ("fix_time", "=", fix_time),
            ]
            if pos_id:
                dedup_domain = [
                    "|",
                    "&",
                    ("traccar_position_id", "=", pos_id),
                    ("traccar_position_id", "!=", 0),
                    "&",
                    ("traccar_device_id", "=", device_id),
                    ("fix_time", "=", fix_time),
                ]

            existing = position_model.search(dedup_domain, limit=1)
            if existing:
                continue

            server_time_str = pos.get("serverTime")
            server_time = (
                self._parse_utc_datetime(server_time_str)
                if server_time_str
                else fix_time
            )

            raw_speed = pos.get("speed", 0.0)
            # Traccar API delivers speed in knots (1 knot = 1.852 km/h)
            speed_kmh = (
                round(float(raw_speed) * 1.852, 2) if raw_speed else 0.0
            )

            # Preserve strict origin classification (Section 2.1 & 3):
            # Positions are ONLY "real" if physical origin is accredited
            # and not marked mock/simulated by hardware or protocol.
            is_accredited_physical = (
                vehicle.is_physical_accredited and not vehicle.is_simulated
            )
            is_mock_or_sim = (
                bool(pos.get("attributes", {}).get("simulated"))
                or bool(pos.get("attributes", {}).get("mock"))
                or pos.get("protocol") in ("simulated", "mock", "demo")
            )
            is_simulated_osmand = (
                pos.get("protocol") == "osmand"
                and pos.get("attributes", {}).get("simulated") is True
            )
            if is_accredited_physical and not is_mock_or_sim:
                source_val = "real"
            elif vehicle.is_simulated or is_mock_or_sim:
                source_val = "simulated"
            else:
                source_val = "unverified"

            # Determine trip association and traceability
            matched_trip = None
            assoc_status = "unassigned"
            if target_trip and (
                force_target_trip
                or trip_service.trip_accepts_fix(target_trip, fix_time)
            ):
                matched_trip = target_trip
                assoc_status = "associated"
            else:
                candidate_trips = trip_service.find_trips_for_fix(
                    vehicle.id, fix_time
                )
                if len(candidate_trips) == 1:
                    matched_trip = candidate_trips
                    assoc_status = "associated"
                elif len(candidate_trips) > 1:
                    assoc_status = "ambiguous"

            if matched_trip and matched_trip.source_type == "simulated":
                source_val = "simulated"
            elif matched_trip and is_simulated_osmand:
                matched_trip = None
                assoc_status = "unassigned"

            raw_acc = pos.get("accuracy") or pos.get("attributes", {}).get(
                "accuracy", 0.0
            )
            heading_val = pos.get("course", 0.0)

            try:
                with self.env.cr.savepoint():
                    created = position_model.create(
                        {
                            "vehicle_id": vehicle.id,
                            "trip_id": (
                                matched_trip.id if matched_trip else False
                            ),
                            "association_status": assoc_status,
                            "traccar_device_id": device_id,
                            "traccar_position_id": pos_id,
                            "fix_time": fix_time,
                            "server_time": server_time,
                            "latitude": pos.get("latitude", 0.0),
                            "longitude": pos.get("longitude", 0.0),
                            "speed": speed_kmh,
                            "altitude": pos.get("altitude", 0.0),
                            "accuracy": float(raw_acc) if raw_acc else 0.0,
                            "heading": (
                                float(heading_val) if heading_val else 0.0
                            ),
                            "is_valid": pos.get("valid", True),
                            "source": source_val,
                            "protocol": pos.get("protocol", "osmand"),
                        }
                    )
                    new_count += 1
                    if matched_trip:
                        affected_trips |= matched_trip
            except Exception as savepoint_exc:
                _logger.debug(
                    "Position for device %s at %s already recorded: %s",
                    device_id,
                    fix_time,
                    savepoint_exc,
                )
                continue

            if update_vehicle_state:
                trip_service._auto_progress_trips(vehicle, created)
                if created.trip_id:
                    affected_trips |= created.trip_id
                    if created.trip_id.state == "in_progress":
                        live_fixes_by_trip.setdefault(created.trip_id, set()).add(fix_time)

            if not latest_position or fix_time > latest_position["fix_time"]:
                latest_position = {
                    "fix_time": fix_time,
                    "latitude": created.latitude,
                    "longitude": created.longitude,
                    "speed": created.speed,
                    "source": created.source,
                }

        if latest_position and update_vehicle_state and (
            not vehicle.last_gps_fix_time
            or latest_position["fix_time"] >= vehicle.last_gps_fix_time
        ):
            vehicle.sudo().write(
                {
                    "last_gps_fix_time": latest_position["fix_time"],
                    "last_gps_latitude": latest_position["latitude"],
                    "last_gps_longitude": latest_position["longitude"],
                    "last_gps_speed": latest_position["speed"],
                    "last_gps_source": latest_position["source"],
                }
            )

        if affected_trips:
            affected_trips._reconcile_gps_times()

        evaluation_service = self.env["transport.trip.evaluation.service"]
        for trip, new_fixes in live_fixes_by_trip.items():
            evaluation_service._notify_live_deviations(trip, new_fixes)

        return new_count

    def sync_all_vehicles(self) -> int:
        """Scheduled job to synchronize all active tracked vehicles."""
        simulations = self.env["transport.trip"].sudo().search([
            ("live_simulation_state", "=", "running"),
        ])
        vehicles = self.env["fleet.vehicle"].search(
            [("gps_tracking_enabled", "=", True)]
        ) | simulations.vehicle_id
        simulations_by_vehicle = {trip.vehicle_id.id: trip for trip in simulations}
        total_created = 0
        for vehicle in vehicles:
            try:
                simulation = simulations_by_vehicle.get(vehicle.id)
                if simulation:
                    simulation._advance_live_simulation()
                total_created += self.sync_vehicle_positions(
                    vehicle, simulation_start=simulation.live_simulation_started_at if simulation else None,
                )
            except Exception as exc:
                _logger.error(
                    "Unexpected error syncing vehicle %s: %s",
                    vehicle.name,
                    exc,
                )
        _logger.info(
            "GPS sync completed: %d new positions stored.", total_created
        )
        return total_created
