"""Additive link measures and explicit period/daily congestion summaries."""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np
import pandas as pd

from nvta_taplite_workflow.path_resolution import resolve_dtalite_workdir
from .linkperformance_fieldconfig import SPEED_FIELD, district_id_name_mapping
from .severe_congestion import SUMMARY_COLUMNS, five_minute_severe_hours, weighted_severe_congestion

logger = logging.getLogger(__name__)
ADDITIVE = [
    "delay", "person_delay", "person_hour", "person_mile", "vehicle_mile", "vehicle_hour", "vehicle_delay",
    "trk_vehicle_mile", "trk_vehicle_hour", "hov_delay", "hov_person_delay", "hov_person_hour", "hov_person_mile", "hov_vehicle_delay",
    "trip_person_delay", "trip_person_hour", "trip_person_mile", "trip_vehicle_mile", "trip_vehicle_hour",
    "trip_trk_vehicle_mile", "trip_trk_vehicle_hour", "trip_hov_person_delay", "trip_hov_person_hour", "trip_hov_person_mile",
]
RATIOS = {
    "mile_over_hour": ("person_mile", "person_hour"),
    "delay_over_hour": ("person_delay", "person_hour"),
    "vehicle_mile_over_hour": ("vehicle_mile", "vehicle_hour"),
    "trk_mile_over_hour": ("trk_vehicle_mile", "trk_vehicle_hour"),
    "hov_mile_over_hour": ("hov_person_mile", "hov_person_hour"),
    "hov_delay_over_hour": ("hov_person_delay", "hov_person_hour"),
    "trip_mile_over_hour": ("trip_person_mile", "trip_person_hour"),
    "trip_delay_over_hour": ("trip_person_delay", "trip_person_hour"),
    "trip_vehicle_mile_over_hour": ("trip_vehicle_mile", "trip_vehicle_hour"),
    "trip_trk_mile_over_hour": ("trip_trk_vehicle_mile", "trip_trk_vehicle_hour"),
    "trip_hov_mile_over_hour": ("trip_hov_person_mile", "trip_hov_person_hour"),
    "trip_hov_delay_over_hour": ("trip_hov_person_delay", "trip_hov_person_hour"),
}


def _sum(values):
    return values.sum(min_count=len(values))


def _row(frame, *, time_period, jur_name, duration, severe_hours):
    row = {"time_period": time_period, "jur_name": jur_name, "period_length": duration}
    row.update({column: _sum(frame[column]) if column in frame else np.nan for column in ADDITIVE})
    for name, (numerator, denominator) in RATIOS.items():
        row[name] = row[numerator] / row[denominator] if pd.notna(row[denominator]) and row[denominator] > 0 else np.nan
    severity = pd.to_numeric(frame["Severe_Congestion_P"], errors="coerce")
    lengths = pd.to_numeric(frame["length"], errors="coerce")
    if time_period == "overall":
        keys = ["from_node_id", "to_node_id"] if {"from_node_id", "to_node_id"}.issubset(frame) else ["link_id"]
        if all(key in frame for key in keys):
            daily = frame[keys].copy()
            daily["severity"] = severity
            daily["length"] = lengths
            daily = daily.groupby(keys, dropna=False).agg(severity=("severity", _sum), length=("length", "first"))
            severity, lengths = daily.severity, daily.length
        else:
            logger.warning("Daily congestion durations require link identity; overall congestion measures left blank.")
            severity = severity * np.nan
    row["severe_congestion_max"] = severity.max()
    row["severe_congestion_mean"] = severity.mean()
    usable = severity.notna() & lengths.notna()
    weight = lengths[usable].sum()
    row["severe_congestion_length_weighted"] = (severity[usable] * lengths[usable]).sum() / weight if weight > 0 else np.nan
    row.update(weighted_severe_congestion(frame, severe_hours.loc[frame.index], daily=time_period == "overall"))
    return row


def _speed_class_rows(frame, time_duration_dict, severe_hours):
    """Summarize each period's link rows by their assigned speed in 5 mph bands."""
    speed = pd.to_numeric(frame[SPEED_FIELD], errors="coerce")
    speed = speed.where(np.isfinite(speed) & speed.ge(0))
    lower_bounds = np.floor(speed / 5) * 5
    # Five-minute severe hours are already calculated. Group just the scalar
    # measures to avoid copying the wide speed-profile and geometry columns.
    measure_columns = ["time_period", "Severe_Congestion_P", "length", "lanes", *ADDITIVE]
    measures = frame[[column for column in measure_columns if column in frame]]
    rows = []
    for period, period_frame in measures.groupby("time_period", sort=False):
        for lower, group in period_frame.groupby(lower_bounds.loc[period_frame.index], sort=True, dropna=False):
            speed_class = f"{int(lower)}_{int(lower) + 5}" if pd.notna(lower) else "unknown"
            row = _row(
                group, time_period=period, jur_name="overall",
                duration=time_duration_dict[period], severe_hours=severe_hours,
            )
            row["speed_class"] = speed_class
            rows.append(row)
    return rows


