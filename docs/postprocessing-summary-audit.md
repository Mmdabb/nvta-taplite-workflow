# rc9 postprocessing summary audit

Audit date: December 9, 2026. Branch: `codex/postprocessing-person-hours-audit`.
The fixes are prepared as `0.1.0rc10` and have not been published to PyPI.

## Release consistency

- At audit start, GitHub `main` and tag `v0.1.0rc9` resolve to commit
  `68bf6184fea946d1f539a24cd911a695aa8c02d2`.
- GitHub's package metadata and PyPI both declare `0.1.0rc9`.
- The downloaded PyPI wheel SHA256 is
  `4287969f7c221106339d7305f9d6575cf4376febf0f06b1eb54f6b919cf6db66`,
  matching the checksum published in PyPI's release metadata.
- All 85 packaged runtime/resource files match the rc9 checkout (line endings
  normalized for text; binary resources compared exactly).
- The workspace initially remained on the older rc8 feature branch. This audit
  branch was created from the current published rc9 commit, preserving unrelated
  untracked local files. No calibration resources are changed by these fixes.

## Confirmed causes

1. The previous field mapping treated raw `volume` as person volume and also
   used it as vehicle volume, making `person_hour == vehicle_hour` by construction.
2. Native `travel_time` and `vdf_fftt` are in minutes. Postprocessing multiplied
   raw minutes by counts without dividing by 60 when labeling results as hours.
3. Free-flow time was recomputed with mile lengths divided by generic network
   `free_speed`, which is km/h in converted networks. The resulting free-flow
   hours were then subtracted from congested minutes, corrupting delay.
4. Truck, HOV and trip-related hour measures inherited the time-unit problem.
5. Missing district-trip inputs were initialized to zero, falsely implying
   zero activity. Standard kernel outputs do not contain the required
   `person_vol_district_{district}_{mode}` columns.
6. Congestion duration was capped after averaging, rather than per link before
   aggregation. Daily summaries used period means and repeated link lengths
   instead of accumulating daily duration for each unique directed link.

## Input definitions and normalization

Native `link_performance.csv` remains unchanged. Its `volume` is total
PCE-weighted assignment volume, `mod_vol_{mode}` is vehicle count for that
mode, `travel_time`/`vdf_fftt` are minutes, and uppercase `PHT`/`VHT` are native
kernel hours. The kernel's VHT uses PCE-weighted volume, so it equals physical
vehicle-hours only when all PCE factors are 1, as in the standard NVTA setup.

Postprocessing reads each period's `mode_type.csv` for `occ` (people/vehicle)
and `pce`. Packaged NVTA mode defaults are used with a warning only when that
file is absent. Unconfigured mode columns and invalid occupancies fail clearly.

Canonical outputs:

- `vehicle_volume = sum(mod_vol_mode)` (physical vehicles, not PCE).
- `person_volume = sum(mod_vol_mode * occ_mode)`.
- Explicit existing person/vehicle totals are respected. Native PMT or PHT can
  recover missing person counts if sufficient distance/time data exist.
  Person measures remain unknown if no person information is available;
  they are not silently set equal to vehicle measures.
- `length` and `length_in_mile` are miles, preferring explicit `vdf_length_mi`
  or `length_in_mile` over generic metric lengths.
- `free_speed_mph` uses explicit mph fields before converting generic km/h.
- New `travel_time_hours = travel_time / 60`; native `travel_time` is preserved
  in minutes. When raw time is missing, distance/speed supplies the fallback.
- `fftt = vdf_fftt / 60`, or distance/free-speed if native free-flow time is absent.
- `delay = max(travel_time_hours - fftt, 0)` in hours per traversal.

People and vehicle counts may legitimately be equal for single-occupant demand.
The fix removes the forced equality; it does not force them to differ.

## Summary measures checked

Let N be vehicle count, Q person count, L miles, T congested hours, F free-flow
hours, d = max(T-F, 0). Additive values are summed over links/periods:

