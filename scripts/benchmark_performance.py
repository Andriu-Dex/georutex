"""Measure GeoRutex server-side operations using the Odoo shell environment.

    docker exec -i georutex-odoo sh -c 'odoo shell -c /etc/odoo/odoo.conf --db_host="$HOST" --db_user="$USER" --db_password="$PASSWORD" -d georutex --no-http' < scripts/benchmark_performance.py

Each volume has one completed simulated trip on a dedicated route. The
benchmark measures ORM calls, excluding fixture creation, HTTP and map tiles.
ORM-cold samples clear the record cache; PostgreSQL and the connection stay warm.
Evaluation samples rerun the evaluation and include flushing its writes.
"""

import json
import platform
from datetime import datetime, timedelta, timezone
from math import ceil
from statistics import mean, median
from time import perf_counter
from uuid import uuid4


VOLUMES = (100, 1_000, 10_000)
WARM_REPETITIONS = 30
ORM_COLD_REPETITIONS = 5
TRIP_LIST_FIELDS = [
    "route_id", "name", "scheduled_start_utc", "scheduled_end_utc",
    "scheduled_duration_display", "vehicle_id", "driver_id", "route_version_id",
    "source_type", "evaluation_status", "state",
]


def create_trip(env, volume, label):
    start = datetime(2025, 1, 5, 13) + timedelta(days=volume // 100)
    longitude = -78.62
    checkpoints = [
        ("Origin", "origin", -1.270, 0),
        ("Checkpoint 1", "checkpoint", -1.264, 3_000),
        ("Checkpoint 2", "checkpoint", -1.256, 7_000),
        ("Destination", "destination", -1.250, 10_000),
    ]
    route = env["transport.route"].create({
        "name": label,
        "code": label,
        "origin_name": "Origin",
        "destination_name": "Destination",
    })
    version = env["transport.route.version"].create({
        "route_id": route.id,
        "version_number": 1,
        "reference_polyline": json.dumps([
            [longitude, latitude] for _, _, latitude, _ in checkpoints
        ]),
        "estimated_distance_m": 2_200,
        "gps_gap_threshold_s": 180,
    })
    env["transport.route.stop"].create([
        {
            "route_version_id": version.id,
            "sequence": sequence * 10,
            "name": name,
            "stop_type": stop_type,
            "latitude": latitude,
            "longitude": longitude,
            "planned_offset_seconds": offset,
        }
        for sequence, (name, stop_type, latitude, offset) in enumerate(checkpoints, start=1)
    ])
    version.action_approve()
    brand = env["fleet.vehicle.model.brand"].create({"name": label})
    model = env["fleet.vehicle.model"].create({"name": label, "brand_id": brand.id})
    vehicle = env["fleet.vehicle"].create({
        "model_id": model.id,
        "license_plate": label,
        "is_simulated": True,
        "gps_tracking_enabled": False,
    })
    trip = env["transport.trip"].create({
        "name": label,
        "vehicle_id": vehicle.id,
        "route_id": route.id,
        "route_version_id": version.id,
        "scheduled_start_utc": start,
        "source_type": "simulated",
        "simulation_batch": label,
    })
    trip.action_schedule()

    # Keep the duration fixed and timestamps unique at one-second precision.
    duration = checkpoints[-1][3]
    for first in range(0, volume, 1_000):
        env["transport.vehicle.position"].create([
            {
                "vehicle_id": vehicle.id,
                "trip_id": trip.id,
                "association_status": "associated",
                "source": "simulated",
                "protocol": "simulated",
                "fix_time": start + timedelta(seconds=duration * index // (volume - 1)),
                "latitude": -1.270 + 0.020 * index / (volume - 1),
                "longitude": longitude,
                "speed": 0.79,
                "accuracy": 5.0,
            }
            for index in range(first, min(first + 1_000, volume))
        ])
    trip.action_start()
    trip._complete_trip()
    trip.write({"manual_start_utc": False, "manual_end_utc": False})
    env.flush_all()
    return trip


def measure(operation, volume, cache, repetitions, call, prepare):
    samples = []
    for _ in range(repetitions):
        prepare()
        start = perf_counter()
        result = call()
        samples.append((perf_counter() - start) * 1_000)
        del result
    return {
        "operation": operation,
        "volume": volume,
        "cache": cache,
        "n": repetitions,
        "mean_ms": round(mean(samples), 3),
        "median_ms": round(median(samples), 3),
        "p95_ms": round(sorted(samples)[ceil(0.95 * repetitions) - 1], 3)
        if repetitions >= 30 else None,
        "max_ms": round(max(samples), 3),
    }


def benchmark_volume(env, volume, label):
    trip = create_trip(env, volume, label)
    route_id = trip.route_id.id
    filters = {"route_id": route_id, "source_type": "simulated"}
    domain = [("route_id", "=", route_id), ("source_type", "=", "simulated")]
    # Avoid consuming production evaluation reference numbers.
    evaluator = env["transport.trip.evaluation.service"].with_context(default_name=label)

    def evaluate():
        result = evaluator.evaluate_trip(trip)
        env.flush_all()
        return result

    evaluate()
    if trip.get_map_data()["position_count"] != volume:
        raise RuntimeError(f"Expected {volume} positions in the trip map payload")

    operations = {
        "trip_list": lambda: env["transport.trip"].search_read(domain, TRIP_LIST_FIELDS),
        "trip_map": trip.get_map_data,
        "live_timeline": trip.get_live_timeline,
        "dashboard_metrics": lambda: env["transport.metrics.service"].get_dashboard_metrics(filters),
        "evaluate_trip": evaluate,
    }
    for operation, call in operations.items():
        yield measure(operation, volume, "orm_cold", ORM_COLD_REPETITIONS, call, env.invalidate_all)
        call()
        yield measure(operation, volume, "warm", WARM_REPETITIONS, call, lambda: None)


def main(env):
    run_id = uuid4().hex[:10]
    try:
        results = [
            row
            for volume in VOLUMES
            for row in benchmark_volume(env, volume, f"BENCH-{run_id}-{volume}")
        ]
    finally:
        env.cr.rollback()

    print(f"{'Operation':<20} {'Volume':>7} {'Cache':>9} {'n':>3} "
          f"{'Median ms':>10} {'p95 ms':>10} {'Max ms':>10}")
    for row in results:
        p95 = "N/A" if row["p95_ms"] is None else f"{row['p95_ms']:.3f}"
        print(f"{row['operation']:<20} {row['volume']:>7} {row['cache']:>9} {row['n']:>3} "
              f"{row['median_ms']:>10.3f} {p95:>10} {row['max_ms']:>10.3f}")
    print("BENCH_JSON " + json.dumps({
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "platform": platform.platform(),
        "source_type": "simulated",
        "trips_per_volume": 1,
        "p95_method": "nearest_rank",
        "results": results,
    }, separators=(",", ":")), flush=True)


main(env)  # noqa: F821 (provided by Odoo shell)
