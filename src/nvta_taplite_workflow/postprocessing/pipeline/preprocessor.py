from __future__ import annotations

import logging
from pathlib import Path

import numpy as np
import pandas as pd

from nvta_taplite_workflow.path_resolution import resolve_dtalite_workdir

from .linkperformance_fieldconfig import (
    ALLOWED_USES_FIELD,
    DISTRICT_ID_FIELD,
    FACILITY_TYPE_FIELD,
    FFTT_FIELD,
    FREE_SPEED_FIELD,
    FROM_NODE_ID_FIELD,
    GEOMETRY_FIELD,
    LEGACY_LENGTH_MILE_FIELD,
    LENGTH_FIELD,
    LINK_FILENAME,
    LINK_ID_FIELD,
    LINK_PERFORMANCE_FILENAME,
    LINK_TYPE_FIELD,
    PAIR_FIELD,
    PERSON_VOLUME_FIELD,
    SEVERE_CONGESTION_FIELD,
    SPEED_FIELD,
    SPEED_RATIO_FIELD,
    STREET_NAME_FIELD,
    TAZ_FIELD,
    TO_NODE_ID_FIELD,
    TOLL_GROUP_FIELD,
    TRAVEL_TIME_FIELD,
    TRUCK_VOLUME_FIELD,
    VEHICLE_VOLUME_FIELD,
    VOLUME_FIELD,
    district_id_name_mapping,
    link_performance_fields_mapping,
    link_required_fields_mapping,
    period_limit_field,
)
from .time_dependent_speeds import (
    period_range_mapping,
    retain_relevant_speed_columns,
)

logger = logging.getLogger(__name__)


def resolve_period_file(network_dir: str | Path, time_period: str, file_name: str) -> Path:
    network_path = resolve_dtalite_workdir(network_dir)
    period_key = time_period.lower()
    period_dir = network_path / period_key
    period_path = period_dir / file_name
    if period_path.exists():
        return period_path

    nested_legacy_backmapped_period_path = period_dir / f"{period_key}_origIDs" / file_name
    if nested_legacy_backmapped_period_path.exists():
        return nested_legacy_backmapped_period_path

    sibling_legacy_backmapped_period_path = network_path / f"{period_key}_origIDs" / file_name
    if sibling_legacy_backmapped_period_path.exists():
        return sibling_legacy_backmapped_period_path

    legacy_name = f"{Path(file_name).stem}_{period_key}{Path(file_name).suffix}"
    legacy_path = network_path / legacy_name
    if legacy_path.exists():
        return legacy_path

    legacy_outputs_path = network_path / "Outputs" / "DTALite" / legacy_name
    if legacy_outputs_path.exists():
        return legacy_outputs_path

    raise FileNotFoundError(
        f"Missing {file_name} for period {period_key}: checked "
        f"{period_path}, {nested_legacy_backmapped_period_path}, "
        f"{sibling_legacy_backmapped_period_path}, {legacy_path}, "
        f"and {legacy_outputs_path}"
    )


