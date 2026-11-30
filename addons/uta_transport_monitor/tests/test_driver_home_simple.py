"""Native tests for the mobile driver home and incident submission."""

from datetime import datetime, timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests.common import TransactionCase, tagged

from .test_trip_auto_progress import GeofenceTripFixture


@tagged("post_install", "-at_install", "transport_driver_home_simple")
class TestDriverHomeSimple(GeofenceTripFixture, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.other_driver = cls._create_driver("driver_home_other")

    def _schedule_trip(self, driver, start):
        trip = self.env["transport.trip"].create({
            "vehicle_id": self.vehicle.id,
            "driver_user_id": driver.id,
            "route_id": self.version.route_id.id,
            "route_version_id": self.version.id,
            "scheduled_start_utc": start,
        })
        trip.action_schedule()
        return trip

    def _home(self, now, driver=None):
        with patch.object(fields.Datetime, "now", return_value=now):
            return self.env["transport.trip"].with_user(driver or self.driver).get_driver_home_data()

    def _incident(self, trip=None, **values):
        return self.env["transport.incident"].create({
            "trip_id": (trip or self.trip).id,
            "source": "automatic",
            "incident_type": "delay_start",
            "description": "Detected delayed departure.",
            **values,
        })

    def test_empty_when_only_other_drivers_have_upcoming_trips(self):
        home = self._home(self.trip.scheduled_start_utc, self.other_driver)
        self.assertEqual(home["hero"]["mode"], "none")
        self.assertFalse(home["hero"]["trip"])
        self.assertEqual(home["hero"]["today"], [])
        self.assertEqual(home["trips"], [])

    def test_next_is_earliest_owned_trip_on_or_after_local_today(self):
        start = self.trip.scheduled_start_utc
        self._schedule_trip(self.driver, start - timedelta(days=1))
        self._schedule_trip(self.other_driver, start - timedelta(hours=1))
        tomorrow = self._schedule_trip(self.driver, start + timedelta(days=1))

        home = self._home(start - timedelta(minutes=25))
        self.assertEqual(home["hero"]["mode"], "next")
        trip = home["hero"]["trip"]
        self.assertEqual(trip["id"], self.trip.id)
        self.assertEqual(trip["planned_start_local"], "08:00")
        self.assertEqual(trip["date_label"], "Hoy")
        self.assertEqual(trip["starts_in_s"], 1500)
        self.assertTrue(trip["can_start"])
        self.assertEqual([item["id"] for item in home["hero"]["today"]], [self.trip.id])
        self.assertEqual(self._home(start + timedelta(minutes=1))["hero"]["trip"]["starts_in_s"], -60)

        before_midnight = datetime(2026, 1, 6, 4, 59)
        self.assertEqual(self._home(before_midnight)["hero"]["trip"]["id"], self.trip.id)
        next_day = self._home(before_midnight + timedelta(minutes=1))
        self.assertEqual(next_day["hero"]["trip"]["id"], tomorrow.id)

    def test_active_trip_takes_priority_and_reuses_timeline(self):
        start = self.trip.scheduled_start_utc
        self._schedule_trip(self.driver, start + timedelta(days=1))
        self._ingest(self._fix(start, -1.270), self._fix(start + timedelta(minutes=5), -1.264))
        hero = self._home(start + timedelta(minutes=5))["hero"]
        timeline = self.trip.get_live_timeline()
        self.assertEqual(hero["mode"], "in_progress")
        self.assertEqual(hero["trip"]["id"], self.trip.id)
        self.assertFalse(hero["trip"]["can_start"])
        self.assertEqual(hero["progress"], timeline["progress"])
        self.assertEqual(hero["off_route"], timeline["progress"]["off_route"])
        self.assertEqual(hero["next_stop"], {"name": "Checkpoint 2", "planned_local": "08:11"})
        self.assertEqual(self._home(start, self.other_driver)["hero"]["mode"], "none")

    def test_manual_start_availability_and_transition_match(self):
        start = self.trip.scheduled_start_utc
        other_trip = self._schedule_trip(self.other_driver, start - timedelta(hours=1))
        other_trip.action_start()
        hero = self._home(start)["hero"]
        self.assertEqual(hero["trip"]["id"], self.trip.id)
        self.assertFalse(hero["trip"]["can_start"])
        with self.assertRaises(UserError):
            self.trip.with_user(self.driver).action_driver_transition_trip(self.trip.id, "start")

    def test_pending_list_omits_manual_submitted_and_foreign_incidents(self):
        own = self._incident()
        self._incident(source="manual")
        self._incident(justification_submitted_at=self.trip.scheduled_start_utc)
        self._incident(state="confirmed")
        other_trip = self._schedule_trip(
            self.other_driver, self.trip.scheduled_start_utc + timedelta(hours=2)
        )
        self._incident(other_trip)

        pending = self._home(self.trip.scheduled_start_utc)["hero"]["pending_justifications"]
        self.assertEqual(pending["count"], 1)
        self.assertEqual([item["id"] for item in pending["items"]], [own.id])
        self.assertEqual(pending["items"][0]["trip_code"], self.trip.name)

    def test_quick_submission_accepts_optional_notes_and_stays_pending(self):
        incident = self._incident()
        wizard = self.env["transport.incident.justify.wizard"].with_user(self.driver)
        labels = dict(wizard._fields["justification_category"]._description_selection(wizard.env))
        self.assertTrue(incident.with_user(self.driver).submit_quick_justification("weather", ""))
        self.assertEqual(incident.justification_notes, f"[{labels['weather']}]")
        self.assertEqual(incident.justification_submitted_by, self.driver)
        self.assertTrue(incident.justification_submitted_at)
        self.assertEqual(incident.state, "pending")
        self.assertFalse(incident.reviewed_by)
        with self.assertRaises(AccessError):
            incident.with_user(self.driver).write({"state": "justified"})
        hero = self._home(self.trip.scheduled_start_utc)["hero"]
        self.assertEqual(hero["pending_justifications"]["count"], 0)

    def test_quick_other_requires_nonblank_notes(self):
        incident = self._incident().with_user(self.driver)
        with self.assertRaises(UserError):
            incident.submit_quick_justification("other", "   ")
        self.assertFalse(incident.justification_submitted_at)
        self.assertTrue(incident.submit_quick_justification("other", " Road obstruction "))
        self.assertTrue(incident.justification_notes.endswith("] Road obstruction"))

    def test_quick_submission_refuses_other_drivers_incidents(self):
        incident = self._incident()
        with self.assertRaises(AccessError):
            incident.with_user(self.other_driver).submit_quick_justification("weather", "")
        self.assertFalse(incident.justification_submitted_at)

    def test_quick_submission_refuses_an_already_submitted_incident(self):
        incident = self._incident().with_user(self.driver)
        incident.submit_quick_justification("weather", "First report")
        with self.assertRaises(UserError):
            incident.submit_quick_justification("mechanical", "Replacement")
        self.assertTrue(incident.justification_notes.endswith("] First report"))
        self.assertEqual(incident.state, "pending")

    def test_quick_submission_refuses_a_closed_incident(self):
        incident = self._incident(state="confirmed").with_user(self.driver)
        with self.assertRaises(UserError):
            incident.submit_quick_justification("weather", "")
        self.assertFalse(incident.justification_submitted_at)

    # --- Driver write whitelist (regression for review-field and evidence tampering) ---

    def test_driver_cannot_fill_review_fields_or_revert_resolved_incidents(self):
        incident = self._incident()
        as_driver = incident.with_user(self.driver)
        for vals in (
            {"reviewed_by": self.driver.id},
            {"review_notes": "Aprobado por mí"},
            {"state": "confirmed"},
            {"state": "justified"},
        ):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                as_driver.write(vals)
        incident.state = "rejected"
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            as_driver.write({"state": "pending"})

    def test_driver_cannot_tamper_with_automatic_incident_evidence(self):
        as_driver = self._incident().with_user(self.driver)
        for vals in (
            {"incident_type": "weather"},
            {"severity": "low"},
            {"source": "manual"},
            {"latitude": -1.0},
        ):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                as_driver.write(vals)

    def test_driver_cannot_submit_justification_as_someone_else(self):
        as_driver = self._incident().with_user(self.driver)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            as_driver.write({
                "justification_notes": "x",
                "justification_submitted_by": self.other_driver.id,
            })

    def test_driver_reports_manual_incident_and_edits_it_before_review(self):
        Incident = self.env["transport.incident"].with_user(self.driver)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            Incident.create({"trip_id": self.trip.id, "source": "automatic", "incident_type": "other"})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            Incident.create({"trip_id": self.trip.id, "incident_type": "other", "state": "justified"})
        report = Incident.create({"trip_id": self.trip.id, "incident_type": "other", "description": "Vía cerrada"})
        report.write({"description": "Vía cerrada por obras"})
        self.assertEqual(report.description, "Vía cerrada por obras")
        report.submit_quick_justification("road_block", "")
        self.assertEqual(report.state, "pending")
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            report.write({"description": "Cambio después de enviar"})

    def test_driver_cannot_write_submission_fields_directly(self):
        as_driver = self._incident().with_user(self.driver)
        for vals in (
            {"justification_submitted_at": fields.Datetime.now()},
            {"justification_submitted_by": self.driver.id},
            {"justification_submitted_at": False},
        ):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                as_driver.write(vals)

    def test_driver_create_rejects_context_default_bypass(self):
        Incident = self.env["transport.incident"].with_user(self.driver)
        base = {"trip_id": self.trip.id, "incident_type": "other"}
        for context in (
            {"default_source": "automatic"},
            {"default_state": "justified"},
            {"default_reviewed_by": self.driver.id},
            {"default_justification_submitted_by": self.other_driver.id},
        ):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                Incident.with_context(**context).create(dict(base))
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            Incident.create(dict(base, justification_submitted_by=self.driver.id))

    def test_driver_justification_is_write_once(self):
        incident = self._incident()
        as_driver = incident.with_user(self.driver)
        as_driver.submit_quick_justification("road_block", "")
        self.assertEqual(incident.justification_submitted_by, self.driver)
        with self.assertRaises(UserError), self.env.cr.savepoint():
            as_driver.submit_quick_justification("weather", "")
        wizard = self.env["transport.incident.justify.wizard"].with_user(self.driver).create({
            "incident_id": incident.id,
            "trip_id": incident.trip_id.id,
            "justification_category": "other",
            "justification_notes": "Segundo intento",
        })
        with self.assertRaises(UserError), self.env.cr.savepoint():
            wizard.action_confirm_justification()
