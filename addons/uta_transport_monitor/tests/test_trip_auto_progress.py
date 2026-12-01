"""Native tests for geofence transitions, completion prompts, and live GPS."""

import json
from datetime import datetime, timedelta
from unittest.mock import patch

from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, tagged

from ..integrations.traccar_client import TraccarConnectionError


CLIENT_PATCH = (
    "odoo.addons.uta_transport_monitor.services.gps_sync."
    "TransportGpsSyncService._get_traccar_client"
)


class GeofenceTripFixture:

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        route = cls.env["transport.route"].create({
            "name": "Geofence Route",
            "code": "GEOFENCE-01",
            "origin_name": "Origin",
            "destination_name": "Destination",
        })
        cls.version = cls.env["transport.route.version"].create({
            "route_id": route.id,
            "version_number": 1,
            "reference_polyline": json.dumps([[-78.62, -1.27 + i * 0.002] for i in range(11)]),
            "estimated_distance_m": 2200.0,
        })
        stops = [
            ("Origin", "origin", -1.270, 0),
            ("Checkpoint 1", "checkpoint", -1.264, 300),
            ("Checkpoint 2", "checkpoint", -1.256, 700),
            ("Destination", "destination", -1.250, 1000),
        ]
        for sequence, (name, stop_type, latitude, offset) in enumerate(stops, start=1):
            cls.env["transport.route.stop"].create({
                "route_version_id": cls.version.id,
                "sequence": sequence * 10,
                "name": name,
                "stop_type": stop_type,
                "latitude": latitude,
                "longitude": -78.62,
                "planned_offset_seconds": offset,
            })
        cls.version.action_approve()
        brand = cls.env["fleet.vehicle.model.brand"].create({"name": "Geofence Brand"})
        model = cls.env["fleet.vehicle.model"].create({
            "name": "Geofence Vehicle",
            "brand_id": brand.id,
        })
        cls.vehicle = cls.env["fleet.vehicle"].create({
            "model_id": model.id,
            "license_plate": "GEO-0001",
            "is_physical_accredited": True,
            "traccar_device_id": 775,
        })
        cls.driver = cls._create_driver("geofence_driver")
        cls.trip = cls.env["transport.trip"].create({
            "vehicle_id": cls.vehicle.id,
            "driver_user_id": cls.driver.id,
            "route_id": route.id,
            "route_version_id": cls.version.id,
            "scheduled_start_utc": datetime(2026, 1, 5, 13),
        })
        cls.trip.action_schedule()
        cls.sync = cls.env["transport.gps.sync.service"]

    @classmethod
    def _create_driver(cls, login):
        return cls.env["res.users"].create({
            "name": login,
            "login": login,
            "groups_id": [(6, 0, [cls.env.ref("uta_transport_monitor.group_transport_driver").id])],
        })

    def _fix(self, fix_time, latitude, **attributes):
        return {
            "deviceId": self.vehicle.traccar_device_id,
            "fixTime": fix_time.isoformat() + "Z",
            "latitude": latitude,
            "longitude": -78.62,
            "accuracy": 5.0,
            "valid": True,
            **attributes,
        }

    def _ingest(self, *positions, **options):
        return self.sync._ingest_positions(
            self.vehicle, self.vehicle.traccar_device_id, positions, **options,
        )