def performance_summary(link_performance_combined, network_dir, time_duration_dict, length_unit="mile", speed_unit="mph", developer_mode=0, output_filename="statistics_data.csv", *, period_ranges=None, speed_class_output_filename=None):
    """Write totals in miles/hours, including person-hours of delay.

    ``delay`` remains unweighted hours/link summed over links for compatibility;
    ``vehicle_delay`` and ``person_delay`` are demand-weighted hours.
    When requested, write the same measures grouped by assigned speed per period.
    """
    if length_unit != "mile" or speed_unit != "mph":
        raise ValueError("Summary fields use canonical miles and hours; normalize inputs before summarizing.")
    frame = link_performance_combined.reset_index(drop=True)
    if "Severe_Congestion_P" not in frame:
        frame["Severe_Congestion_P"] = np.nan
    durations = frame.time_period.map(time_duration_dict)
    if durations.isna().any() or (durations <= 0).any():
        raise ValueError("Every summarized period requires a positive duration in hours.")
    frame["Severe_Congestion_P"] = pd.to_numeric(frame["Severe_Congestion_P"], errors="coerce").clip(lower=0, upper=durations)
    severe_hours = five_minute_severe_hours(frame, period_ranges or {})
    rows = []
    if "district_id" in frame:
        for (period, district), group in frame.groupby(["time_period", "district_id"], dropna=False, sort=True):
            rows.append(_row(group, time_period=period, jur_name=district_id_name_mapping.get(district, "Unknown"), duration=time_duration_dict[period], severe_hours=severe_hours))
    for period, group in frame.groupby("time_period", sort=True):
        rows.append(_row(group, time_period=period, jur_name="overall", duration=time_duration_dict[period], severe_hours=severe_hours))
    rows.append(_row(frame, time_period="overall", jur_name="overall", duration=sum(time_duration_dict[p] for p in frame.time_period.unique()), severe_hours=severe_hours))
    result = pd.DataFrame(rows)
    # Preserve the established summary schema and append explicit missing metrics.
    columns = [
        "time_period", "jur_name", "delay", "person_delay", "person_hour", "person_mile", "mile_over_hour", "delay_over_hour",
        "severe_congestion_length_weighted", "severe_congestion_max", "severe_congestion_mean", "vehicle_mile", "vehicle_hour", "vehicle_mile_over_hour",
        "trk_vehicle_mile", "trk_vehicle_hour", "trk_mile_over_hour", "hov_delay", "hov_person_delay", "hov_person_mile", "hov_mile_over_hour", "hov_delay_over_hour",
        "trip_person_delay", "trip_person_hour", "trip_person_mile", "trip_mile_over_hour", "trip_delay_over_hour", "trip_vehicle_mile", "trip_vehicle_hour",
        "trip_vehicle_mile_over_hour", "trip_trk_vehicle_mile", "trip_trk_vehicle_hour", "trip_trk_mile_over_hour", "trip_hov_person_delay", "trip_hov_person_hour",
        "trip_hov_person_mile", "trip_hov_mile_over_hour", "trip_hov_delay_over_hour", "vehicle_delay", "hov_vehicle_delay", "hov_person_hour", "period_length",
    ]
    result = result.reindex(columns=[*columns, *SUMMARY_COLUMNS])
    output = Path(resolve_dtalite_workdir(network_dir)) / output_filename
    result.to_csv(output, index=False, float_format="%.2f")
    logger.info("Performance statistics saved to %s (miles, hours; person_delay is person-hours).", output)
    if speed_class_output_filename is not None:
        class_columns = ["speed_class", "time_period", *columns[2:], *SUMMARY_COLUMNS]
        class_rows = _speed_class_rows(frame, time_duration_dict, severe_hours)
        class_result = pd.DataFrame(class_rows).reindex(columns=class_columns)
        class_output = output.parent / speed_class_output_filename
        class_result.to_csv(class_output, index=False, float_format="%.2f")
        logger.info("Speed-class statistics saved to %s.", class_output)
    return result
