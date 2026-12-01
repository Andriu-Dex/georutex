"""Exercise live simulation with a fake OsmAnd receiver and Traccar API."""

import json
from datetime import datetime, timedelta, timezone
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

from psycopg2.errors import LockNotAvailable

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests.common import TransactionCase, tagged

from ..integrations import osmand_sender
from ..integrations.traccar_client import TraccarApiError, TraccarConnectionError
from ..services.gps_sync import TransportGpsSyncService


@tagged("post_install", "-at_install", "transport_live_simulation")
class TestLiveSimulation(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.now = datetime(2026, 11, 25, 14)
        route = cls.env["transport.route"].create({
            "name": "Live Simulation Route",
            "code": "LIVE-SIM",
            "origin_name": "Origin",
            "destination_name": "Destination",
        })
        version = cls.env["transport.route.version"].create({
            "route_id": route.id,
            "version_number": 1,
            "reference_polyline": json.dumps([[-78.62, -1.27 + i * 0.002] for i in range(11)]),
            "estimated_distance_m": 2200,
        })
        stops = [
            ("origin", -1.270, 0),
            ("checkpoint", -1.264, 300),
            ("checkpoint", -1.256, 700),
            ("destination", -1.250, 1000),
        ]
        cls.env["transport.route.stop"].create([
            {
                "route_version_id": version.id,
                "sequence": sequence * 10,
                "name": f"Stop {sequence}",
                "stop_type": stop_type,
                "latitude": lat,
                "longitude": -78.62,
                "planned_offset_seconds": offset,
            }
            for sequence, (stop_type, lat, offset) in enumerate(stops, start=1)
        ])
        version.action_approve()
        brand = cls.env["fleet.vehicle.model.brand"].create({"name": "Live Simulation Brand"})
        model = cls.env["fleet.vehicle.model"].create({
            "name": "Live Simulation Vehicle", "brand_id": brand.id,
        })
        cls.vehicle = cls.env["fleet.vehicle"].create({
            "model_id": model.id,
            "license_plate": "LIVE-SIM-1",
            "is_physical_accredited": True,
            "traccar_device_id": 15375,
            "traccar_unique_id": "test-live-simulation",
        })
        cls.manager = cls._create_user("live_simulation_manager", "manager")
        cls.driver = cls._create_user("live_simulation_driver", "driver")
        trip = cls.env["transport.trip"].create({
            "vehicle_id": cls.vehicle.id,
            "driver_user_id": cls.driver.id,
            "route_id": route.id,
            "route_version_id": version.id,
            "scheduled_start_utc": cls.now - timedelta(days=1),
            "source_type": "simulated",
        })
        trip.action_schedule()
        cls.trip = trip.with_user(cls.manager)

    @classmethod
    def _create_user(cls, login, role):
        return cls.env["res.users"].create({
            "name": login,
            "login": login,
            "groups_id": [(6, 0, [cls.env.ref(f"uta_transport_monitor.group_transport_{role}").id])],
        })

    def setUp(self):
        super().setUp()
        self.clock = self._start_patch(patch.object(fields.Datetime, "now", return_value=self.now))
        self.sender = self._start_patch(patch.object(osmand_sender, "send_position"))
        self.client = self._start_patch(patch.object(TransportGpsSyncService, "_get_traccar_client"))
        self.client.return_value.get_positions.return_value = []

    def _start_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def _start(self):
        self.trip.action_start_live_simulation()
        return self.trip.live_simulation_started_at

    def _fix(self, when, latitude=-1.270, **attributes):
        return {
            "deviceId": self.vehicle.traccar_device_id,
            "fixTime": when.isoformat() + "Z",
            "latitude": latitude,
            "longitude": -78.62,
            "accuracy": 5,
            "valid": True,
            "protocol": "osmand",
            **attributes,
        }

    def test_reject_real_trip(self):
        self.trip.source_type = "real"
        with self.assertRaisesRegex(UserError, "Simulado"):
            self._start()

    def test_reject_second_start_for_running_simulation(self):
        start = self._start()
        track = self.trip.live_simulation_track
        with self.assertRaisesRegex(UserError, "simulación activa"):
            self._start()
        self.assertEqual(self.trip.live_simulation_started_at, start)
        self.assertEqual(self.trip.live_simulation_track, track)
        self.sender.assert_not_called()

    def test_reject_start_without_reference_geometry(self):
        self.trip.route_version_id.sudo().with_context(import_compat=True).write({
            "reference_polyline": False,
        })
        with self.assertRaisesRegex(UserError, "trazado de referencia"):
            self._start()
        self.assertEqual(self.trip.live_simulation_state, "idle")
        self.assertFalse(self.trip.live_simulation_track)

    def test_vehicle_lock_contention_refuses_start_and_stop(self):
        sync = self.env["transport.gps.sync.service"]
        with patch.object(type(sync), "_lock_vehicle", return_value=False):
            with self.assertRaisesRegex(UserError, "sincronizando"):
                self._start()
        self.assertEqual(self.trip.live_simulation_state, "idle")

        self.clock.return_value = self._start()
        with patch.object(type(sync), "_lock_vehicle", return_value=False):
            with self.assertRaisesRegex(UserError, "sincronizando"):
                self.trip.action_stop_live_simulation()
            self.trip._advance_live_simulation()
        self.assertEqual(self.trip.live_simulation_state, "running")
        self.assertEqual(self.trip.live_simulation_sent, 0)
        self.sender.assert_not_called()

    def test_trip_lock_contention_defers_due_frame_until_next_cron(self):
        self.clock.return_value = self._start()
        cursor = self.env.cr
        execute = cursor.execute

        def contend_for_trip(query, *args, **kwargs):
            if query == "SELECT id FROM transport_trip WHERE id = %s FOR UPDATE NOWAIT":
                raise LockNotAvailable("Trip locked by another worker")
            return execute(query, *args, **kwargs)

        sync = self.env["transport.gps.sync.service"]
        with patch.object(cursor, "execute", side_effect=contend_for_trip):
            sync.sync_all_vehicles()
        self.sender.assert_not_called()
        self.assertEqual(self.trip.live_simulation_sent, 0)
        self.assertEqual(self.trip.live_simulation_state, "running")

        sync.sync_all_vehicles()
        self.sender.assert_called_once()
        self.assertEqual(self.trip.live_simulation_sent, 1)

    def test_cron_stops_running_simulation_if_trip_becomes_real(self):
        self.clock.return_value = self._start()
        self.trip.source_type = "real"
        self.env["transport.gps.sync.service"].sync_all_vehicles()
        self.assertEqual(self.trip.live_simulation_state, "stopped")
        self.assertEqual(self.trip.live_simulation_sent, 0)
        self.sender.assert_not_called()

    def test_reject_non_manager(self):
        trip = self.trip.with_user(self.driver)
        for action in (trip.action_start_live_simulation, trip.action_stop_live_simulation):
            with self.assertRaises(AccessError):
                action()

    def test_reject_recent_real_fix(self):
        self.env["transport.gps.sync.service"]._ingest_positions(
            self.vehicle, self.vehicle.traccar_device_id,
            [self._fix(self.now - timedelta(minutes=4))],
        )
        with self.assertRaisesRegex(UserError, "GPS real"):
            self._start()

    def test_start_registers_missing_traccar_device(self):
        """Regression: Traccar drops frames from unregistered devices."""
        self.vehicle.traccar_device_id = False
        self.client.return_value.create_device.return_value = {"id": 4242}
        self._start()
        self.client.return_value.create_device.assert_called_once()
        self.assertEqual(self.vehicle.traccar_device_id, 4242)

    def test_start_rejects_when_device_cannot_be_registered(self):
        self.vehicle.traccar_device_id = False
        self.client.return_value.create_device.side_effect = TraccarConnectionError("down")
        with self.assertRaisesRegex(UserError, "no está registrado"):
            self._start()
        self.assertEqual(self.trip.live_simulation_state, "idle")

    def test_start_reschedules_and_stores_offsets(self):
        duration = self.trip.scheduled_end_utc - self.trip.scheduled_start_utc
        start = self._start()
        self.assertEqual(start, self.now + timedelta(seconds=30))
        self.assertEqual(self.trip.scheduled_start_utc, start)
        self.assertEqual(self.trip.scheduled_end_utc, start + duration)
        self.assertEqual(self.trip.live_simulation_state, "running")
        self.assertEqual(self.trip.live_simulation_sent, 0)
        visits = {visit.stop_type: visit.scheduled_at_utc for visit in self.trip.stop_visit_ids}
        self.assertEqual(visits["origin"], start)
        self.assertEqual(visits["destination"], start + duration)
        track = json.loads(self.trip.live_simulation_track)
        self.assertGreater(len(track), 30)
        self.assertEqual(track[0]["offset_s"], 0)
        self.assertEqual(track[0]["latitude"], -1.270)
        self.assertTrue(all("fix_time" not in point for point in track))

    def test_advance_only_due_frames_and_limit_batch(self):
        start = self._start()
        track = json.loads(self.trip.live_simulation_track)
        self.trip._advance_live_simulation()
        self.sender.assert_not_called()
        self.clock.return_value = start
        self.trip._advance_live_simulation()
        self.assertEqual(self.sender.call_count, 1)
        self.assertEqual(self.sender.call_args.kwargs["timestamp"], start.replace(tzinfo=timezone.utc).timestamp())
        self.sender.reset_mock()
        self.clock.return_value = start + timedelta(hours=1)
        self.trip._advance_live_simulation()
        self.assertEqual(self.sender.call_count, 30)
        self.assertEqual(self.trip.live_simulation_sent, 31)
        self.assertEqual(
            [call.kwargs["timestamp"] for call in self.sender.call_args_list],
            [start.replace(tzinfo=timezone.utc).timestamp() + point["offset_s"] for point in track[1:31]],
        )
        self.assertLessEqual(self.sender.call_args.kwargs["timestamp"],
                             self.clock.return_value.replace(tzinfo=timezone.utc).timestamp())

    def test_sender_failure_preserves_progress_and_can_retry(self):
        start = self._start()
        self.clock.return_value = start + timedelta(minutes=1)
        self.sender.side_effect = [None, TraccarConnectionError("Offline")]
        self.trip._advance_live_simulation()
        failed_call = self.sender.call_args
        self.assertEqual(self.trip.live_simulation_sent, 1)
        self.sender.reset_mock(side_effect=True)
        self.trip._advance_live_simulation()
        self.assertEqual(self.sender.call_args_list[0], failed_call)
        self.assertGreater(self.trip.live_simulation_sent, 1)

    def test_stop_prevents_further_sends(self):
        start = self._start()
        self.trip.action_stop_live_simulation()
        self.assertEqual(self.trip.live_simulation_state, "stopped")
        self.clock.return_value = start
        self.trip._advance_live_simulation()
        self.sender.assert_not_called()

    def test_live_refresh_and_cron_start_finish_and_label_positions(self):
        start = self._start()
        frames = []

        def receive(unique_id, *, latitude, longitude, timestamp, speed, accuracy, bearing):
            when = datetime.fromtimestamp(timestamp, timezone.utc).replace(tzinfo=None)
            # Traccar keeps the sender's "simulated=true" query parameter as an attribute.
            frames.append(self._fix(
                when, latitude, longitude=longitude, speed=speed, accuracy=accuracy,
                attributes={"simulated": True},
            ))

        def get_positions(*, device_id, from_time, to_time):
            if device_id != self.vehicle.traccar_device_id:
                return []
            return [frame for frame in frames if from_time <= frame["fixTime"] <= to_time]

        self.sender.side_effect = receive
        self.client.return_value.get_positions.side_effect = get_positions
        self.clock.return_value = start
        self.assertTrue(self.trip.action_live_refresh())
        self.assertEqual(self.trip.state, "in_progress")
        self.assertEqual(self.trip.actual_start_evidence, "gps_geofence")
        self.assertEqual(self.trip.position_ids.source, "simulated")
        self.clock.return_value = start + timedelta(minutes=25)
        track_length = len(json.loads(self.trip.live_simulation_track))
        for _ in range((track_length + 29) // 30):
            self.env["transport.gps.sync.service"].sync_all_vehicles()
        self.assertEqual(self.trip.live_simulation_state, "done")
        self.assertEqual(self.trip.live_simulation_sent, track_length)
        self.assertEqual(self.trip.state, "completed")
        self.assertEqual(len(self.trip.evaluation_ids), 1)
        self.assertEqual(set(self.trip.sudo().position_ids.mapped("source")), {"simulated"})
        self.assertEqual(self.vehicle.last_gps_source, "simulated")

    def test_marked_frame_without_trip_is_simulated(self):
        self.env["transport.gps.sync.service"]._ingest_positions(
            self.vehicle, self.vehicle.traccar_device_id,
            [self._fix(self.now, attributes={"simulated": True})],
        )
        position = self.env["transport.vehicle.position"].search([
            ("vehicle_id", "=", self.vehicle.id), ("fix_time", "=", self.now),
        ])
        self.assertEqual(position.source, "simulated")
        self.assertFalse(position.trip_id)


@tagged("post_install", "-at_install", "transport_live_simulation")
class TestOsmAndSender(TransactionCase):

    def _send_fix(self):
        osmand_sender.send_position(
            "test-device", latitude=-1.27, longitude=-78.62,
            timestamp=1795615200, speed=8.0, accuracy=5.0,
        )

    @patch.object(osmand_sender, "urlopen")
    def test_http_error_closes_body_and_preserves_status(self, urlopen):
        body = BytesIO(b"receiver error")
        urlopen.side_effect = HTTPError("http://receiver.invalid", 503, "Unavailable", None, body)
        with self.assertRaises(TraccarApiError) as raised:
            self._send_fix()
        self.assertEqual(raised.exception.status_code, 503)
        self.assertTrue(body.closed)

    @patch.object(osmand_sender, "urlopen")
    def test_non_success_response_preserves_status(self, urlopen):
        urlopen.return_value.__enter__.return_value.status = 302
        with self.assertRaises(TraccarApiError) as raised:
            self._send_fix()
        self.assertEqual(raised.exception.status_code, 302)
        urlopen.return_value.__exit__.assert_called_once()

    @patch.object(osmand_sender, "urlopen")
    def test_connection_failure_is_translated(self, urlopen):
        urlopen.side_effect = URLError("connection refused")
        with self.assertRaisesRegex(TraccarConnectionError, "Could not send position"):
            self._send_fix()
        urlopen.assert_called_once()

    @patch.object(osmand_sender, "urlopen")
    def test_request_contains_protocol_fields(self, urlopen):
        urlopen.return_value.__enter__.return_value.status = 200
        osmand_sender.send_position(
            "test & device", latitude=-1.27, longitude=-78.62,
            timestamp=1795615200, speed=8.0, accuracy=5.0, bearing=0.0,
        )
        url = urlopen.call_args.args[0]
        self.assertEqual(parse_qs(urlsplit(url).query), {
            "id": ["test & device"], "lat": ["-1.27"], "lon": ["-78.62"],
            "timestamp": ["1795615200"], "speed": ["8.0"], "accuracy": ["5.0"],
            "bearing": ["0.0"], "simulated": ["true"],
        })
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 5)
