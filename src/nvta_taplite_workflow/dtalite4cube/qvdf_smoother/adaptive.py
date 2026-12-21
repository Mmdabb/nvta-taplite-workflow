"""Scenario-specific QVDF inputs derived from the final assignment."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, replace
from pathlib import Path

from .profile import QvdfInputs, QvdfScalars


REFERENCE_ROOT = Path(__file__).resolve().parents[1] / "resources" / "adaptive_speed_reference"
REFERENCE_MANIFEST = REFERENCE_ROOT / "manifest.json"
REFERENCE_TABLE = REFERENCE_ROOT / "base_assignment.npy"
MATCH_METHODS = {"EXACT_AB", "REPLACEMENT_PATH", "GEOMETRY"}
ANCHOR_FULL_WEIGHT_FRACTION = 0.2
ACTIVATION_MIN_DOC = 1.0
ACTIVATION_DOC_INCREASE = 0.2
ACTIVATION_CUTOFF = 0.75
ACTIVATION_SPEED_DROP = 0.1
NEW_LINK_SPEED_RATIO = 0.9


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def source_network_hashes(network_path: Path) -> dict[str, str] | None:
    from ..future_attribute_transfer import _resolve_network_path

    try:
        shape = _resolve_network_path(network_path)
    except FileNotFoundError:
        return None
    components = {
        path.suffix.lower(): path
        for path in shape.parent.iterdir()
        if path.is_file() and path.stem.casefold() == shape.stem.casefold()
    }
    required = (".shp", ".shx", ".dbf", ".prj")
    if any(suffix not in components for suffix in required):
        return None
    return {suffix: _digest(components[suffix]) for suffix in required}


def source_demand_hashes(demand_dir: Path, periods: list[str]) -> dict[str, list[str]]:
    """Use the same period filename convention as OMX conversion."""
    candidates = [
        path for path in demand_dir.iterdir()
        if path.is_file() and path.suffix.lower() == ".omx" and "transit" not in path.name.lower()
    ] if demand_dir.is_dir() else []
    return {
        period: sorted(_digest(path) for path in candidates if period.upper() in path.stem.upper())
        for period in periods
    }


def scenario_identity(
    network_path: Path,
    demand_dir: Path,
    periods: list[str],
    preflight: dict[str, dict],
    *,
    network_converted: bool,
    previous_manifest: Path,
    source_identity: dict | None = None,
) -> dict:
    """Compare source content and actual prepared assignment inputs to the base."""
    reference = json.loads(REFERENCE_MANIFEST.read_text(encoding="utf-8"))
    network = source_identity["network"] if source_identity is not None else source_network_hashes(network_path)
    demand = source_identity["demand"] if source_identity is not None else source_demand_hashes(demand_dir, periods)
    prepared_network = {}
    prepared_demand = {}
    period_bounds = {}
    for period in periods:
        info = preflight.get(period, {})
        files = info.get("files", {})
        prepared_network[period] = {
            name: files[name]["md5"] for name in ("link.csv", "node.csv") if name in files
        }
        prepared_demand[period] = {
            name: value["md5"]
            for name, value in files.items()
            if name not in {"link.csv", "node.csv", "mode_type.csv", "settings.csv"}
        }
        period_bounds[period] = info.get("period_bounds")

    network_matches = network == reference["network_sha256"]
    # An exact archive or a previously verified base conversion can also
    # identify a prepared-only run. The source reference is authoritative
    # when conversion actually ran.
    if not network_converted:
        # A matching source cannot establish what was actually converted. A
        # prior successful local run can attest the existing prepared files.
        previous = {}
        if previous_manifest.is_file():
            previous_run = json.loads(previous_manifest.read_text(encoding="utf-8"))
            if previous_run.get("status") == "PASS":
                previous = previous_run.get("adaptive_speed_profiles", {})
        archive_match = all(
            prepared_network[p] == reference["prepared_network_md5"].get(p)
            for p in periods
        )
        previous_match = (
            previous.get("network_matches_base") is True
            and previous.get("network_sha256") == reference["network_sha256"]
            and all(
                prepared_network[p] and prepared_network[p] == previous.get("prepared_network_md5", {}).get(p)
                for p in periods
            )
        )
        network_matches = (network_matches or network is None) and (archive_match or previous_match)

    demand_matches = {}
    for period in periods:
        expected = reference["prepared_demand_md5"].get(period, {})
        actual = prepared_demand[period]
        expected_csv = {name: digest for name, digest in expected.items() if name.endswith(".csv")}
        expected_bin = {name: digest for name, digest in expected.items() if name.endswith(".bin")}
        actual_matches = bool(actual) and actual.keys() in (expected_csv.keys(), expected_bin.keys()) and all(
            digest == expected.get(name) for name, digest in actual.items()
        )
        source_matches = not demand[period] or demand[period] == [reference["demand_sha256"].get(period)]
        bounds_match = period_bounds[period] == reference["period_bounds"].get(period)
        demand_matches[period] = actual_matches and source_matches and bounds_match

    return {
        "schema_version": 1,
        "enabled": not (network_matches and all(demand_matches.values())),
        "network_matches_base": network_matches,
        "demand_matches_base": demand_matches,
        "network_sha256": network,
        "demand_sha256": demand,
        "prepared_network_md5": prepared_network,
        "prepared_demand_md5": prepared_demand,
        "period_bounds": period_bounds,
        "reference_sha256": reference["table_sha256"],
        "parameters": {
            "anchor_change_full_weight_fraction": ANCHOR_FULL_WEIGHT_FRACTION,
            "activation_min_doc": ACTIVATION_MIN_DOC,
            "activation_min_doc_increase": ACTIVATION_DOC_INCREASE,
            "activation_cutoff_free_speed_fraction": ACTIVATION_CUTOFF,
            "activation_min_normalized_speed_drop": ACTIVATION_SPEED_DROP,
            "activation_new_link_max_normalized_speed": NEW_LINK_SPEED_RATIO,
        },
    }


@dataclass(frozen=True)
class BasePeriod:
    speed: float
    doc: float
    free_speed: float


class BaseAssignment:
    """A compact read-only array plus the accepted network-transfer crosswalk."""

    def __init__(self, crosswalk: Path | None):
        import csv
        import numpy as np

        self.table = np.load(REFERENCE_TABLE, mmap_mode="r", allow_pickle=False)
        self.keys = np.ascontiguousarray(self.table["packed_key"])
        if _digest(REFERENCE_TABLE) != json.loads(REFERENCE_MANIFEST.read_text(encoding="utf-8"))["table_sha256"]:
            raise ValueError("The packaged base assignment reference checksum is invalid")
        self.lineage = {}
        self.has_crosswalk = crosswalk is not None
        if crosswalk is not None:
            with crosswalk.open(newline="", encoding="utf-8-sig") as stream:
                for row in csv.DictReader(stream):
                    key = (int(row["future_a"]), int(row["future_b"]))
                    if row["match_method"] in MATCH_METHODS:
                        self.lineage[key] = (int(float(row["base_a"])), int(float(row["base_b"])))
                    else:
                        self.lineage[key] = None

    def lookup(self, pair: tuple[int, int], period: str) -> BasePeriod | None:
        import numpy as np

        source = self.lineage.get(pair) if self.has_crosswalk else pair
        if source is None:
            return None
        key = (source[0] << 32) | source[1]
        position = int(np.searchsorted(self.keys, np.uint64(key)))
        if position >= len(self.table) or int(self.keys[position]) != key:
            return None
        row = self.table[position]
        values = [float(row[f"{field}_{period}"]) for field in ("speed", "doc", "free_speed")]
        if not all(math.isfinite(value) for value in values) or values[0] <= 0 or values[2] <= 0:
            return None
        return BasePeriod(*values)


@dataclass(frozen=True)
class AdaptivePeriod:
    inputs: QvdfInputs
    base: BasePeriod | None
    doc: float
    usable: bool
    physical: bool


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _boundary(left: AdaptivePeriod | None, right: AdaptivePeriod | None) -> float | None:
    sides = [(item, anchor) for item, anchor in (
        (left, left.inputs.end_anchor if left else None),
        (right, right.inputs.start_anchor if right else None),
    ) if item is not None and item.usable and item.inputs.profile_mode != 0]
    if not sides:
        return None
    future = _mean([item.inputs.assigned_speed for item, _ in sides])
    comparable = [item for item, _ in sides if item.base is not None]
    base = _mean([item.base.speed for item in comparable])
    current = _mean([item.inputs.assigned_speed for item in comparable])
    anchor = _mean([value for _, value in sides if value is not None])
    candidate = future
    if anchor is not None and base is not None and current is not None:
        change = current - base
        weight = min(1.0, abs(change) / max(1.0, ANCHOR_FULL_WEIGHT_FRACTION * base))
        candidate = anchor + weight * change
    cap = min(item.inputs.free_speed for item, _ in sides)
    return min(cap, max(min(1.0, cap), candidate))


def adapt_periods(periods: list[AdaptivePeriod]) -> tuple[list[QvdfInputs], list[str]]:
    """Adapt shared boundaries and activate a trough only when warranted."""
    result = []
    decisions = []
    for index, item in enumerate(periods):
        inputs = item.inputs
        if not item.usable or inputs.profile_mode == 0:
            result.append(inputs)
            decisions.append("inactive" if not item.usable else "disabled")
            continue
        left = periods[index - 1] if index else None
        right = periods[index + 1] if index + 1 < len(periods) else None
        start = _boundary(left, item)
        end = _boundary(item, right)
        effective = replace(inputs, start_anchor=start, end_anchor=end)
        decision = "retain_t2" if inputs.observed_t2 is not None else "connect_anchors"
        if (
            inputs.profile_mode == 2 and inputs.observed_t2 is None
            and inputs.volume > 0 and item.physical
            and inputs.length_miles > 0 and inputs.lanes > 0 and inputs.lane_capacity > 0
        ):
            ratio = inputs.assigned_speed / (ACTIVATION_CUTOFF * inputs.free_speed)
            if item.base is None:
                infer = item.doc >= ACTIVATION_MIN_DOC and ratio < NEW_LINK_SPEED_RATIO
            else:
                base_ratio = item.base.speed / (ACTIVATION_CUTOFF * item.base.free_speed)
                infer = (
                    item.doc >= ACTIVATION_MIN_DOC and item.doc - item.base.doc >= ACTIVATION_DOC_INCREASE
                    and ratio < 1.0 and base_ratio - ratio >= ACTIVATION_SPEED_DROP
                )
            if infer:
                effective = replace(
                    effective, observed_t0=None,
                    observed_t2=(inputs.period_start + inputs.period_end) / 2.0,
                    observed_t3=None,
                )
                decision = "inferred_t2"
        result.append(effective)
        decisions.append(decision)
    return result, decisions


def profile_diagnostics(inputs: QvdfInputs, scalars: QvdfScalars | None, speeds: list[float]) -> dict:
    """Report effective profile diagnostics while leaving assignment totals intact."""
    average = len(speeds) / sum(1.0 / max(0.001, speed) for speed in speeds)
    travel_time = inputs.length_miles * 60.0 / average
    if scalars is None:
        peak = inputs.assigned_speed
        duration = t0 = t2 = t3 = gamma = 0.0
        mu = inputs.lane_capacity
        congestion_ref = queue_speed = inputs.assigned_speed
    else:
        peak = scalars.vt2
        duration, t0, t2, t3 = scalars.p, scalars.t0, scalars.t2, scalars.t3
        mu = min(inputs.lane_capacity, scalars.incoming_demand / max(0.01, duration))
        delay = inputs.length_miles / max(0.001, peak) - inputs.length_miles / max(0.01, scalars.congestion_ref_speed)
        gamma = delay * 64.0 * mu / duration ** 4 if duration > 0 else 0.0
        congestion_ref, queue_speed = scalars.congestion_ref_speed, scalars.avg_queue_speed
    return {
        "P": duration, "t0": t0, "t2": t2, "t3": t3,
        "vt2_mph": peak, "vt2_kmph": peak * 1.609, "mu": mu, "Q_gamma": gamma,
        "congestion_ref_speed_mph": congestion_ref, "avg_queue_speed_mph": queue_speed,
        "congestion_ref_speed_kmph": congestion_ref * 1.609, "avg_queue_speed_kmph": queue_speed * 1.609,
        "avg_QVDF_period_speed_mph": average, "avg_QVDF_period_speed_kmph": average * 1.609,
        "avg_QVDF_period_travel_time": travel_time,
        "Severe_Congestion_P": sum(speed < 0.5 * inputs.free_speed for speed in speeds) / 12.0,
        "VHT_QVDF": inputs.volume * travel_time / 60.0,
    }
