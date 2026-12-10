"""Lane-mile weighted severe hours from five-minute link speeds."""
from __future__ import annotations

import logging
from collections.abc import Mapping

import numpy as np
import pandas as pd

from nvta_taplite_workflow.dtalite4cube.unit_contract import KPH_PER_MPH

from .time_dependent_speeds import (
    parse_period_range_minutes,
    speed_column_minutes,
    time_dependent_speed_columns,
)

logger = logging.getLogger(__name__)
REDUCTIONS = tuple(range(0, 71, 5))
INTERVAL_MINUTES = 5
SUMMARY_COLUMNS = tuple(
    f"{measure}_{reduction:02d}pct"
    for reduction in REDUCTIONS
    for measure in ("severe_multilane_hours", "severe_multilane_lane_miles")
)


def five_minute_severe_hours(
    frame: pd.DataFrame, period_ranges: Mapping[str, str],
) -> pd.DataFrame:
    """Measure severe hours by link and threshold using available samples."""
    result = pd.DataFrame(np.nan, index=frame.index, columns=REDUCTIONS)
    if "free_speed_mph" not in frame:
        return result

    for period, links in frame.groupby("time_period", sort=False):
        if period not in period_ranges:
            continue
        time_range = period_ranges[period]
        start, end = parse_period_range_minutes(time_range)
        duration = (end - start) % 1440 or 1440
        # A CSV may carry the same timestamp in multiple units. Prefer explicit mph.
        samples: dict[int, tuple[int, str, float]] = {}
        for name in time_dependent_speed_columns(links.columns, time_range):
            offset = (speed_column_minutes(name) - start) % 1440
            if offset % INTERVAL_MINUTES or not links[name].notna().any():
                continue
            speed_name = name.lower()
            is_kmph = speed_name.startswith("spd_kmph_")
            priority = 0 if speed_name.startswith("spd_mph_") else 2 if is_kmph else 1
            if offset not in samples or priority < samples[offset][0]:
                samples[offset] = (priority, name, KPH_PER_MPH if is_kmph else 1.0)
        if not samples:
            logger.warning("No five-minute speed samples for %s severe congestion.", period)
            continue

        offsets = sorted(samples)
        columns = [samples[offset][1] for offset in offsets]
        divisors = [samples[offset][2] for offset in offsets]
        speeds = links[columns].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float) / divisors
        free_speed = pd.to_numeric(links["free_speed_mph"], errors="coerce").to_numpy(dtype=float)
        valid = np.isfinite(speeds) & (speeds >= 0)
        observed = valid.any(axis=1) & np.isfinite(free_speed) & (free_speed > 0)
        if not observed.all():
            logger.warning("%s links in %s lack usable speeds for severe congestion.", (~observed).sum(), period)
        hours = np.empty((len(links), len(REDUCTIONS)))
        last_minutes = min(INTERVAL_MINUTES, duration - offsets[-1])
        for column, reduction in enumerate(REDUCTIONS):
            cutoff = free_speed[:, None] * ((100 - reduction) / 100)
            below = valid & (speeds < cutoff)
            minutes = np.count_nonzero(below, axis=1) * INTERVAL_MINUTES
            minutes -= below[:, -1] * (INTERVAL_MINUTES - last_minutes)
            hours[:, column] = minutes / 60
        hours[~observed] = np.nan
        result.loc[links.index, :] = hours
    return result


def _daily_links(frame: pd.DataFrame, measured: pd.DataFrame) -> tuple[pd.DataFrame, pd.Series] | None:
    keys = ["from_node_id", "to_node_id"] if {"from_node_id", "to_node_id"}.issubset(frame) else ["link_id"]
    if (
        any(key not in frame for key in keys)
        or frame[keys].isna().any().any()
        or frame.duplicated([*keys, "time_period"]).any()
    ):
        logger.warning("Daily severe congestion requires a unique link identity per period.")
        return None
    group = measured.join(frame[keys]).groupby(keys, sort=False)
    hours = group[list(REDUCTIONS)].sum(min_count=1)
    attributes = group.agg(
        length=("length", "first"),
        min_length=("length", "min"),
        max_length=("length", "max"),
        average_lanes=("lanes", "mean"),
        has_weights=("has_weight", "all"),
    )
    consistent = np.isclose(attributes.min_length, attributes.max_length, rtol=1e-12, atol=1e-12)
    weights = (attributes.length * attributes.average_lanes).where(consistent & attributes.has_weights)
    return hours, weights


def weighted_severe_congestion(
    frame: pd.DataFrame, hours: pd.DataFrame, *, daily: bool,
) -> dict[str, float]:
    """Return hours and the positive-congestion lane-mile denominator."""
    if "lanes" not in frame or hours.empty or not hours.notna().any().any():
        return {}

    measured = hours.assign(
        length=pd.to_numeric(frame["length"], errors="coerce"),
        lanes=pd.to_numeric(frame["lanes"], errors="coerce"),
    )
    measured["has_weight"] = (
        np.isfinite(measured.length) & measured.length.ge(0)
        & np.isfinite(measured.lanes) & measured.lanes.gt(0)
    )
    if daily:
        daily_links = _daily_links(frame, measured)
        if daily_links is None:
            return {}
        hours, weights = daily_links
    else:
        weights = (measured.length * measured.lanes).where(measured.has_weight)

    if weights.loc[hours.notna().any(axis=1)].isna().any():
        logger.warning("Missing lane-mile weights or inconsistent link lengths leave severe congestion blank.")
        return {}
    positive = hours.gt(0)
    denominators = positive.mul(weights.fillna(0), axis=0).sum()
    numerators = hours.mul(weights, axis=0).sum()
    weighted_hours = numerators / denominators.where(denominators.gt(0))
    return {
        name: value
        for reduction in REDUCTIONS
        for name, value in (
            (f"severe_multilane_hours_{reduction:02d}pct", weighted_hours[reduction]),
            (f"severe_multilane_lane_miles_{reduction:02d}pct", denominators[reduction]),
        )
    }