@tagged("post_install", "-at_install", "transport_auto_progress")
class TestTripAutoProgress(GeofenceTripFixture, TransactionCase):

    def test_outside_origin_does_not_start_trip(self):
        self._ingest(self._fix(self.trip.scheduled_start_utc, -1.264))
        self.assertEqual(self.trip.state, "scheduled")

    def test_valid_origin_fix_within_early_window_starts_trip(self):
        start = self.trip.scheduled_start_utc - timedelta(minutes=30)
        rejected = [
            self._fix(start - timedelta(seconds=1), -1.270),
            self._fix(start, -1.270, valid=False),
            self._fix(start + timedelta(seconds=1), -1.270, accuracy=self.version.geo_accuracy_max_m + 1),
        ]
        self._ingest(*rejected)
        self.assertEqual(self.trip.state, "scheduled")
        fix_time = start + timedelta(seconds=2)
        self._ingest(self._fix(fix_time, -1.270))
        self.assertEqual(self.trip.state, "in_progress")
        self.assertEqual(self.trip.actual_start_utc, fix_time)
        self.assertEqual(self.trip.actual_start_evidence, "gps_geofence")
        self.assertFalse(self.trip.manual_start_utc)
        self.assertEqual(self.trip.position_ids.fix_time, fix_time)

    @patch(CLIENT_PATCH)
    def test_destination_completes_and_evaluates_ordered_batch(self, mock_client):
        start = self.trip.scheduled_start_utc
        end = start + timedelta(minutes=10)
        self._ingest(
            self._fix(end + timedelta(seconds=30), -1.250),
            self._fix(end, -1.250),
            self._fix(start, -1.270),
        )
        self.assertEqual(self.trip.state, "completed")
        self.assertEqual(self.trip.actual_start_utc, start)
        self.assertEqual(self.trip.actual_end_utc, end)
        self.assertEqual(self.trip.actual_start_evidence, "gps_geofence")
        self.assertFalse(self.trip.manual_end_utc)
        self.assertEqual(len(self.trip.evaluation_ids), 1)
        self.assertEqual(self.trip.position_ids.sorted("fix_time").mapped("fix_time"), [start, end])
        mock_client.assert_not_called()

    def test_destination_before_minimum_duration_does_not_complete(self):
        start = self.trip.scheduled_start_utc
        self._ingest(self._fix(start, -1.270), self._fix(start + timedelta(seconds=59), -1.250))
        self.assertEqual(self.trip.state, "in_progress")
        self.assertFalse(self.trip.actual_end_utc)
        self.assertFalse(self.trip.evaluation_ids)

    def test_vehicle_does_not_start_second_trip_while_first_is_active(self):
        following_start = self.trip.scheduled_end_utc + timedelta(minutes=10)
        following_trip = self.env["transport.trip"].create({
            "vehicle_id": self.vehicle.id,
            "route_id": self.version.route_id.id,
            "route_version_id": self.version.id,
            "scheduled_start_utc": following_start,
        })
        following_trip.action_schedule()
        self._ingest(
            self._fix(self.trip.scheduled_start_utc, -1.270),
            self._fix(following_start, -1.270),
        )
        self.assertEqual(self.trip.state, "in_progress")
        self.assertEqual(following_trip.state, "scheduled")

    def test_offline_ingestion_does_not_auto_progress(self):
        start = self.trip.scheduled_start_utc
        self._ingest(
            self._fix(start, -1.270, protocol="simulated"),
            self._fix(start + timedelta(minutes=10), -1.250, protocol="simulated"),
            target_trip=self.trip,
            update_vehicle_state=False,
            force_target_trip=True,
        )
        self.assertEqual(self.trip.state, "scheduled")
        self.assertFalse(self.vehicle.last_gps_fix_time)
        self.assertEqual(len(self.trip.position_ids), 2)

    def _assert_incident_notification(self):
        notification = self.env["transport.notification"].search([
            ("user_id", "=", self.driver.id),
            ("res_model", "=", "transport.trip"),
            ("res_id", "=", self.trip.id),
            ("severity", "=", "warning"),
            ("category", "=", "evaluation_ready"),
        ])
        self.assertEqual(len(notification), 1)
        self.assertEqual(notification.title, "Recorrido finalizado con incidencias")

    @patch(CLIENT_PATCH)
    def test_automatic_completion_notifies_driver(self, mock_client):
        self._ingest(
            self._fix(self.trip.scheduled_start_utc, -1.270),
            self._fix(self.trip.scheduled_end_utc + timedelta(minutes=30), -1.250),
        )
        self.assertEqual(self.trip.state, "completed")
        self._assert_incident_notification()
        mock_client.assert_not_called()

    @patch(CLIENT_PATCH)
    def test_manual_completion_opens_pending_incidents_for_driver(self, mock_client):
        self._ingest(self._fix(self.trip.scheduled_start_utc, -1.270))
        mock_client.return_value.get_positions.return_value = [
            self._fix(self.trip.scheduled_end_utc + timedelta(minutes=30), -1.250),
        ]
        result = self.trip.with_user(self.driver).action_driver_transition_trip(
            self.trip.id, "complete",
        )
        action = result["action"]
        self.assertEqual(result["state"], "completed")
        self.assertEqual(action["res_model"], "transport.incident")
        self.assertIn(("trip_id", "=", self.trip.id), action["domain"])
        self.assertIn(("state", "=", "pending"), action["domain"])
        incidents = self.env["transport.incident"].with_user(self.driver).search(action["domain"])
        self.assertTrue(incidents)
        self.assertEqual(set(incidents.mapped("source")), {"automatic"})
        self.assertFalse(incidents.mapped("justification_submitted_at")[0])
        self._assert_incident_notification()
        mock_client.return_value.get_positions.assert_called_once()

    @patch(CLIENT_PATCH)
    def test_live_refresh_checks_ownership_and_throttles_traccar_errors(self, mock_client):
        self._ingest(self._fix(self.trip.scheduled_start_utc, -1.270))
        with self.assertRaises(AccessError):
            self.trip.with_user(self._create_driver("other_geofence_driver")).action_live_refresh()
        mock_client.assert_not_called()
        mock_client.return_value.get_positions.side_effect = TraccarConnectionError("Offline")
        own_trip = self.trip.with_user(self.driver)
        self.assertFalse(own_trip.action_live_refresh())
        self.assertFalse(own_trip.action_live_refresh())
        mock_client.return_value.get_positions.assert_called_once()

    @patch(CLIENT_PATCH)
    def test_live_refresh_ingests_destination_and_completes_trip(self, mock_client):
        start = self.trip.scheduled_start_utc
        end = start + timedelta(seconds=60)
        self._ingest(self._fix(start, -1.270))
        mock_client.return_value.get_positions.return_value = [self._fix(end, -1.250)]
        own_trip = self.trip.with_user(self.driver)
        self.assertTrue(own_trip.action_live_refresh())
        self.assertEqual(own_trip.state, "completed")
        self.assertEqual(own_trip.actual_end_utc, end)
        call = mock_client.return_value.get_positions.call_args.kwargs
        self.assertEqual(call["device_id"], self.vehicle.traccar_device_id)
        # Live syncs request a window so fixes between polls are not lost.
        self.assertTrue(call["from_time"] and call["to_time"])
        self.assertLess(call["from_time"], call["to_time"])
