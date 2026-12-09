"""Canonical miles/hours and people/vehicle counts for summary calculations."""
from __future__ import annotations

import logging

import numpy as np
import pandas as pd

from nvta_taplite_workflow.dtalite4cube.unit_contract import KPH_PER_MPH, METERS_PER_MILE

logger = logging.getLogger(__name__)


def _numeric(frame, column):
    return pd.to_numeric(frame[column], errors="coerce").replace([np.inf, -np.inf], np.nan) if column in frame else pd.Series(np.nan, index=frame.index)


def _first(frame, columns):
    result = pd.Series(np.nan, index=frame.index, dtype=float)
    for name, divisor in columns:
        result = result.fillna(_numeric(frame, name) / divisor)
    return result


def exposure(count, amount):
    """Known zero demand has zero exposure, even when speed/time is missing."""
    return (count * amount).where(count.ne(0), 0.0)


def normalize_measures(frame, *, modes, length_unit="mile", speed_unit="mph"):
    """Keep native columns; add canonical hours, mile lengths and mode-aware totals.

    modes maps mode name to {'occ': persons/vehicle, 'pce': PCE/vehicle}.
    Native ``volume`` is PCE-weighted. Native mod_vol_* values are vehicles.
    """
    df = frame.copy()
    length_divisor = METERS_PER_MILE if length_unit == "meter" or "vdf_free_speed_mph" in df else 1
    miles = _first(df, [("vdf_length_mi", 1), ("length_in_mile", 1), ("length", length_divisor)])
    if miles.isna().all():
        raise KeyError("Missing link length: expected vdf_length_mi, length_in_mile or length.")
    df["length"] = miles
    df["length_in_mile"] = miles
    generic_speed_divisor = KPH_PER_MPH if speed_unit == "kph" or "vdf_free_speed_mph" in df else 1
    vf = _first(df, [("free_speed_mph", 1), ("vdf_free_speed_mph", 1), ("free_speed", generic_speed_divisor)])
    df["free_speed_mph"] = vf
    speed = _first(df, [("speed_mph", 1), ("speed_kmph", KPH_PER_MPH)])
    df["speed_mph"] = speed
    df["travel_time_hours"] = _first(df, [("travel_time_hours", 1), ("travel_time", 60)]).fillna(miles / speed.where(speed > 0))
    df["fftt"] = _first(df, [("fftt", 1), ("vdf_fftt", 60)]).fillna(miles / vf.where(vf > 0))
    if ((miles < 0) | (df.travel_time_hours < 0) | (df.fftt < 0)).any():
        raise ValueError("Negative distance or travel time in assignment output.")
    df["speed_ratio"] = speed / vf.where(vf > 0)
    df["delay"] = (df.travel_time_hours - df.fftt).clip(lower=0)

    mode_columns = [f"mod_vol_{mode}" for mode in modes]
    unconfigured = [c for c in df if c.startswith("mod_vol_") and c not in mode_columns]
    if unconfigured:
        raise ValueError(f"Missing mode_type.csv definitions for mode-volume columns: {unconfigured}")
    complete_modes = bool(mode_columns) and all(column in df for column in mode_columns)
    if complete_modes:
        counts = pd.DataFrame({mode: _numeric(df, f"mod_vol_{mode}") for mode in modes})
        if (counts < 0).any().any():
            raise ValueError("Negative per-mode link volume in assignment output.")
        vehicles = counts.sum(axis=1, min_count=len(modes))
        people = counts.mul({mode: values["occ"] for mode, values in modes.items()}).sum(axis=1, min_count=len(modes))
    else:
        vehicles = pd.Series(np.nan, index=df.index)
        people = pd.Series(np.nan, index=df.index)
    df["vehicle_volume"] = _numeric(df, "vehicle_volume").fillna(vehicles)
    # PCE volume equals vehicles only when every configured mode has unit PCE.
    if all(np.isclose(mode["pce"], 1) for mode in modes.values()):
        df["vehicle_volume"] = df.vehicle_volume.fillna(_numeric(df, "volume"))
    df["person_volume"] = _numeric(df, "person_volume").fillna(people)
    df["person_volume"] = df.person_volume.fillna(_numeric(df, "PMT") / miles.where(miles > 0))
    df["person_volume"] = df.person_volume.fillna(_numeric(df, "PHT") / df.travel_time_hours.where(df.travel_time_hours > 0))
    if ((df.vehicle_volume < 0) | (df.person_volume < 0)).any():
        raise ValueError("Negative vehicle/person counts in assignment output.")
    if df.person_volume.isna().any():
        logger.warning("Person-volume information is unavailable for %s links; person measures remain blank rather than assuming occupancy 1.", df.person_volume.isna().sum())

    truck = _numeric(df, "mod_vol_trk")
    if "trk" not in modes:
        truck = truck.fillna(0)
    df["mod_vol_trk"] = truck
    df["person_delay"] = exposure(df.person_volume, df.delay)
    df["vehicle_delay"] = exposure(df.vehicle_volume, df.delay)
    for prefix, count in [("person", df.person_volume), ("vehicle", df.vehicle_volume), ("trk_vehicle", truck)]:
        df[f"{prefix}_hour"] = exposure(count, df.travel_time_hours)
        df[f"{prefix}_mile"] = exposure(count, miles)
    if "Severe_Congestion_P" not in df:
        df["Severe_Congestion_P"] = np.nan
    df["length_weighted_P"] = _numeric(df, "Severe_Congestion_P") * miles
    return df
