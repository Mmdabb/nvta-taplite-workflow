"""Independent rc9/postprocessing metrics audit on copies of completed assignments."""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import shutil
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from nvta_taplite_workflow.postprocessing.runner import preprocess_and_summarize_scenario

# Summary values are rounded to two decimal places on export.
SUMMARY_ROUNDING_TOLERANCE = 0.00500001


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def expected_period(source, period):
    """Independent equations; do not import the production calculation helpers."""
    keys = ["from_node_id", "to_node_id"]
    links = pd.read_csv(source/period/"link.csv", usecols=lambda c: c in [*keys, "vdf_length_mi", "length_in_mile", "link_type", "FT", "TAZ", "district_id"], low_memory=False)
    perf = pd.read_csv(source/period/"link_performance.csv", usecols=lambda c: c in [*keys, "volume", "travel_time", "vdf_fftt", "PHT", "VHT"] or c.startswith("mod_vol_"), low_memory=False)
    modes = pd.read_csv(source/period/"mode_type.csv")
    frame = perf.merge(links, on=keys, validate="one_to_one")
    frame = frame[(frame["FT"] if "FT" in frame else frame.link_type % 10) > 0].copy()
    miles = frame.vdf_length_mi if "vdf_length_mi" in frame else frame.length_in_mile
    vehicles = sum(frame[f"mod_vol_{row.mode_type}"] for row in modes.itertuples())
    people = sum(frame[f"mod_vol_{row.mode_type}"] * row.occ for row in modes.itertuples())
    hours = frame.travel_time / 60
    delay = (frame.travel_time - frame.vdf_fftt).clip(lower=0) / 60
    frame["expected_vehicle_hour"] = vehicles * hours
    frame["expected_person_hour"] = people * hours
    frame["expected_vehicle_mile"] = vehicles * miles
    frame["expected_person_mile"] = people * miles
    frame["expected_person_delay"] = people * delay
    frame["expected_vehicle_delay"] = vehicles * delay
    frame["expected_trk_vehicle_hour"] = frame.mod_vol_trk * hours
    frame["expected_trk_vehicle_mile"] = frame.mod_vol_trk * miles
    frame["old_equal_vehicle_and_person_hour"] = frame.volume * frame.travel_time
    return frame


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError("Use a new audit output directory.")
    logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
    periods = ["am", "md", "pm", "nt"]
    hashes = {}
    for period in periods:
        (args.output/period).mkdir(parents=True)
        for name in ["link.csv", "link_performance.csv", "settings.csv", "mode_type.csv"]:
            source = args.source/period/name
            hashes[f"{period}/{name}"] = digest(source)
            shutil.copy2(source, args.output/period/name)
    preprocess_and_summarize_scenario(scenario_dir=args.output, time_periods=periods, period_range_list=None, time_duration_dict={})
    result = {"source": str(args.source), "output": str(args.output), "period_checks": []}
    fields = ["vehicle_hour", "person_hour", "person_delay", "vehicle_delay", "vehicle_mile", "person_mile", "trk_vehicle_hour", "trk_vehicle_mile"]
    for scope, suffix in [("jurisdiction", ""), ("regional", "_regional")]:
        actual = pd.read_csv(args.output/f"link_performance_combined_processed{suffix}.csv", usecols=["time_period", "from_node_id", "to_node_id", *fields], low_memory=False)
        stats = pd.read_csv(args.output/f"statistics_data{suffix}.csv")
        expected_totals = dict.fromkeys(fields, 0.0)
        for period in periods:
            expected = expected_period(args.source, period)
            if scope == "jurisdiction":
                expected = expected[(expected.TAZ > 1404) & (expected.TAZ < 2820)]
            matched = actual[actual.time_period == period].merge(expected, on=["from_node_id", "to_node_id"], validate="one_to_one")
            assert len(matched) == len(expected) == len(actual[actual.time_period == period])
            stat = stats[(stats.time_period == period) & (stats.jur_name == "overall")].iloc[0]
            check = {"scope": scope, "period": period, "links": len(matched), "old_pht_equals_vht": float(expected.old_equal_vehicle_and_person_hour.sum())}
            for field in fields:
                reference = matched[f"expected_{field}"]
                np.testing.assert_allclose(matched[field], reference, rtol=1e-10, atol=1e-7)
                total = float(reference.sum())
                np.testing.assert_allclose(stat[field], total, rtol=0, atol=SUMMARY_ROUNDING_TOLERANCE)
                expected_totals[field] += total
                check[field] = total
            for ratio, numerator, denominator in (
                ("mile_over_hour", "person_mile", "person_hour"),
                ("vehicle_mile_over_hour", "vehicle_mile", "vehicle_hour"),
                ("delay_over_hour", "person_delay", "person_hour"),
            ):
                np.testing.assert_allclose(
                    stat[ratio], check[numerator] / check[denominator],
                    rtol=0, atol=SUMMARY_ROUNDING_TOLERANCE,
                )
            check["native_PHT"] = float(expected.PHT.sum())
            check["native_VHT"] = float(expected.VHT.sum())
            result["period_checks"].append(check)
        overall = stats[(stats.time_period == "overall") & (stats.jur_name == "overall")].iloc[0]
        for field, total in expected_totals.items():
            np.testing.assert_allclose(overall[field], total, rtol=0, atol=SUMMARY_ROUNDING_TOLERANCE)
        assert stats.trip_person_hour.isna().all()
    result["source_hashes_unchanged"] = all(digest(args.source/name) == value for name, value in hashes.items())
    result["source_sha256"] = hashes
    with (args.output/"summary_audit.json").open("w", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
    pd.DataFrame(result["period_checks"]).to_csv(args.output/"summary_audit.csv", index=False)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
