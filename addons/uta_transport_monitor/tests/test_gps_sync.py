"""Native Odoo 16 tests for GPS synchronization service."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from psycopg2.errors import LockNotAvailable

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase, tagged
from odoo.addons.uta_transport_monitor.integrations.traccar_client import (
    TraccarConnectionError,
)


@tagged("post_install", "-at_install", "gps_sync")
class TestGpsSync(TransactionCase):
    """Test case for GPS sync orchestration, deduplication, and security."""

    def setUp(self):
        super().setUp()
        brand = self.env["fleet.vehicle.model.brand"].create(
            {"name": "Mercedes-Benz"}
        )
        model = self.env["fleet.vehicle.model"].create(
            {"name": "Sprinter", "brand_id": brand.id}
        )
        self.vehicle = self.env["fleet.vehicle"].create(
            {
                "model_id": model.id,
                "license_plate": "ABC-1234",
                "traccar_device_id": 99,
                "traccar_unique_id": "TEST-BUS-99",
                "gps_tracking_enabled": True,
                "is_physical_accredited": True,
                "is_simulated": False,
            }
        )
        self.sync_service = self.env["transport.gps.sync.service"]

    def test_vehicle_lock_contention_skips_sync_without_consuming_poll(self):
        cursor = self.env.cr
        execute = cursor.execute

        def contend_for_vehicle(query, *args, **kwargs):
            if query == "SELECT id FROM fleet_vehicle WHERE id = %s FOR UPDATE NOWAIT":
                raise LockNotAvailable("Vehicle locked by another worker")
            return execute(query, *args, **kwargs)

        with (
            patch.object(cursor, "execute", side_effect=contend_for_vehicle),
            patch.object(type(self.sync_service), "_get_traccar_client") as client,
        ):
            self.assertEqual(self.sync_service.sync_vehicle_positions(self.vehicle, live_poll=True), 0)
            client.assert_not_called()
        self.assertFalse(self.vehicle.last_live_sync_at)
        self.assertFalse(self.vehicle.position_ids)

    def test_live_poll_reopens_at_four_seconds_and_keeps_delayed_simulation_window(self):
        now = datetime(2026, 11, 25, 14)
        self.vehicle.last_live_sync_at = now
        simulation_start = now - timedelta(minutes=30)
        with (
            patch.object(fields.Datetime, "now", return_value=now + timedelta(seconds=3)) as clock,
            patch.object(type(self.sync_service), "_get_traccar_client") as client,
        ):
            client.return_value.get_positions.return_value = []
            self.assertEqual(self.sync_service.sync_vehicle_positions(self.vehicle, live_poll=True), 0)
            client.assert_not_called()
            self.assertEqual(self.vehicle.last_live_sync_at, now)

            clock.return_value = now + timedelta(seconds=4)
            self.assertEqual(self.sync_service.sync_vehicle_positions(
                self.vehicle, live_poll=True, simulation_start=simulation_start,
            ), 0)
            client.return_value.get_positions.assert_called_once_with(
                device_id=self.vehicle.traccar_device_id,
                from_time="2026-11-25T13:30:00Z",
                to_time="2026-11-25T14:01:04Z",
            )
            self.assertEqual(self.vehicle.last_live_sync_at, clock.return_value)

    def test_sync_idempotency_and_telemetry_update(self):
        """Verify idempotency and speed in km/h."""
        mock_positions = [
            {
                "id": 101,
                "deviceId": 99,
                "fixTime": "2026-11-01T06:00:00Z",
                "serverTime": "2026-11-01T06:00:01Z",
                "latitude": -1.2650,
                "longitude": -78.6250,
                "speed": 30.0,  # 30 knots = 55.56 km/h
                "altitude": 2575.0,
                "valid": True,
                "protocol": "osmand",
            },
        ]

        mock_client = MagicMock()
        mock_client.get_positions.return_value = mock_positions

        model_cls = type(self.sync_service)
        with patch.object(
            model_cls, "_get_traccar_client", return_value=mock_client
        ):
            # 1. First synchronization pass: creates 1 record
            created_first = self.sync_service.sync_vehicle_positions(
                self.vehicle
            )
            self.assertEqual(created_first, 1)
            self.assertEqual(len(self.vehicle.position_ids), 1)

            # Check vehicle last telemetry update (converted to km/h)
            self.assertAlmostEqual(self.vehicle.last_gps_latitude, -1.2650)
            self.assertAlmostEqual(self.vehicle.last_gps_longitude, -78.6250)
            # 30 knots * 1.852 = 55.56 km/h
            self.assertAlmostEqual(
                self.vehicle.last_gps_speed, 55.56, places=1
            )
            # Check real source tagging because vehicle is accredited
            self.assertEqual(self.vehicle.position_ids[0].source, "real")

            # 2. Second pass: creates 0 records (idempotency & deduplication)
            created_second = self.sync_service.sync_vehicle_positions(
                self.vehicle
            )
            self.assertEqual(created_second, 0)
            self.assertEqual(len(self.vehicle.position_ids), 1)

    def test_simulated_vehicle_source_classification(self):
        """Verify that simulated vehicles tag telemetries as simulated."""
        sim_vehicle = self.env["fleet.vehicle"].create(
            {
                "model_id": self.vehicle.model_id.id,
                "license_plate": "SIM-9999",
                "traccar_device_id": 199,
                "traccar_unique_id": "SIM-BUS-199",
                "is_simulated": True,
            }
        )
        mock_positions = [
            {
                "id": 201,
                "deviceId": 199,
                "fixTime": "2026-11-01T07:00:00Z",
                "latitude": -1.2700,
                "longitude": -78.6300,
                "speed": 10.0,
                "valid": True,
            }
        ]
        mock_client = MagicMock()
        mock_client.get_positions.return_value = mock_positions

        model_cls = type(self.sync_service)
        with patch.object(
            model_cls, "_get_traccar_client", return_value=mock_client
        ):
            self.sync_service.sync_vehicle_positions(sim_vehicle)
            self.assertEqual(len(sim_vehicle.position_ids), 1)
            self.assertEqual(sim_vehicle.position_ids[0].source, "simulated")

    def test_unaccredited_vehicle_is_tagged_simulated(self):
        """No GPS position can be real if origin is not accredited."""
        unaccredited_vehicle = self.env["fleet.vehicle"].create(
            {
                "model_id": self.vehicle.model_id.id,
                "license_plate": "UNACC-01",
                "traccar_device_id": 399,
                "traccar_unique_id": "UNACC-BUS-399",
                "is_physical_accredited": False,
                "is_simulated": False,
            }
        )
        mock_positions = [
            {
                "id": 301,
                "deviceId": 399,
                "fixTime": "2026-11-01T08:00:00Z",
                "latitude": -1.2600,
                "longitude": -78.6200,
                "speed": 15.0,
                "valid": True,
            }
        ]
        mock_client = MagicMock()
        mock_client.get_positions.return_value = mock_positions

        model_cls = type(self.sync_service)
        with patch.object(
            model_cls, "_get_traccar_client", return_value=mock_client
        ):
            self.sync_service.sync_vehicle_positions(unaccredited_vehicle)
            self.assertEqual(len(unaccredited_vehicle.position_ids), 1)
            self.assertEqual(
                unaccredited_vehicle.position_ids[0].source, "unverified"
            )

    def test_mock_attributes_tagged_simulated(self):
        """Positions reporting mock=True attributes are tagged simulated."""
        mock_positions = [
            {
                "id": 401,
                "deviceId": 99,
                "fixTime": "2026-11-01T09:00:00Z",
                "latitude": -1.2650,
                "longitude": -78.6250,
                "speed": 20.0,
                "valid": True,
                "attributes": {"mock": True},
            }
        ]
        mock_client = MagicMock()
        mock_client.get_positions.return_value = mock_positions

        model_cls = type(self.sync_service)
        with patch.object(
            model_cls, "_get_traccar_client", return_value=mock_client
        ):
            self.sync_service.sync_vehicle_positions(self.vehicle)
            pos = self.vehicle.position_ids.filtered(
                lambda p: p.traccar_position_id == 401
            )
            self.assertEqual(len(pos), 1)
            self.assertEqual(pos.source, "simulated")

    def test_gps_connection_status_computation(self):
        """Test status transitions (unlinked, offline, online)."""
        unlinked_vehicle = self.env["fleet.vehicle"].create(
            {
                "model_id": self.vehicle.model_id.id,
                "license_plate": "XYZ-9999",
                "traccar_device_id": False,
                "traccar_unique_id": False,
            }
        )
        unlinked_vehicle._compute_gps_status()
        self.assertEqual(unlinked_vehicle.gps_connection_status, "unlinked")

        # Linked but never reported: waiting for the first fix, not "offline".
        self.vehicle._compute_gps_status()
        self.assertEqual(self.vehicle.gps_connection_status, "waiting")

    def _generate_id(self, vehicle, mock_client):
        with patch.object(
            type(self.sync_service), "_get_traccar_client", return_value=mock_client
        ):
            vehicle.action_generate_secure_unique_id()

    def test_generate_secure_unique_id(self):
        """Test unique ID generation with 128 bits of entropy (RF-08)."""
        mock_client = MagicMock()
        self._generate_id(self.vehicle, mock_client)
        self.assertTrue(self.vehicle.traccar_unique_id.startswith("GRX-"))
        self.assertEqual(len(self.vehicle.traccar_unique_id), 36)
        # An already linked device is rebound to the new identifier.
        mock_client.update_device.assert_called_once_with(
            99, self.vehicle.name, self.vehicle.traccar_unique_id
        )
        mock_client.create_device.assert_not_called()

    def test_generate_id_registers_new_traccar_device(self):
        """Without a linked device, Traccar gets a new one so positions are accepted."""
        self.vehicle.traccar_device_id = False
        mock_client = MagicMock()
        mock_client.create_device.return_value = {"id": 321}
        self._generate_id(self.vehicle, mock_client)
        mock_client.create_device.assert_called_once_with(
            self.vehicle.name, self.vehicle.traccar_unique_id
        )
        self.assertEqual(self.vehicle.traccar_device_id, 321)

    def test_generate_id_survives_traccar_outage(self):
        """A Traccar outage must not block identifier generation."""
        self.vehicle.traccar_device_id = False
        mock_client = MagicMock()
        mock_client.create_device.side_effect = TraccarConnectionError("down")
        self._generate_id(self.vehicle, mock_client)
        self.assertTrue(self.vehicle.traccar_unique_id.startswith("GRX-"))
        self.assertFalse(self.vehicle.traccar_device_id)

    def test_traccar_device_uniqueness_constraint(self):
        """RF-08: No two active vehicles can share Traccar device bindings."""
        with self.assertRaises(ValidationError):
            self.env["fleet.vehicle"].create(
                {
                    "model_id": self.vehicle.model_id.id,
                    "license_plate": "CLASH-01",
                    "traccar_device_id": 99,
                    "traccar_unique_id": "DISTINCT-UNIQUE-ID",
                }
            )

        with self.assertRaises(ValidationError):
            self.env["fleet.vehicle"].create(
                {
                    "model_id": self.vehicle.model_id.id,
                    "license_plate": "CLASH-02",
                    "traccar_device_id": 555,
                    "traccar_unique_id": "TEST-BUS-99",
                }
            )
