# Integrated QVDF Speed Smoother 1.0.0

This subpackage is the NVTA workflow integration of the TAPLite QVDF time-dependent speed
construction, rate enforcers, boundary smoothing, multiprocessing, and atomic
`link_performance.csv` write-back.

Normal users do not run it separately. `run_assignment.py` calls it after all
requested TAPLite periods succeed and before downstream postprocessing combines
the period link-performance files.

## Requirements

- Python 3.11
- Windows, Linux, or macOS
- `psutil` is installed by `setup_environment.bat` for automatic free-core
  allocation and memory reporting. Manual worker selection and the
  single-process fallback do not require it.

## Expected scenario structure

The scenario directory must contain one folder for every requested period.
Period names are not hard-coded, but the selected periods must be adjacent.

```text
assignment/
  am/
    settings.csv
    link.csv
    link_performance.csv
  md/
    settings.csv
    link.csv
    link_performance.csv
  pm/
    settings.csv
    link.csv
    link_performance.csv
  nt/
    settings.csv
    link.csv
    link_performance.csv
```

The actual start and end hours are read from each period's `settings.csv`.

### Adaptation when network or demand changes

The assignment pipeline compares network and per-period demand content with
the packaged calibrated reference, including the demand actually supplied to
the kernel. The original profile and write-back behavior is used for matching
base inputs. An edited base network, overload test or future scenario uses
the same completed assignment and adapts the reporting profiles in Python.

For inherited speed anchors, the adjustment is the change in assigned speed
between base and current conditions, multiplied by a weight that reaches one
at a 20% change in the representative boundary speed. Adjacent periods share
a boundary calculated using their assigned speeds. Missing anchors use the
current assigned speeds. Below-cutoff boundaries are allowed because an
episode may extend across a period boundary.

Inherited T2 values continue to govern existing congestion episodes. A
previously blank T2 is inferred at the period midpoint when DOC is at least
1.0, has increased by at least 0.2, and normalized speed is below capacity
speed and has fallen by at least 0.1. The activation comparison normalizes
both scenarios by 75% of free-flow speed. Without comparable base data,
the initial rule requires DOC at least 1.0 and assigned speed below 90%
of that cutoff. These are planning assumptions, not observed future episodes.
Centroid connectors and inactive links cannot acquire an inferred T2.

The AM/MD/PM reference speeds are from the bounded-mode-2 base calibration.
NT uses the archived true-shape baseline assignment with the same base OD
inputs. The original base and network-transfer dictionaries are read-only.
Each adaptive run saves effective anchors, timing decisions and input hashes
under `NVTA_Adaptive_Speed_Profiles` beside the scenario network.

## Normal production use

```powershell
python run_assignment.py `
  --scenario-dir "C:\path\to\scenario" `
  --output-dir "C:\path\to\assignment" `
  --qvdf-smoothing true `
  --qvdf-smoother-workers auto `
  --qvdf-smoother-backup true
```

The batch launcher accepts the same options. For exactly six smoother workers,
replace `auto` with `6`. Both automatic and manual selection are capped at 20
workers by the NVTA workflow.

For developer-only manual use from an installed environment:

```powershell
python -m nvta_taplite_workflow.dtalite4cube.qvdf_smoother `
  --scenario-dir "C:\path\to\assignment" `
  --periods am md pm nt `
  --workers auto `
  --write-back
```

Omit `--write-back` in the developer command for a computation-only validation run. The JSON report is
written to `qvdf_batch_report.json` inside the scenario directory unless a
different path is supplied with `--report`.

## Safety and output behavior

- Base smoothing replaces only `spd_mph_*` columns. Adaptive smoothing also
  updates QVDF reporting diagnostics, with assigned `speed_mph`, `volume`,
  travel time and assignment VHT/PHT preserved and hashed before installation.
- Output speed values use nine decimal places by default so CSV rounding does
  not defeat the acceleration constraint.
- The program refuses write-back if any link fails or either the computed or
  serialized profile violates a constraint.
- All period outputs are validated before atomic installation.
- Backups are enabled by default and are named
  `link_performance.pre-qvdf-<timestamp>.csv`. Use `--no-backup` only when the
  complete scenario is already a disposable copy.
- If multiprocessing is unavailable, processing falls back to one worker and
  records the reason in the report.
- A UNC scenario uses an automatically cleaned database in the local system
  temporary folder; final results and the report stay on the scenario share.
  `NVTA_QVDF_TEMP_DIR` may select an approved absolute local scratch folder.

## Default enforcers

- Maximum five-minute speed change: 8 mph
- Rolling window: 3 five-minute intervals
- Maximum rolling average absolute change: 4 mph per interval
- Maximum acceleration/secant-slope change: 576 mph/hour²
- Monotone cubic Hermite smoothing across adjacent period boundaries
- One-sample feasibility look-ahead to prevent a legal increment from making
  the next increment impossible

Use `python -m nvta_taplite_workflow.dtalite4cube.qvdf_smoother --help` for all
developer CLI overrides and options.
