"""Exercise the one-click demo and its cleanup through Odoo."""

from datetime import datetime, timedelta, timezone
import json
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged

from ..domain.geo import haversine_distance
from ..integrations import osmand_sender
from ..services import trip_simulation_service
from ..services.gps_sync import TransportGpsSyncService


@tagged("post_install", "-at_install", "transport_demo_wizard")
class TestDemoWizard(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.base = cls.env["transport.route"].create({
            "name": "Demo Base Route", "code": "DEMO-BASE-TEST",
            "origin_name": "Origin", "destination_name": "Destination",
        })
        cls.base_version = cls.env["transport.route.version"].create({
            "route_id": cls.base.id,
            "version_number": 1,
            "reference_polyline": json.dumps({"type": "LineString", "coordinates": [
                [-78.62, -1.27], [-78.62, -1.26], [-78.62, -1.23],
            ]}),
            "stop_radius_m": 35,
            "route_corridor_m": 120,
            "lateness_tolerance_s": 60,
            "geo_accuracy_max_m": 55,
            "gps_gap_threshold_s": 100,
            "stop_ids": [(0, 0, {
                "name": f"Stop {index}", "sequence": index * 10,
                "latitude": -1.27 + index * 0.013, "longitude": -78.62,
                "planned_offset_seconds": index * 200,
            }) for index in range(4)],
        })
        cls.base_version.action_approve()
        brand = cls.env["fleet.vehicle.model.brand"].create({"name": "Wizard Brand"})
        model = cls.env["fleet.vehicle.model"].create({
            "name": "Wizard Vehicle", "brand_id": brand.id,
        })
        cls.manager = cls._create_user("demo_wizard_manager", "manager")
        cls.driver = cls._create_user("demo_wizard_driver", "driver")
        cls.vehicle = cls.env["fleet.vehicle"].create({
            "model_id": model.id, "license_plate": "DEMO-WIZARD-1",
            "driver_id": cls.driver.partner_id.id,
            "traccar_device_id": 16375, "traccar_unique_id": "test-demo-wizard",
        })
        cls.wizard = cls.env["transport.demo.wizard"].with_user(cls.manager).create({
            "vehicle_id": cls.vehicle.id, "base_route_id": cls.base.id,
            "scenario": "deviation",
        })

    @classmethod
    def _create_user(cls, login, role):
        group = cls.env.ref(f"uta_transport_monitor.group_transport_{role}")
        return cls.env["res.users"].create({
            "name": login, "login": login, "groups_id": [(6, 0, group.ids)],
        })

    def test_creates_and_reuses_approved_version(self):
        service = self.env["transport.trip.simulation.service"].with_user(self.manager)
        version = service._get_or_create_demo_version(self.base, 2.0)
        self.assertEqual(version.state, "approved")
        self.assertEqual(version.route_id.code, f"DEMO-{self.base.code}")
        self.assertEqual(version.route_id.current_version_id, version)
        self.assertEqual(version, service._get_or_create_demo_version(self.base, 2.0))
        longer = service._get_or_create_demo_version(self.base, 3.0)
        self.assertEqual(longer.route_id, version.route_id)
        self.assertNotEqual(longer, version)
        self.assertEqual(service._get_or_create_demo_version(self.base, 2.0), version)
        for field in (
            "stop_radius_m", "route_corridor_m", "lateness_tolerance_s",
            "geo_accuracy_max_m", "gps_gap_threshold_s",
        ):
            self.assertEqual(version[field], self.base_version[field])

        stops = version.stop_ids.sorted("sequence")
        self.assertEqual(stops.mapped("stop_type"), ["origin", "checkpoint", "checkpoint", "destination"])
        self.assertEqual(stops.mapped("planned_offset_seconds"), [0, 96, 192, 288])
        self.assertTrue(all(stops.mapped("required")))
        for index, stop in enumerate(stops):
            self.assertAlmostEqual(
                haversine_distance(-1.27, -78.62, stop.latitude, stop.longitude),
                index * 2000 / 3, delta=0.2,
            )

    def test_opens_trip_and_passes_scenario_to_live_simulation(self):
        now = datetime(2026, 11, 25, 14)
        with (
            patch.object(fields.Datetime, "now", return_value=now) as clock,
            patch.object(osmand_sender, "send_position") as sender,
            patch.object(TransportGpsSyncService, "_get_traccar_client") as client,
            patch.object(trip_simulation_service, "build_track", wraps=trip_simulation_service.build_track) as build,
        ):
            frames = []

            def receive(unique_id, *, latitude, longitude, timestamp, speed, accuracy, bearing):
                when = datetime.fromtimestamp(timestamp, timezone.utc)
                frames.append({
                    "deviceId": self.vehicle.traccar_device_id,
                    "fixTime": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "latitude": latitude, "longitude": longitude,
                    "speed": speed, "accuracy": accuracy, "valid": True,
                    "protocol": "osmand", "attributes": {"simulated": True},
                })

            def get_positions(*, device_id, from_time, to_time):
                return [
                    frame for frame in frames
                    if frame["deviceId"] == device_id and from_time <= frame["fixTime"] <= to_time
                ]

            sender.side_effect = receive
            client.return_value.get_positions.side_effect = get_positions
            action = self.wizard.action_start_demo()
            self.assertEqual(action["res_model"], "transport.trip")
            trip = self.env["transport.trip"].with_user(self.manager).browse(action["res_id"])
            self.assertEqual(trip.state, "scheduled")
            self.assertEqual(trip.source_type, "simulated")
            self.assertEqual(trip.simulation_batch, "DEMO")
            self.assertEqual(trip.driver_user_id, self.driver)
            self.assertEqual(trip.live_simulation_state, "running")
            self.assertEqual(build.call_args.args[4], "deviation")
            sender.assert_not_called()
            clock.return_value = trip.live_simulation_started_at
            trip.action_live_refresh()
            sender.assert_called_once()
            client.assert_called()
            self.assertEqual(trip.state, "in_progress")
            with self.assertRaises(UserError), self.env.cr.savepoint():
                self.wizard.action_start_demo()
            for seconds in range(30, 331, 30):
                clock.return_value = trip.live_simulation_started_at + timedelta(seconds=seconds)
                trip.action_live_refresh()
            self.assertEqual(trip.state, "completed")
            self.assertTrue(trip.evaluation_ids)
            self.assertIn("route_deviation", trip.incident_ids.mapped("incident_type"))
            self.assertEqual(set(trip.position_ids.mapped("source")), {"simulated"})

    def test_non_manager_cannot_start_or_cleanup(self):
        wizard = self.wizard.with_user(self.driver)
        with self.assertRaises(AccessError):
            wizard.action_start_demo()
        with self.assertRaises(AccessError):
            wizard.action_cleanup_demo()
        with self.assertRaises(AccessError):
            self.env["transport.demo.wizard"].with_user(self.driver).create({})

    def test_cleanup_preserves_other_trips_and_running_demo(self):
        Trip = self.env["transport.trip"]
        values = {
            "vehicle_id": self.vehicle.id,
            "route_id": self.base.id,
            "route_version_id": self.base_version.id,
            "scheduled_start_utc": datetime(2026, 11, 25, 14),
            "source_type": "simulated",
        }
        demo, other, cleanup_protected, real = Trip.create([
            dict(values, simulation_batch="DEMO"),
            dict(values, simulation_batch="OTHER"),
            dict(values, simulation_batch="DEMO", live_simulation_state="running"),
            dict(values, simulation_batch="DEMO", source_type="real"),
        ])
        demo.action_schedule()
        visits = demo.stop_visit_ids
        position = self.env["transport.vehicle.position"].create({
            "trip_id": demo.id, "vehicle_id": self.vehicle.id, "source": "simulated",
            "latitude": -1.27, "longitude": -78.62, "fix_time": demo.scheduled_start_utc,
        })
        incident = self.env["transport.incident"].create({"trip_id": demo.id})
        evaluation = self.env["transport.trip.evaluation"].create({"trip_id": demo.id})
        result = self.wizard.action_cleanup_demo()
        self.assertIn("1", result["params"]["message"])
        for record in (demo, visits, position, incident, evaluation):
            self.assertFalse(record.exists())
        self.assertEqual((other | cleanup_protected | real).exists(), other | cleanup_protected | real)
