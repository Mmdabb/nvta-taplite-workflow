# Permanent NVTA client launchers

Run `setup_environment.bat` to create or rebuild the Miniforge environment.
Setup uses the full conda-forge package index and lets Conda select a Python
3.11 patch release and its matching runtime. Then use either the Python or
batch launchers with the documented command arguments.

Use `update_environment.bat` to install future workflow and resource releases
into a working environment. Routine updates run through PyPI and do not solve
or rebuild the Conda environment.

When `<Scenario>\Outputs\DTALite` exists, network conversion, demand conversion,
assignment, and postprocessing all use that folder automatically. If it does
not exist, they use `<Scenario>` directly. Future-network calibration transfer
is automatic when network conversion is enabled. The workflow creates or
reuses a fingerprint-matched `NVTA_Attribute_Transfer` folder beside the
scenario shapefile; clients do not select or manage dictionary files. Moving
the shapefile to another folder is a first-time run at that location;
dictionaries are never reused across shapefile folders.

The client folder may be placed on a local, mapped, or UNC network path. Logs
from assignment runs are written under the selected output's `logs` folder,
with the caller's `logs` folder used only as a fallback.

## Python launchers

From this folder, with the environment active:

```powershell
python run_assignment.py --scenario-dir "C:\path\to\scenario"
python run_postprocessing.py "C:\path\to\scenario"
```

Without activation, use your Miniforge `conda.exe`:

```powershell
conda run --no-capture-output -n dtalite_pipeline python run_assignment.py --scenario-dir "C:\path\to\scenario"
conda run --no-capture-output -n dtalite_pipeline python run_postprocessing.py "C:\path\to\scenario"
```

## Batch launchers

These locate Miniforge and call the same installed Python entry points:

```bat
run_assignment.bat --scenario-dir "C:\path\to\scenario"
run_postprocessing.bat "C:\path\to\scenario"
```
