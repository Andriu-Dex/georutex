"""Regression tests for the independent MCS-04 scenario bank."""

import pytest

from odoo.addons.uta_transport_monitor.domain.incident_benchmark import (
    build_labeled_cases,
    dataset_fingerprint,
    run_incident_benchmark,
)
from odoo.addons.uta_transport_monitor.domain.metrics import (
    calculate_mcs04_incident_detection,
)


@pytest.mark.unit
def test_incident_bank_labels_and_tracks_are_fixed():
    cases = build_labeled_cases()
    labels = {
        "on_time": None,
        "late": "delay",
        "missed_stop": "stop_omitted",
        "deviation": "route_deviation",
        "gps_loss": "gps_loss",
        "incomplete": "incomplete",
    }
    assert {case["case_id"]: case["expected_incident"] for case in cases} == {
        f"{scenario}-{seed}": label
        for scenario, label in labels.items()
        for seed in range(5)
    }
    assert len(cases) == 30
    assert dataset_fingerprint(cases) == (
        "a50ab37f5d3a81a6f403cafbf8f593f566ce843bea9d26caff2580a899799308"
    )


@pytest.mark.unit
def test_incident_benchmark_reports_observed_classifications():
    result = run_incident_benchmark()
    secondary = result["secondary"]
    assert result["numerator"] == 134
    assert result["sample_size"] == result["denominator"] == 143
    assert secondary["scenario_count"] == 30
    assert secondary["confusion_matrix"] == {"vp": 25, "vn": 109, "fp": 9, "fn": 0}
    assert secondary["indeterminate_count"] == 7
    assert secondary["precision_pct"] == 73.53
    assert secondary["recall_pct"] == 100.0
    by_type = secondary["by_incident_type"]
    assert by_type["gps_loss"]["counts"]["vp"] == 5
    assert by_type["incomplete"]["counts"]["vp"] == 5
    assert by_type["route_deviation"]["counts"]["fp"] == 5
    assert by_type["stop_omitted"]["counts"]["fp"] == 4
    assert by_type["stop_omitted"]["indeterminate_count"] == 7


@pytest.mark.unit
def test_indeterminate_detection_is_excluded_and_reported():
    result = calculate_mcs04_incident_detection([{
        "case_id": "unknown",
        "incident_type": "stop_omitted",
        "expected_has_incident": False,
        "detected_has_incident": None,
    }])
    assert result["is_na"]
    assert result["sample_size"] == 0
    assert result["secondary"]["confusion_matrix"]["vn"] == 0
    assert result["secondary"]["indeterminate_count"] == 1
    assert result["secondary"]["precision_pct"] is None
