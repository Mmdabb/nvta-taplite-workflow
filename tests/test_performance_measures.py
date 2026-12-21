from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from nvta_taplite_workflow.postprocessing.pipeline.performance_measures import normalize_measures
from nvta_taplite_workflow.postprocessing.pipeline.preprocessor import _add_trip_columns
from nvta_taplite_workflow.postprocessing.pipeline.summary import performance_summary
from nvta_taplite_workflow.postprocessing.runner import preprocess_and_summarize_scenario

MODES = {"sov": {"occ": 1, "pce": 1}, "hov2": {"occ": 2, "pce": 1}, "hov3": {"occ": 3.5, "pce": 1}, "trk": {"occ": 1, "pce": 2}}


def golden_frame():
    return pd.DataFrame({
        "link_id": [1], "from_node_id": [10], "to_node_id": [20],
        "vdf_length_mi": [2.0], "length": [3218.688],
        "vdf_free_speed_mph": [60.0], "free_speed": [96.56064],
        "travel_time": [6.0], "vdf_fftt": [2.0], "speed_mph": [20.0],
        "volume": [180.0], "mod_vol_sov": [100.0], "mod_vol_hov2": [40.0],
        "mod_vol_hov3": [20.0], "mod_vol_trk": [10.0],
    })


class PerformanceMeasureTests(unittest.TestCase):
    def test_person_vehicle_and_pce_are_distinct_and_times_are_hours(self):
        df = normalize_measures(golden_frame(), modes=MODES)
        row = df.iloc[0]
        self.assertEqual(row.volume, 180)  # Preserve native PCE volume.
        self.assertEqual(row.vehicle_volume, 170)
        self.assertEqual(row.person_volume, 260)
        self.assertEqual(row.travel_time, 6)  # Preserve native minutes.
        self.assertAlmostEqual(row.travel_time_hours, 0.1)
        self.assertAlmostEqual(row.fftt, 2 / 60)
        self.assertAlmostEqual(row.delay, 4 / 60)
        self.assertAlmostEqual(row.vehicle_hour, 17)
        self.assertAlmostEqual(row.person_hour, 26)
        self.assertAlmostEqual(row.person_delay, 260 * 4 / 60)
        self.assertAlmostEqual(row.vehicle_delay, 170 * 4 / 60)
        self.assertAlmostEqual(row.person_mile, 520)
        self.assertAlmostEqual(row.vehicle_mile, 340)
        self.assertAlmostEqual(row.trk_vehicle_hour, 1)
        self.assertAlmostEqual(row.trk_vehicle_mile, 20)
        self.assertAlmostEqual(row.speed_ratio, 1 / 3)

    def test_custom_occupancy_is_respected(self):
        modes = {**MODES, "hov2": {"occ": 2.5, "pce": 1}}
        df = normalize_measures(golden_frame(), modes=modes)
        self.assertEqual(df.person_volume.iloc[0], 280)
        self.assertAlmostEqual(df.person_hour.iloc[0], 28)

    def test_pht_can_equal_vht_for_a_genuinely_single_occupant_network(self):
        frame = golden_frame()
        frame[["mod_vol_hov2", "mod_vol_hov3", "mod_vol_trk"]] = 0
        frame["volume"] = 100
        row = normalize_measures(frame, modes=MODES).iloc[0]
        self.assertAlmostEqual(row.person_hour, row.vehicle_hour)
        self.assertAlmostEqual(row.person_hour, 10)

    def test_explicit_native_units_and_speed_fallback(self):
        frame = golden_frame().drop(columns=["travel_time", "vdf_fftt"])
        df = normalize_measures(frame, modes=MODES)
        self.assertAlmostEqual(df.fftt.iloc[0], 2 / 60)
        self.assertAlmostEqual(df.travel_time_hours.iloc[0], 6 / 60)
        # Generic metric lengths are not accidentally re-labelled as miles.
        frame = frame.drop(columns=["vdf_length_mi"])
        self.assertAlmostEqual(normalize_measures(frame, modes=MODES).length.iloc[0], 2)

    def test_native_person_miles_can_recover_people_when_modes_are_missing(self):
        frame = golden_frame().drop(columns=[c for c in golden_frame() if c.startswith("mod_vol_")])
        frame["PMT"] = 520.0
        df = normalize_measures(frame, modes=MODES)
        self.assertEqual(df.person_volume.iloc[0], 260)
        self.assertAlmostEqual(df.person_hour.iloc[0], 26)
        # Physical vehicle count cannot be recovered from PCE volume here.
        self.assertTrue(pd.isna(df.vehicle_hour.iloc[0]))

    def test_unknown_occupancy_is_not_silently_replaced_with_vehicle_count(self):
        frame = pd.DataFrame({"length_in_mile": [1], "free_speed": [60], "speed_mph": [30], "volume": [100]})
        df = normalize_measures(frame, modes={"sov": {"occ": 1, "pce": 1}})
        self.assertTrue(pd.isna(df.person_hour.iloc[0]))
        self.assertAlmostEqual(df.vehicle_hour.iloc[0], 100 / 30)

    def test_zero_demand_with_missing_speed_has_zero_exposure(self):
        frame = golden_frame().drop(columns=["travel_time"])
        frame["speed_mph"] = np.nan
        frame["volume"] = 0
        frame[[c for c in frame if c.startswith("mod_vol_")]] = 0
        df = normalize_measures(frame, modes=MODES)
        self.assertEqual(df.person_hour.iloc[0], 0)
        self.assertEqual(df.vehicle_hour.iloc[0], 0)
        self.assertEqual(df.person_delay.iloc[0], 0)

    def test_negative_delay_is_not_reported(self):
        frame = golden_frame(); frame["travel_time"] = 1
        self.assertEqual(normalize_measures(frame, modes=MODES).person_delay.iloc[0], 0)

    def test_missing_district_trip_data_are_unknown_not_zero(self):
        frame = normalize_measures(golden_frame(), modes=MODES)
        frame["district_id"] = 3
        self.assertTrue(_add_trip_columns(frame, MODES).trip_person_hour.isna().all())

    def test_trip_person_counts_convert_back_to_vehicles_using_actual_occupancies(self):
        modes = {**MODES, "trk": {"occ": 2, "pce": 2}}
        frame = normalize_measures(golden_frame(), modes=modes)
        frame["district_id"] = 3
        for mode, count in {"sov": 100, "hov2": 80, "hov3": 70, "trk": 20}.items():
            frame[f"person_vol_district_3_{mode}"] = count
        row = _add_trip_columns(frame, modes).iloc[0]
        self.assertAlmostEqual(row.trip_person_hour, 27)
        self.assertAlmostEqual(row.trip_vehicle_hour, 17)
        self.assertAlmostEqual(row.trip_trk_vehicle_hour, 1)


class SummaryIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="nvta_summary_audit_")
        self.root = Path(self.temp.name)
        for period, time, severe in [("am", 6, [8, 0]), ("md", 12, [2, 1])]:
            directory = self.root / period; directory.mkdir()
            pd.DataFrame({
                "link_id": [1, 2], "from_node_id": [10, 30], "to_node_id": [20, 40],
                "link_type": [101, 101], "FT": [1, 1], "TAZ": [1500, 3000], "district_id": [3, 10],
                "vdf_length_mi": [2, 1], "length": [3218.688, 1609.344],
                "vdf_free_speed_mph": [60, 60], "free_speed": [96.56064, 96.56064],
                "TOLLGRP": [2, 0], period.upper()+"LIMIT": [2, 0],
            }).to_csv(directory / "link.csv", index=False)
            pd.DataFrame({
                "link_id": [999, 998], "from_node_id": [10, 30], "to_node_id": [20, 40],
                "volume": [180, 10], "travel_time": [time, time], "vdf_fftt": [2, 1],
                "speed_mph": [120/time, 60/time], "Severe_Congestion_P": severe,
                "mod_vol_sov": [100, 10], "mod_vol_hov2": [40, 0], "mod_vol_hov3": [20, 0], "mod_vol_trk": [10, 0],
            }).to_csv(directory / "link_performance.csv", index=False)
            pd.DataFrame([{"mode_type": mode, **values} for mode, values in MODES.items()]).to_csv(directory / "mode_type.csv", index=False)

    def tearDown(self):
        self.temp.cleanup()

    def run_summary(self):
        preprocess_and_summarize_scenario(scenario_dir=self.root, time_periods=["am", "md"], period_range_list=["0600_0900", "0900_1500"], time_duration_dict={"am": 3, "md": 6})
        return pd.read_csv(self.root / "statistics_data_regional.csv")

    def test_period_and_daily_totals_ratios_and_hov_truck_metrics(self):
        stats = self.run_summary()
        overall = stats[(stats.time_period == "overall") & (stats.jur_name == "overall")].iloc[0]
        self.assertAlmostEqual(overall.person_hour, 81)
        self.assertAlmostEqual(overall.vehicle_hour, 54)
        self.assertAlmostEqual(overall.person_mile, 1060)
        self.assertAlmostEqual(overall.vehicle_mile, 700)
        self.assertEqual(overall.person_delay, 63.33)
        self.assertEqual(overall.vehicle_delay, 42.33)
        self.assertEqual(overall.mile_over_hour, 13.09)
        self.assertEqual(overall.vehicle_mile_over_hour, 12.96)
        self.assertEqual(overall.delay_over_hour, 0.78)
        self.assertAlmostEqual(overall.trk_vehicle_hour, 3)
        self.assertAlmostEqual(overall.trk_vehicle_mile, 40)
        self.assertAlmostEqual(overall.hov_person_hour, 78)
        self.assertAlmostEqual(overall.hov_person_mile, 1040)
        self.assertTrue(pd.isna(overall.trip_person_hour))
        self.assertEqual(overall.period_length, 9)

    def test_congestion_is_capped_per_link_then_summed_by_daily_link(self):
        stats = self.run_summary()
        am = stats[(stats.time_period == "am") & (stats.jur_name == "overall")].iloc[0]
        daily = stats[stats.time_period == "overall"].iloc[0]
        self.assertEqual(am.severe_congestion_max, 3)
        self.assertEqual(am.severe_congestion_mean, 1.5)
        self.assertEqual(am.severe_congestion_length_weighted, 2)
        self.assertEqual(daily.severe_congestion_max, 5)
        self.assertEqual(daily.severe_congestion_mean, 3)
        self.assertEqual(daily.severe_congestion_length_weighted, 3.67)

    def test_district_and_period_subtotals_reconcile_without_modifying_input(self):
        self.run_summary()
        combined = pd.read_csv(self.root / "link_performance_combined_processed_regional.csv")
        before = combined.copy(deep=True)
        summary = performance_summary(combined, self.root, {"am": 3, "md": 6})
        pd.testing.assert_frame_equal(combined, before)
        for period in ["am", "md"]:
            rows = summary[summary.time_period == period]
            for field in ["person_delay", "person_hour", "person_mile", "vehicle_hour", "vehicle_mile", "vehicle_delay"]:
                self.assertAlmostEqual(rows[rows.jur_name != "overall"][field].sum(), rows[rows.jur_name == "overall"][field].iloc[0])

    def test_speed_class_summary_uses_canonical_measures_and_period_tags(self):
        self.run_summary()
        for filename, summary_filename in (
            ("spd_class_statistics.csv", "statistics_data.csv"),
            ("spd_class_statistics_regional.csv", "statistics_data_regional.csv"),
        ):
            classes = pd.read_csv(self.root / filename)
            summary = pd.read_csv(self.root / summary_filename)
            self.assertEqual(list(classes.columns[:2]), ["speed_class", "time_period"])
            self.assertEqual(set(classes.time_period), {"am", "md"})
            self.assertTrue(classes.filter(regex="^trip_").isna().all().all())
            for period, rows in classes.groupby("time_period"):
                overall = summary[(summary.time_period == period) & (summary.jur_name == "overall")].iloc[0]
                for field in ("person_hour", "person_mile", "vehicle_hour", "vehicle_mile", "person_delay", "vehicle_delay"):
                    self.assertAlmostEqual(rows[field].sum(), overall[field], delta=0.02)
                for _, row in rows.iterrows():
                    if row.person_hour > 0:
                        self.assertAlmostEqual(row.mile_over_hour, row.person_mile / row.person_hour, delta=0.02)

    def test_mode_occupancies_are_loaded_from_actual_assignment_files(self):
        path = self.root / "am" / "mode_type.csv"
        modes = pd.read_csv(path)
        modes.loc[modes.mode_type == "hov2", "occ"] = 2.5
        modes.to_csv(path, index=False)
        stats = self.run_summary()
        am = stats[(stats.time_period == "am") & (stats.jur_name == "overall")].iloc[0]
        self.assertAlmostEqual(am.person_hour, 29)
        self.assertAlmostEqual(am.vehicle_hour, 18)

    def test_five_minute_thresholds_use_period_lanes_and_unique_daily_lane_miles(self):
        for period, lanes, samples in [
            ("am", [2, 1], {"06:00": [20, 15], "06:05": [30, 20], "06:10": [60, 60], "09:00": [0, 0]}),
            ("md", [4, 3], {"09:00": [55, 20], "09:05": [60, 60], "09:10": [60, 60]}),
        ]:
            link_file = self.root / period / "link.csv"
            links = pd.read_csv(link_file).assign(lanes=lanes)
            links.to_csv(link_file, index=False)
            perf_file = self.root / period / "link_performance.csv"
            perf = pd.read_csv(perf_file).assign(P=0)
            for clock, speeds in samples.items():
                perf[f"spd_mph_{clock}"] = speeds
            perf.to_csv(perf_file, index=False)

        stats = self.run_summary().set_index(["time_period", "jur_name"])
        hours = "severe_multilane_hours_50pct"
        lane_miles = "severe_multilane_lane_miles_50pct"
        self.assertEqual(stats.loc[("am", "Fairfax"), hours], 0.08)
        self.assertEqual(stats.loc[("am", "Fairfax"), lane_miles], 4)
        self.assertAlmostEqual(stats.loc[("am", "overall"), hours], 0.1)
        self.assertEqual(stats.loc[("am", "overall"), lane_miles], 5)
        self.assertEqual(stats.loc[("md", "overall"), hours], 0.08)
        self.assertEqual(stats.loc[("md", "overall"), lane_miles], 3)
        self.assertAlmostEqual(stats.loc[("overall", "overall"), hours], 0.125, delta=0.00500001)
        self.assertEqual(stats.loc[("overall", "overall"), lane_miles], 8)
        self.assertTrue(pd.isna(stats.loc[("md", "Fairfax"), hours]))
        self.assertEqual(stats.loc[("md", "Fairfax"), lane_miles], 0)
        jurisdiction = pd.read_csv(self.root / "statistics_data.csv").set_index(["time_period", "jur_name"])
        self.assertEqual(jurisdiction.loc[("overall", "overall"), hours], 0.08)
        self.assertEqual(jurisdiction.loc[("overall", "overall"), lane_miles], 6)
        self.assertEqual(len(stats.filter(regex="^severe_multilane_").columns), 30)
        regional_classes = pd.read_csv(self.root / "spd_class_statistics_regional.csv").set_index(["time_period", "speed_class"])
        self.assertEqual(regional_classes.loc[("am", "20_25"), hours], 0.08)
        self.assertEqual(regional_classes.loc[("am", "20_25"), lane_miles], 4)
        self.assertEqual(regional_classes.loc[("am", "10_15"), hours], 0.17)
        self.assertEqual(regional_classes.loc[("am", "10_15"), lane_miles], 1)
        self.assertTrue(pd.isna(regional_classes.loc[("md", "10_15"), hours]))
        self.assertEqual(regional_classes.loc[("md", "10_15"), lane_miles], 0)

    def test_missing_trip_inputs_remain_blank_on_non_hov_roads(self):
        perf_file = self.root / "md" / "link_performance.csv"
        perf = pd.read_csv(perf_file)
        for mode in MODES:
            perf[f"person_vol_district_10_{mode}"] = 20
        perf.to_csv(perf_file, index=False)

        stats = self.run_summary().set_index(["time_period", "jur_name"])
        self.assertTrue(stats.loc[("am", "Others")].filter(regex="^trip_").isna().all())
        self.assertEqual(stats.loc[("md", "Others"), "trip_hov_person_hour"], 0)
        self.assertGreater(stats.loc[("md", "Others"), "trip_person_hour"], 0)
        self.assertTrue(stats.filter(regex="^severe_multilane_").isna().all().all())


if __name__ == "__main__":
    unittest.main()
