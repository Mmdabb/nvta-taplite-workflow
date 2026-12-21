from __future__ import annotations

import csv
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from nvta_taplite_workflow.dtalite4cube.qvdf_smoother import SmootherConfig, smooth_scenario
from nvta_taplite_workflow.dtalite4cube.qvdf_smoother.adaptive import (
    REFERENCE_MANIFEST, AdaptivePeriod, BasePeriod, adapt_periods, scenario_identity,
)
from nvta_taplite_workflow.dtalite4cube.qvdf_smoother.profile import QvdfInputs


class AdaptiveProfileTests(unittest.TestCase):
    def test_fingerprints_protect_base_and_detect_demand_only_or_network_only_edit(self):
        reference = json.loads(REFERENCE_MANIFEST.read_text(encoding="utf-8"))
        period = "am"
        files = reference["prepared_network_md5"][period] | {
            name: digest for name, digest in reference["prepared_demand_md5"][period].items()
            if name.endswith(".bin")
        }
        info = {period: {"files": {
            name: {"md5": digest} for name, digest in files.items()
        }, "period_bounds": reference["period_bounds"][period]}}
        base = {
            "network": reference["network_sha256"],
            "demand": {period: [reference["demand_sha256"][period]]},
        }
        with tempfile.TemporaryDirectory() as temp:
            manifest = Path(temp) / "RUN_MANIFEST.json"
            def identify(source, converted=True):
                return scenario_identity(Path(temp), Path(temp), [period], info,
                                         network_converted=converted, previous_manifest=manifest,
                                         source_identity=source)
            unchanged = identify(base)
            self.assertFalse(unchanged["enabled"])
            manifest.write_text(json.dumps({"status": "PASS", "adaptive_speed_profiles": unchanged}))
            self.assertFalse(identify(base, False)["enabled"])
            demand_edit = {**base, "demand": {period: ["edited"]}}
            self.assertTrue(identify(demand_edit, False)["enabled"])
            self.assertTrue(identify({**base, "network": {"edited": "network"}})["enabled"])
            info[period]["files"]["sov_am.bin"]["md5"] = "overloaded"
            self.assertTrue(identify(base, False)["enabled"])

    def test_t2_is_retained_and_blank_t2_is_inferred_only_when_warranted(self):
        original = QvdfInputs(
            "am", 6, 9, 8000, 2, 1800, 0.5, 60, 1, 45,
            0.15, 4, 0.28125, 1, 1, 4, 2, 2,
            None, None, None, 60, 40, 30,
        )
        md = replace(original, period="md", period_start=9, period_end=15,
                     start_anchor=40, end_anchor=50, assigned_speed=48)
        base = BasePeriod(55, 0.6, 60)
        result, decisions = adapt_periods([
            AdaptivePeriod(original, base, 1.3, True, True),
            AdaptivePeriod(md, BasePeriod(48, 0.7, 60), 0.7, True, True),
        ])
        self.assertEqual(decisions, ["inferred_t2", "connect_anchors"])
        self.assertEqual(result[0].observed_t2, 7.5)
        self.assertIsNone(result[1].observed_t2)
        self.assertEqual(result[0].end_anchor, result[1].start_anchor)
        self.assertLess(result[1].start_anchor, 45)
        self.assertEqual(original.start_anchor, 60)
        self.assertIsNone(original.observed_t2)
        retained = replace(original, observed_t2=7.0)
        result, decisions = adapt_periods([AdaptivePeriod(retained, base, 1.3, True, True)])
        self.assertEqual(decisions, ["retain_t2"])
        self.assertEqual(result[0].observed_t2, 7.0)

    def test_adaptive_writeback_matches_directed_pairs_and_preserves_assignment(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name, start, end, link_id in (("am", 6, 9, 1), ("md", 9, 15, 2)):
                directory = root / name
                directory.mkdir()
                def write(filename, row):
                    with (directory / filename).open("w", newline="", encoding="utf-8") as stream:
                        writer = csv.DictWriter(stream, fieldnames=list(row))
                        writer.writeheader()
                        writer.writerow(row)
                write("settings.csv", {"demand_period_starting_hours": start, "demand_period_ending_hours": end})
                write("link.csv", {
                    "link_id": link_id + 100, "from_node_id": 100000, "to_node_id": 100001,
                    "allowed_use": "all", "FTYPE": 1, "lanes": 2, "capacity": 1800,
                    "vdf_plf": 0.5, "vdf_free_speed_mph": 60, "vdf_length_mi": 1,
                    "qvdf_profile_mode": 2, "vdf_type": 2,
                })
                row = {"link_id": link_id, "from_node_id": 100000, "to_node_id": 100001,
                       "volume": 10000, "speed_mph": 25, "doc": 1.6, "P": 0,
                       "t2": 0, "qvdf_profile_status": "flat_missing_observation",
                       "VHT": 400, "PHT": 550, "avg_QVDF_period_travel_time": 2.4,
                       "VHT_QVDF": 400, "PHT_QVDF": 550, "Severe_Congestion_P": 0}
                row.update({f"spd_mph_{m//60:02d}:{m%60:02d}": 60 for m in range(start*60, end*60, 5)})
                write("link_performance.csv", row)
            report = smooth_scenario(SmootherConfig(
                root, ["am", "md"], workers="1", backup=False,
                adaptive_identity={"enabled": True, "network_matches_base": False},
            ))
            self.assertEqual(report["compute"]["processed_links"], 1)
            self.assertEqual(report["compute"]["period_profiles"], 2)
            self.assertEqual(report["compute"]["constraint_violations"], 0)
            self.assertEqual(report["adaptive_speed_profiles"]["decisions"]["am"], {"inferred_t2": 1})
            with (root / "am/link_performance.csv").open(newline="", encoding="utf-8-sig") as stream:
                result = next(csv.DictReader(stream))
            self.assertEqual(result["speed_mph"], "25")
            self.assertEqual(result["volume"], "10000")
            self.assertEqual(result["VHT"], "400")
            self.assertEqual(result["PHT"], "550")
            self.assertEqual(result["qvdf_profile_status"], "generated_inferred")
            self.assertAlmostEqual(float(result["t2"]), 7.5)
            self.assertGreater(float(result["P"]), 0)


if __name__ == "__main__":
    unittest.main()
