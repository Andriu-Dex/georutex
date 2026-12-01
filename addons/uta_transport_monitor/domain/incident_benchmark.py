"""Independent, deterministic labeled GPS scenarios for MCS-04."""

from datetime import datetime, timedelta
from hashlib import sha256
import json
from random import Random

from .evaluation import (
    detect_gps_gaps,
    detect_route_deviations,
    evaluate_stop_visits,
    evaluate_trip_actual_times,
    evaluate_trip_compliance,
)
from .metrics import calculate_mcs04_incident_detection
from .simulation import build_track


POLYLINE = [[-78.6200, -1.2700 + i * 0.004] for i in range(11)]
STOPS = [
    {"lat": -1.2700, "lon": -78.6200, "offset_s": 0, "stop_type": "origin"},
    {"lat": -1.2620, "lon": -78.6200, "offset_s": 360, "stop_type": "checkpoint"},
    {"lat": -1.2540, "lon": -78.6200, "offset_s": 720, "stop_type": "checkpoint"},
    {"lat": -1.2300, "lon": -78.6200, "offset_s": 1200, "stop_type": "destination"},
]
START = datetime(2026, 11, 2, 12)
DURATION_S = STOPS[-1]["offset_s"]
SEEDS = range(5)
LABELS = {
    "on_time": None,
    "late": "delay",
    "missed_stop": "stop_omitted",
    "deviation": "route_deviation",
    "gps_loss": "gps_loss",
    "incomplete": "incomplete",
}
INCIDENT_TYPES = tuple(label for label in LABELS.values() if label is not None)


def build_labeled_cases():
    """Generate tracks and attach expected labels before invoking any detector."""
    return [
        {
            "case_id": f"{scenario}-{seed}",
            "expected_incident": label,
            "positions": build_track(
                POLYLINE, STOPS, START, DURATION_S, scenario, Random(seed),
            ),
        }
        for scenario, label in LABELS.items()
        for seed in SEEDS
    ]


def dataset_fingerprint(cases):
    payload = json.dumps([POLYLINE, STOPS, cases], sort_keys=True, default=str)
    return sha256(payload.encode("utf-8")).hexdigest()


def evaluate_labeled_case(case):
    """Project real engine outputs onto the benchmark's incident categories."""
    stops = [
        {
            "latitude": stop["lat"],
            "longitude": stop["lon"],
            "stop_type": stop["stop_type"],
            "scheduled_at_utc": START + timedelta(seconds=stop["offset_s"]),
        }
        for stop in STOPS
    ]
    positions = case["positions"]
    times = evaluate_trip_actual_times(positions, stops[0], stops[-1])
    visits = evaluate_stop_visits(stops, positions)
    deviations = detect_route_deviations(positions, POLYLINE)
    gaps = detect_gps_gaps(positions)
    compliance = evaluate_trip_compliance(
        {
            **times,
            "scheduled_start_utc": START,
            "scheduled_end_utc": stops[-1]["scheduled_at_utc"],
            "position_count": times["valid_position_count"],
        },
        visits, deviations, gaps, {},
    )
    delayed = (
        compliance["start_punctuality"] == "late"
        or compliance["arrival_punctuality"] == "late"
        or compliance["stops_late"] > 0
    )
    missed = any(visit["required"] and visit["status"] == "missed" for visit in visits)
    detected = {
        "delay": delayed,
        "stop_omitted": missed,
        "route_deviation": bool(deviations),
        "gps_loss": bool(gaps),
        "incomplete": compliance["integrity_status"] == "incomplete",
    }
    # Unobserved required stops cannot establish a negative omission result.
    if not missed and compliance["stops_indeterminate"]:
        detected["stop_omitted"] = None
    return [
        {
            "case_id": case["case_id"],
            "incident_type": incident_type,
            "expected_has_incident": case["expected_incident"] == incident_type,
            "detected_has_incident": detected[incident_type],
        }
        for incident_type in INCIDENT_TYPES
    ]


def run_incident_benchmark():
    cases = build_labeled_cases()
    fingerprint = dataset_fingerprint(cases)
    result = calculate_mcs04_incident_detection(
        [row for case in cases for row in evaluate_labeled_case(case)],
        source_type="simulated",
        period="Banco simulado de regresión",
        rule_version="v1.0",
    )
    result["secondary"].update({
        "scenario_count": len(cases),
        "dataset_sha256": fingerprint,
    })
    return result