| Summary field | Definition / units |
|---|---|
| `person_hour` | Q*T; person-hours traveled (PHT) |
| `vehicle_hour` | N*T; vehicle-hours traveled (VHT) |
| `person_delay` | Q*d; **person-hours of delay**, not minutes or total PHT |
| `vehicle_delay` | N*d; vehicle-hours of delay (new explicit field) |
| `person_mile` | Q*L; person-miles traveled |
| `vehicle_mile` | N*L; vehicle-miles traveled |
| `delay` | d, summed over links; unweighted link-traversal hours for backward compatibility. Use weighted delay fields for network delay totals. |
| `mile_over_hour` | Sum(person-miles) / sum(person-hours); person-weighted average mph |
| `vehicle_mile_over_hour` | Sum(vehicle-miles) / sum(vehicle-hours) |
| `delay_over_hour` | Sum(person-hours of delay) / sum(person-hours traveled); dimensionless fraction |
| `trk_vehicle_hour`, `trk_vehicle_mile` | Actual `mod_vol_trk` vehicle counts times T or L |
| `trk_mile_over_hour` | Truck vehicle-miles / truck vehicle-hours |
| `hov_*` | Same measures on links flagged as HOV facilities by existing TOLLGRP/period-limit rules; **not** HOV-mode-only totals on all roadways |
| `hov_person_hour` | HOV-facility PHT, now included in the summary CSV |
| `hov_vehicle_delay` | HOV-facility vehicle-hours of delay, now explicit |
| `trip_*` | Require district-specific per-mode person flow inputs; unavailable inputs produce blanks. When supplied, convert persons back to vehicles using actual occupancies. |
| Severe duration per period | Clip each link's supplied severe hours to [0, period hours], then calculate max, mean and length-weighted mean |
| Severe duration overall | Sum severe hours for each unique directed link over periods, then calculate max, mean and length-weighted mean over unique links |

Ratios are computed from summed numerators/denominators, never by averaging
link or district ratios. Zero denominators return blank rather than an
artificial floor. Unknown exposure inputs are not replaced with zero; known
zero demand has zero exposure. The rc10 audit used six decimal places in its
summary CSVs. Current statistics exports use two decimal places.

Daily congestion statistics now describe accumulated hours per link during the
modeled day. They should not be interpreted as the longest continuous episode.
District-trip measures, if supplied, are district-attributed link exposures;
complete trip/path outcomes cannot be inferred from aggregate link flows.

## Tests and empirical results

All 121 tests in the full project suite pass.

The regression suite contains hand-calculated mixed-occupancy examples, a
non-unit truck PCE case, custom mode occupancies, explicit minute/km/h inputs,
zero and missing data, missing district-trip data, truck occupancy conversion,
HOV exposures, per-district/period/daily reconciliation, ratio definitions and
per-link congestion capping/daily accumulation.

The completed existing true-shape assignment was reprocessed on input copies;
assignment itself was not rerun. The independent validator checks all eight
primary exposure measures for every exported link and period against equations
implemented separately from the production calculation code.

| Regional period | rc9 summary PHT = VHT (incorrect) | Corrected VHT | Corrected PHT | Corrected person-hours delay |
|---|---:|---:|---:|---:|
| AM | 48,044,715.67 | 800,745.26 | 976,664.66 | 300,459.04 |
| MD | 85,985,536.53 | 1,433,092.28 | 1,881,184.45 | 544,411.90 |
| PM | 81,014,537.51 | 1,350,242.29 | 1,800,970.08 | 627,675.65 |
| NT | 43,944,233.38 | 732,403.89 | 1,000,735.05 | 78,939.41 |

The corrected values closely match native kernel VHT/PHT. Small differences
are expected because the native CSV rounds travel times to four decimal
minutes and mode counts to six decimals, while native exposure columns were
calculated before that rounding. The C++ kernel also stores occupancy constants
as single-precision floats (for example, 1.6 becomes approximately 1.60000002384),
whereas postprocessing reads the decimal occupancies with double precision.
The validator compares the derived metrics
to independently recalculated values using those same exported inputs.

Coverage: 50,236 jurisdiction link/period records and 133,386 regional records
(183,622 combined). Eight additive metrics, period and daily totals, three
main ratios, and missing-trip behavior pass independent checks. All copied
source-file SHA256 hashes remain unchanged.

A direct comparison against all four native `PHT`, `PMT`, `VHT`, and `VMT`
columns also passes for AM, MD, PM, NT and their total, for both scopes (40
aggregate comparisons). Matching directed node-pair rosters and identical
roadway/TAZ filtering were verified. Each individual link's metric difference
is within a calculated bound covering the saved CSV precision and the kernel's
single-precision occupancies. All PCEs are 1 in this test, making native
PCE-weighted VHT/VMT comparable to physical-vehicle VHT/VMT. The largest
aggregate relative difference is 0.00012332%; period sums reconcile to the
overall summary within its six-decimal output precision. Details are saved
as `native_summary_comparison.csv` and `native_summary_comparison.json` in the
same local results folder. Original source files remain unchanged.

Reproduce with:

```powershell
python -m unittest discover -s tests -p test_performance_measures.py -v
python scripts/validate_summary_metrics.py --source nvta-run/DTALiteNetworkInput_TRUESHP_run --output nvta-run/NEW_AUDIT_FOLDER
```

Actual results: `nvta-run/rc9-postprocessing-audit/corrected-true-shape/`,
including both combined/statistics scopes, `summary_audit.csv`, and
`summary_audit.json`. PyPI rc9 remains unchanged. This branch prepares version
`0.1.0rc10` for release after review and merge.