def _read_nonempty_csv(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    if df.empty:
        raise pd.errors.EmptyDataError(f"File is empty: {path}")
    return df


def _preferred_existing(columns: set[str], candidates: list[str]) -> str | None:
    for candidate in candidates:
        if candidate in columns:
            return candidate
    return None


def _ensure_link_fields(link_df: pd.DataFrame, time_period: str) -> pd.DataFrame:
    if FACILITY_TYPE_FIELD not in link_df.columns:
        if LINK_TYPE_FIELD not in link_df.columns:
            raise KeyError(f"Missing {FACILITY_TYPE_FIELD} and cannot derive it without {LINK_TYPE_FIELD}.")
        link_df[FACILITY_TYPE_FIELD] = (pd.to_numeric(link_df[LINK_TYPE_FIELD], errors="coerce") % 10).astype("Int64")

    limit_field = period_limit_field(time_period)
    if limit_field not in link_df.columns and ALLOWED_USES_FIELD in link_df.columns:
        hov_allowed = link_df[ALLOWED_USES_FIELD].astype(str).str.contains("hov2|hov3", case=False, na=False)
        link_df[limit_field] = np.where(hov_allowed, 2, 0)

    if TOLL_GROUP_FIELD not in link_df.columns:
        link_df[TOLL_GROUP_FIELD] = 0

    return link_df


def _normalized_node_ids(values: pd.Series) -> pd.Series:
    """Return stable string keys for integer-like node identifiers."""

    normalized = values.astype("string").str.strip()
    numeric = pd.to_numeric(values, errors="coerce")
    integer_like = numeric.notna() & numeric.mod(1).abs().lt(1e-9)
    normalized.loc[integer_like] = numeric.loc[integer_like].astype("Int64").astype("string")
    return normalized


def _merge_missing_fields(
    link_performance_df: pd.DataFrame,
    link_df: pd.DataFrame,
    required_fields: list[str],
) -> pd.DataFrame:
    missing_fields = [field for field in required_fields if field not in link_performance_df.columns and field in link_df.columns]
    if not missing_fields:
        return link_performance_df

    link_performance_df = link_performance_df.copy()
    link_df = link_df.copy()

    pair_fields = [FROM_NODE_ID_FIELD, TO_NODE_ID_FIELD]
    pair_fields_available = all(
        field in link_performance_df.columns and field in link_df.columns
        for field in pair_fields
    )
    pair_fields_complete = pair_fields_available and (
        link_performance_df[pair_fields].notna().all(axis=1).all()
        and link_df[pair_fields].notna().all(axis=1).all()
    )

    if pair_fields_complete:
        from_key = "__nvta_from_node_key"
        to_key = "__nvta_to_node_key"
        match_marker = "__nvta_link_attribute_match"

        link_performance_df[from_key] = _normalized_node_ids(
            link_performance_df[FROM_NODE_ID_FIELD]
        )
        link_performance_df[to_key] = _normalized_node_ids(
            link_performance_df[TO_NODE_ID_FIELD]
        )
        link_df[from_key] = _normalized_node_ids(link_df[FROM_NODE_ID_FIELD])
        link_df[to_key] = _normalized_node_ids(link_df[TO_NODE_ID_FIELD])

        duplicate_pair_mask = link_df.duplicated(
            subset=[from_key, to_key], keep=False
        )
        if duplicate_pair_mask.any():
            duplicate_pairs = (
                link_df.loc[duplicate_pair_mask, [from_key, to_key]]
                .drop_duplicates()
                .head(5)
            )
            examples = ", ".join(
                f"{row[from_key]}->{row[to_key]}"
                for _, row in duplicate_pairs.iterrows()
            )
            raise ValueError(
                "Cannot safely carry link attributes into link performance: "
                "link.csv contains duplicate directed node pairs"
                + (f" (examples: {examples})" if examples else "")
                + "."
            )

        link_attributes = link_df[[from_key, to_key] + missing_fields].copy()
        link_attributes[match_marker] = True
        merged = link_performance_df.merge(
            link_attributes,
            on=[from_key, to_key],
            how="left",
            validate="many_to_one",
        )
        unmatched_count = int(merged[match_marker].isna().sum())
        if unmatched_count:
            logger.warning(
                "%s link-performance rows had no directed node-pair match in link.csv; "
                "carried link attributes will be blank for those rows.",
                unmatched_count,
            )
        return merged.drop(columns=[from_key, to_key, match_marker])

    if pair_fields_available:
        logger.warning(
            "Incomplete directed node pairs prevent node-pair attribute matching; "
            "falling back to link_id."
        )

    if LINK_ID_FIELD not in link_performance_df.columns or LINK_ID_FIELD not in link_df.columns:
        raise KeyError(
            "Cannot carry link attributes into link performance without complete "
            "from_node_id/to_node_id fields or link_id in both files."
        )

    link_performance_df[LINK_ID_FIELD] = link_performance_df[LINK_ID_FIELD].astype(str)
    link_df[LINK_ID_FIELD] = link_df[LINK_ID_FIELD].astype(str)
    link_df = link_df.drop_duplicates(subset=LINK_ID_FIELD, keep="first")
    link_performance_df = link_performance_df.drop_duplicates(subset=LINK_ID_FIELD, keep="first")
    return link_performance_df.merge(link_df[[LINK_ID_FIELD] + missing_fields], on=LINK_ID_FIELD, how="left")


def _add_hov_flag(df: pd.DataFrame, time_period: str) -> pd.DataFrame:
    limit_field = period_limit_field(time_period)
    toll_group = df[TOLL_GROUP_FIELD] if TOLL_GROUP_FIELD in df.columns else 0
    period_limit = df[limit_field] if limit_field in df.columns else 0
    df["is_hov"] = ((toll_group == 2) | (period_limit == 2) | (period_limit == 3)).astype(int)
    return df


def _filter_analysis_links(
    df: pd.DataFrame,
    *,
    filter_to_nvta_jurisdictions: bool,
) -> pd.DataFrame:
    """Keep roadway links, optionally limited to the legacy NVTA TAZ range."""

    mask = pd.Series(True, index=df.index)
    if FACILITY_TYPE_FIELD in df.columns:
        mask &= pd.to_numeric(df[FACILITY_TYPE_FIELD], errors="coerce").fillna(0) > 0
    if filter_to_nvta_jurisdictions and TAZ_FIELD in df.columns:
        taz = pd.to_numeric(df[TAZ_FIELD], errors="coerce")
        mask &= (taz > 1404) & (taz < 2820)
    return df.loc[mask].copy()


def _mode_definitions(network_dir: str | Path, period: str) -> dict[str, dict[str, float]]:
    """Read assignment occupancies/PCEs; use named NVTA defaults for legacy runs."""
    from nvta_taplite_workflow.dtalite4cube.settings.dtalite_settings_config import MODE_TYPE_CONFIG

    try:
        path = resolve_period_file(network_dir, period, "mode_type.csv")
    except FileNotFoundError:
        logger.warning("%s mode_type.csv missing; using packaged NVTA occupancy/PCE defaults.", period)
        records = MODE_TYPE_CONFIG.get(period.lower(), MODE_TYPE_CONFIG["am"])
    else:
        records = pd.read_csv(path).to_dict(orient="records")
    modes = {}
    for record in records:
        name = str(record["mode_type"]).strip().lower()
        occ, pce = float(record["occ"]), float(record.get("pce", 1))
        if not name or name in modes or not np.isfinite(occ) or occ <= 0 or not np.isfinite(pce) or pce <= 0:
            raise ValueError(f"Invalid/duplicate mode occupancy or PCE for {name!r}.")
        modes[name] = {"occ": occ, "pce": pce}
    if not modes:
        raise ValueError("mode_type.csv must define at least one mode.")
    return modes


def _ensure_performance_columns(df: pd.DataFrame, length_unit: str, speed_unit: str, modes=None) -> pd.DataFrame:
    from .performance_measures import normalize_measures

    if modes is None:
        from nvta_taplite_workflow.dtalite4cube.settings.dtalite_settings_config import MODE_TYPE_CONFIG
        modes = {row["mode_type"]: {"occ": row["occ"], "pce": row["pce"]} for row in MODE_TYPE_CONFIG["am"]}
    return normalize_measures(df, modes=modes, length_unit=length_unit, speed_unit=speed_unit)

def _add_trip_columns(df: pd.DataFrame, modes=None) -> pd.DataFrame:
    from .performance_measures import exposure
    mode_type_to_occupancy = {name: values["occ"] for name, values in modes.items()} if modes else {"sov": 1, "hov2": 2, "hov3": 3.5, "com": 1, "trk": 1, "apv": 1.6}
    for column in ["trip_person_delay", "trip_person_hour", "trip_person_mile", "trip_vehicle_mile", "trip_vehicle_hour", "trip_trk_vehicle_mile", "trip_trk_vehicle_hour"]:
        df[column] = np.nan

    if DISTRICT_ID_FIELD not in df.columns:
        return df

    for district_id in district_id_name_mapping:
        district_mask = df[DISTRICT_ID_FIELD] == district_id
        if not district_mask.any():
            continue
        expected_columns = [f"person_vol_district_{district_id}_{mode}" for mode in mode_type_to_occupancy]
        if not all(column in df for column in expected_columns):
            continue
        total_trip_vol = np.zeros(district_mask.sum(), dtype=float)
        total_veh_volume = np.zeros(district_mask.sum(), dtype=float)
        for mode_type, occupancy in mode_type_to_occupancy.items():
            person_col = f"person_vol_district_{district_id}_{mode_type}"
            if person_col not in df.columns:
                continue
            values = pd.to_numeric(df.loc[district_mask, person_col], errors="coerce").to_numpy()
            total_trip_vol += values
            total_veh_volume += values / occupancy

        df.loc[district_mask, f"person_vol_district_{district_id}"] = total_trip_vol
        df.loc[district_mask, f"veh_vol_district_{district_id}"] = total_veh_volume
        for prefix, volumes in [("trip_person", total_trip_vol), ("trip_vehicle", total_veh_volume)]:
            count = pd.Series(volumes, index=df.index[district_mask])
            for suffix, source in [("hour", TRAVEL_TIME_FIELD), ("mile", "length")]:
                df.loc[district_mask, f"{prefix}_{suffix}"] = exposure(count, df.loc[district_mask, source])
        count = pd.Series(total_trip_vol, index=df.index[district_mask])
        df.loc[district_mask, "trip_person_delay"] = exposure(count, df.loc[district_mask, "delay"])

        truck_col = f"person_vol_district_{district_id}_trk"
        if "trk" in mode_type_to_occupancy:
            truck_values = pd.to_numeric(df.loc[district_mask, truck_col], errors="coerce").to_numpy() / mode_type_to_occupancy["trk"]
            count = pd.Series(truck_values, index=df.index[district_mask])
            df.loc[district_mask, "trip_trk_vehicle_mile"] = exposure(count, df.loc[district_mask, "length"])
            df.loc[district_mask, "trip_trk_vehicle_hour"] = exposure(count, df.loc[district_mask, TRAVEL_TIME_FIELD])
        else:
            known = district_mask & df[f"person_vol_district_{district_id}"].notna()
            df.loc[known, ["trip_trk_vehicle_mile", "trip_trk_vehicle_hour"]] = 0.0

    return df


def link_performance_preprocess(
    network_dir,
    time_period_list,
    length_unit="mile",
    speed_unit="mph",
    developer_mode=0,
    period_range_list=None,
    filter_to_nvta_jurisdictions=True,
    output_filename="link_performance_combined_processed.csv",
):
    network_dir = resolve_dtalite_workdir(network_dir)
    if length_unit not in {"mile", "meter"} or speed_unit not in {"mph", "kph"}:
        raise ValueError("Invalid units. Length must be 'mile' or 'meter', and speed must be 'mph' or 'kph'.")
    if (length_unit == "mile" and speed_unit == "kph") or (length_unit == "meter" and speed_unit == "mph"):
        raise ValueError("Invalid unit combination. Use 'mile' with 'mph' or 'meter' with 'kph'.")

    period_ranges = (
        period_range_mapping(time_period_list, period_range_list)
        if period_range_list is not None
        else {}
    )
    processed_by_period = {}
    for time_period in time_period_list:
        period_key = time_period.lower()
        link_performance_path = resolve_period_file(network_dir, period_key, LINK_PERFORMANCE_FILENAME)
        link_path = resolve_period_file(network_dir, period_key, LINK_FILENAME)
        logger.info("Loading %s link performance from %s", period_key, link_performance_path)

        link_performance_df = _read_nonempty_csv(link_performance_path)
        if period_key in period_ranges:
            link_performance_df = retain_relevant_speed_columns(
                link_performance_df,
                period_ranges[period_key],
            )
        link_performance_df["time_period"] = period_key
        link_df = _ensure_link_fields(_read_nonempty_csv(link_path), period_key)

        required_fields = [
            LINK_ID_FIELD,
            FROM_NODE_ID_FIELD,
            TO_NODE_ID_FIELD,
            LINK_TYPE_FIELD,
            FREE_SPEED_FIELD,
            "lanes",
            LENGTH_FIELD,
            LEGACY_LENGTH_MILE_FIELD,
            "vdf_length_mi",
            "vdf_free_speed_mph",
            "vdf_fftt",
            TAZ_FIELD,
            DISTRICT_ID_FIELD,
            FACILITY_TYPE_FIELD,
            TOLL_GROUP_FIELD,
            period_limit_field(period_key),
            GEOMETRY_FIELD,
            STREET_NAME_FIELD,
        ]
        link_performance_df = _merge_missing_fields(link_performance_df, link_df, required_fields)
        link_performance_df = _add_hov_flag(link_performance_df, period_key)
        link_performance_df = _filter_analysis_links(
            link_performance_df,
            filter_to_nvta_jurisdictions=filter_to_nvta_jurisdictions,
        )

        if link_performance_df.empty or pd.to_numeric(link_performance_df.get(VOLUME_FIELD, 0), errors="coerce").sum() < 0.5:
            logger.warning("%s link performance is empty after filtering or has very low volume.", period_key)
            continue

        modes = _mode_definitions(network_dir, period_key)
        link_performance_df = _ensure_performance_columns(link_performance_df, length_unit, speed_unit, modes)
        if period_key in period_ranges:
            from .time_dependent_speeds import parse_period_range_minutes
            start, end = parse_period_range_minutes(period_ranges[period_key])
            duration = ((end - start) % 1440 or 1440) / 60
            link_performance_df[SEVERE_CONGESTION_FIELD] = pd.to_numeric(link_performance_df[SEVERE_CONGESTION_FIELD], errors="coerce").clip(lower=0, upper=duration)
            link_performance_df["length_weighted_P"] = link_performance_df[SEVERE_CONGESTION_FIELD] * link_performance_df["length"]
        link_performance_df = _add_trip_columns(link_performance_df, modes)
        hov_flag_mask = link_performance_df["is_hov"] == 1
        for name in ["delay", "vehicle_delay", "person_delay", "person_hour", "person_mile"]:
            link_performance_df[f"hov_{name}"] = link_performance_df[name].where(hov_flag_mask, 0.0)
        for name in ["person_delay", "person_hour", "person_mile"]:
            trip = link_performance_df[f"trip_{name}"]
            link_performance_df[f"trip_hov_{name}"] = trip.where(hov_flag_mask, 0.0).where(trip.notna())
        processed_by_period[period_key] = link_performance_df

    if not processed_by_period:
        raise ValueError("No valid link_performance files were loaded to combine.")

    combined = pd.concat(
        [
            processed_by_period[period.lower()]
            for period in time_period_list
            if period.lower() in processed_by_period
        ],
        axis=0,
        ignore_index=True,
        sort=False,
    )
    output_path = Path(network_dir) / output_filename
    output_path.parent.mkdir(parents=True, exist_ok=True)
    combined.to_csv(output_path, index=False)
    logger.info("Processed link performance data saved to: %s", output_path)
    return combined
