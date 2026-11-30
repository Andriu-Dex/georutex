"""Native tests for the live trip timeline and deviation notifications."""

import json
from datetime import timedelta

from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, tagged

from .test_trip_auto_progress import GeofenceTripFixture


@tagged("post_install", "-at_install", "transport_live_timeline")
class TestLiveTimeline(GeofenceTripFixture, TransactionCase):

    def test_scheduled_timeline_only_contains_planned_events(self):
        start = self.trip.scheduled_start_utc
        # A fix may be associated before the scheduled trip enters its geofence.
        self._ingest(self._fix(start, -1.264))
        timeline = self.trip.get_live_timeline()
        json.dumps(timeline)
        self.assertEqual(timeline["state"], "scheduled")
        self.assertEqual([e["kind"] for e in timeline["events"]], ["scheduled"] + ["stop"] * 4)
        self.assertEqual(timeline["events"][0]["planned_local"], "08:00:00")
        self.assertTrue(all(e["status"] == "pending" for e in timeline["events"][1:]))
        self.assertEqual(timeline["progress"]["stops_reached"], 0)

    def test_live_timeline_shows_arrivals_and_pending_stops(self):
        start = self.trip.scheduled_start_utc
        self._ingest(self._fix(start, -1.270), self._fix(start + timedelta(seconds=300), -1.264))
        timeline = self.trip.get_live_timeline()
        self.assertEqual(timeline["state"], "in_progress")
        self.assertIn("started", [e["kind"] for e in timeline["events"]])
        self.assertIn("gps_gap", [e["kind"] for e in timeline["events"]])
        stops = [e for e in timeline["events"] if e["kind"] == "stop"]
        self.assertEqual([e["status"] for e in stops], ["ok", "ok", "pending", "pending"])
        self.assertEqual(stops[1]["time_local"], "08:05:00")
        self.assertEqual(timeline["progress"], {
            "stops_reached": 2, "stops_total": 4, "route_percent": 30, "off_route": False,
        })
        self.assertFalse(self.trip.evaluation_ids)
        self.assertEqual(self.trip.with_user(self.driver).get_live_timeline(), timeline)

    def test_confirmed_deviation_notifies_once_even_after_read(self):
        manager = self.env["res.users"].create({
            "name": "Timeline Manager",
            "login": "timeline_manager",
            "groups_id": [(6, 0, [self.env.ref("uta_transport_monitor.group_transport_manager").id])],
        })
        self.trip.source_type = "simulated"
        start = self.trip.scheduled_start_utc
        first = self._fix(start + timedelta(seconds=20), -1.268, longitude=-78.61)
        second = self._fix(start + timedelta(seconds=40), -1.266, longitude=-78.61)
        third = self._fix(start + timedelta(seconds=60), -1.264, longitude=-78.61)

        def alerts(user):
            return self.env["transport.notification"].search([
                ("user_id", "=", user.id),
                ("res_id", "=", self.trip.id),
                ("dedup_key", "=like", "live_deviation:%"),
            ])

        self._ingest(self._fix(start, -1.270), first)
        self.assertFalse(alerts(manager))
        self.assertTrue(self.trip.get_live_timeline()["progress"]["off_route"])
        self._ingest(second)
        notification = alerts(manager)
        self.assertEqual(len(notification), 1)
        self.assertEqual(notification.severity, "danger")
        self.assertEqual(notification.res_model, "transport.trip")
        self.assertTrue(notification.title.endswith("(simulado)"))
        self.assertIn("08:00:20", notification.message)
        self.assertEqual(len(alerts(self.driver)), 1)
        notification.is_read = True
        self.assertEqual(self._ingest(first, second), 0)
        self._ingest(third)
        self.assertEqual(alerts(manager), notification)
        self.assertFalse(self.trip.incident_ids)
        timeline = self.trip.get_live_timeline()
        deviations = [e for e in timeline["events"] if e["kind"] == "deviation"]
        self.assertEqual(len(deviations), 1)
        self.assertEqual(deviations[0]["time_local"], "08:00:20")
        map_data = self.trip.get_map_data()
        self.assertEqual(map_data["timeline"], timeline)
        self.assertEqual(map_data["deviation_ranges"], [
            ["2026-01-05 13:00:20", "2026-01-05 13:01:00"],
        ])

    def test_live_batch_can_confirm_and_close_deviation(self):
        start = self.trip.scheduled_start_utc
        self._ingest(
            self._fix(start, -1.270),
            self._fix(start + timedelta(seconds=20), -1.268, longitude=-78.61),
            self._fix(start + timedelta(seconds=40), -1.266, longitude=-78.61),
            self._fix(start + timedelta(seconds=60), -1.264),
        )
        timeline = self.trip.get_live_timeline()
        self.assertFalse(timeline["progress"]["off_route"])
        self.assertIn("deviation", [e["kind"] for e in timeline["events"]])
        self.assertEqual(self.env["transport.notification"].search_count([
            ("user_id", "=", self.driver.id),
            ("dedup_key", "=like", f"live_deviation:{self.trip.id}:%"),
        ]), 1)

    def test_history_import_does_not_notify(self):
        start = self.trip.scheduled_start_utc
        self._ingest(self._fix(start, -1.270))
        self._ingest(
            self._fix(start + timedelta(seconds=20), -1.268, longitude=-78.61),
            self._fix(start + timedelta(seconds=40), -1.266, longitude=-78.61),
            update_vehicle_state=False,
        )
        self.assertTrue(self.trip.get_live_timeline()["progress"]["off_route"])
        self.assertFalse(self.env["transport.notification"].search_count([
            ("dedup_key", "=like", f"live_deviation:{self.trip.id}:%"),
        ]))

    def test_completed_timeline_explains_finish_and_evaluation(self):
        start = self.trip.scheduled_start_utc
        end = start + timedelta(minutes=10)
        self._ingest(self._fix(start, -1.270), self._fix(end, -1.250))
        timeline = self.trip.get_live_timeline()
        self.assertEqual(timeline["state"], "completed")
        events = {event["kind"]: event for event in timeline["events"]}
        self.assertEqual(events["finished"]["time_local"], "08:10:00")
        # Same wording as the evaluation record, coloured by the verdict.
        evaluation = self.trip.evaluation_ids.sorted("id")[-1]
        self.assertEqual(events["evaluated"]["detail"], evaluation.evaluation_summary)
        self.assertEqual(events["evaluated"]["status"], "danger")
        self.assertEqual(timeline["progress"]["route_percent"], 100)

    def test_driver_cannot_read_another_drivers_timeline(self):
        other = self._create_driver("other_timeline_driver")
        with self.assertRaises(AccessError):
            self.trip.with_user(other).get_live_timeline()
