## Peri-Head Distance Coding in the Mouse Brainstem

This project describes the conversion to NWB format of the experimental data for the **Peri-Head Distance Coding in the Mouse Brainstem** project. 

### Raw data formats

| Data type | Format |
|-----------|-------|
| Electrophysiology recordings | Blackrock `.nsx`,  `.ccf`, `.nev` files |
| Behavior videos | MP4 recordings |
| Task parameters | TTLs extracted from Blackrock files, `.csv`, `.mat`, `.dat` files|
| Optogenetic stimulation settings | Text, `.csv` files |
| Experimental metadata | `WallPassing_StatusTable.xlsx`, `.json` files|

### Data organization

The raw files are organized within a session folder as follows:

```
PrV_Wall_Recordings/
└── <date>_sp/
    └── session_<session_number>/
        ├── session.mat
        ├── ephys/
        │   ├── <basename>.ccf, <basename>.nev, <basename>.ns2, <basename>.ns5, <basename>.ns6 (Blackrock files)
        |   ├── <basename>.mat (HCCE loop output, session metadata, never use)    
        │   ├── <basename>_info.json (session metadata)
        │   ├── <basename>_vSyncTTLs.dat (video synchronization TTLs)
        │   ├── spikeWaveforms_<basename>.mat (spike waveforms extracted from kilosort outputs)
        │   ├── spike_times.mat (spike times extracted from kilosort outputs)
        │   ├── trialInfo_<subject_id>_<date>.csv (trial info)
        │   ├── trialInfo_<subject_id>_cut_<date>.csv (additional trial info)
        │   ├── zaber_log_*<subject_id>.mat (trial info, copy of .csv)
        │   ├── zaber_log_*<subject_id>_cut.mat (additional trial info, copy of .csv)
        │   └── SpikeSorting/
        │       ├── ephys.batch (batch file for spike sorting multiple sessions)
        │       ├── fileInfo.mat (file information for spike sorting)
        │       ├── <probe_config>.json (probe configuration for spike sorting)
        │       └── <basename>/
        |           ├── <basename>_export.bin
        |           ├── <basename>_recInfi.mat
        |           ├── <basename>_spikes.mat
        |           ├── <basename>_trialTTLs.csv (TTL timestamps)
        |           ├── <basename>_trialTTLs.dat
        |           ├── <basename>_vSyncTTLs.dat
        |           ├── <probe_config>.json (probe configuration for spike sorting)
        |           ├── <probe_config>_KSchanMap.mat (probe configuration for spike sorting)
        |           ├── W<basename>_KSconfigFile.m
        │           └── kilosort2/
        │               ├── amplitudes.npy
        │               ├── channel_map.npy
        │               ├── channel_positions.npy
        │               ├── cluster_*.tsv
        │               ├── params.py
        │               ├── pc_features.npy
        │               ├── pc_feature_ind.npy
        │               ├── phy.log
        │               ├── rez2.mat
        │               ├── spike_*.npy
        │               ├── template*.npy
        │               ├── whitening_mat*.npy
        │               └── .phy/
        │                   ├── new_cluster_id.json
        │                   ├── spikes_per_cluster.pkl
        │                   └── state.json
        └── video/
            ├── *.mp4 (behavior recordings, cut in segments)
            ├── frametimes.* (.csv and .mat)
            ├── metadata.csv (video metadata)
            └── writer_frametimes.mat (from video writer)
```
`basename` is defined as: `<date>_sp_<subject_id>_<session_id>`

The session metadata and file paths are recorded in an Excel spreadsheet (see [Excel spreadsheet structure](#excel-spreadsheet-structure)).

### Conversion overview

There are two conversion paths in this folder. The **current DANDI upload uses the manuscript processed-data pipeline** described in [Processed manuscript-data pipeline](#processed-manuscript-data-pipeline). The older raw-session prototype is kept for reference but is not the upload path used for XiaoSeversonEtAl2026.

| Path | Scripts | Status | Contents |
|------|---------|--------|----------|
| **Processed manuscript-data pipeline** | `export_processed_data.m` → `convert_processed_to_nwb.py` | Current DANDI path | Kilosort2 spike times, trials, unit classifications, tuning curves, PSTHs, trial log |
| **Raw-session prototype** | `convert_to_nwb.py` | Reference/prototype | Discovers raw session folders and writes spike times, trial CSV data, optogenetic intervals, electrode metadata; raw Blackrock/video conversion remains future work |

Use `convert_processed_to_nwb.py` for the processed NWB files uploaded to DANDI. Do not confuse it with `convert_to_nwb.py`, which was an earlier general session-ingestion prototype.

### Excel spreadsheet structure

`WallPassing_StatusTable_frozen_20250701.xlsx` contains a `mouse log` sheet and one sheet per experiment type.

**Mouse log columns used:**
- `Mouse ID` → subject ID
- `Date of Birth` → used to compute age in ISO 8601 format (e.g. `P120D`)
- `Sex`
- `Mouse line` → stored as genotype/strain
- `Experiment` → subject description

**Experiment sheet columns used (names normalised to lowercase):**
- `mouse_id`, `date` (YYYYMMDD), `session` (number)
- `probe`, `electrode_loc` → probe device and recording location
- `task(s)_presented` → session description
- `spike_sorting` / `spike_sorting_done` → controls whether session is processed
- Any additional columns are preserved as session-level metadata

## Processed manuscript-data pipeline

This is the pipeline used for the DANDI-ready NWB files for XiaoSeversonEtAl2026. It converts the processed MATLAB analysis tables into one NWB file per session. The files contain Kilosort2-sorted units, tuning curves, PSTHs, trial metadata, and enough metadata to reproduce the manuscript figure-level processed analyses. Raw electrophysiology and video are not included in this processed-data upload.

**Input data** (from dedicated NESE folder):  
`/orcd/archive/fan_wang/001/all_staff/Kyle/Publications/XiaoSeversonEtAl2026/NWB/`
- `sessionTable_naive.mat` — pass times, wall distances, trial conditions per session
- `unitTable_naive.mat` — spike times, trial inclusion flags per unit
- `tuningTable_PrV_stats.mat` — tuning curves, classifications, statistics
- `PSTH_naive.mat` — per-unit, per-trial firing rate matrices

**Intermediate exports** and **NWB files** are written to:  
`/orcd/scratch/bcs/002/Vincent/XiaoSeversonEtAl2026/NWB/`

### Pipeline steps

Because the MATLAB `.mat` files contain table objects not readable by Python (scipy/h5py), conversion is split into two steps:

#### A. MATLAB export
Exports each session to a v7.3 HDF5-compatible `.mat` (flat struct, no table objects).

```bash
module load matlab/matlab-2025b
matlab -nodisplay -nosplash -batch "run('export_processed_data.m')"
```

Output: one `.mat` per session in `intermediate_exports/`.  
SLURM: `sbatch run_matlab_export.sh` (2 h, 32 GB)

#### B. Python NWB conversion
Reads per-session exports and writes NWB files.

```bash
cd /orcd/home/002/prevosto/Code/NWB/wanglab_nwb
.venv/bin/python "projects/Peri-head distance PrV/convert_processed_to_nwb.py" \
    --input-dir /orcd/scratch/bcs/002/Vincent/XiaoSeversonEtAl2026/NWB/intermediate_exports \
    --output-dir /orcd/scratch/bcs/002/Vincent/XiaoSeversonEtAl2026/NWB/nwb_files \
    --overwrite
```

Single session only: `--session 20221212_sp_session_2`  
SLURM: `sbatch run_nwb_conversion.sh` (chains after the MATLAB export job, includes nwbinspector validation)

### NWB file structure

Each NWB file contains:
| Container | Content |
|-----------|---------|
| `trials` (TimeIntervals) | Pass start/stop times, wall distance per trial, trial condition |
| `units` (Units) | Spike times, tuning classification, per-trial inclusion flag |
| `processing/wall_tuning` | Tuning curves (mean/SEM FR, z-scored FR per distance), statistics |
| `processing/psth` | Event-aligned firing rate analysis tables, with explicit baseline/pass time axes and per-unit trial × time-bin matrices |
| `processing/trial_log` | Raw Zaber trial log (all trials including filtered ones) |

#### Tuning distance convention

The trials table preserves measured wall distance per pass. For manuscript tuning analyses, trials with wall distance `<6 mm` or `>24 mm` are excluded, and accepted trials are grouped into 2-mm wall-distance bins. The `processing/wall_tuning/distance_axis` table stores the physical distance labels used for those bins. For example, in the checked 20250327 sessions, `7.323 mm` corresponds to the `6-8 mm` accepted-distance bin. Sessions were accepted for this processed dataset only when at least 9 unique distances were presented in the 6-24 mm range.

All sorted units are retained in the NWB `units` table, including untuned, proximity, map, ambiguous, suppressed, and low-firing units. A re-user can recover the unit classification table directly from the `units` columns: `unit_label`, `wall_responsive`, `wall_tuned`, `activated`, `suppressed`, `tuning_type`, `pref_dist_index`, `pref_dist_mm`, `low_firing`, and `trial_include`.

#### Dataset-level unit table

To make cross-session reuse easier, `export_units_table_from_nwb.py` scans one or more NWB files and writes a CSV with one row per unit. The exported table includes session metadata, subject metadata, spike count, trial inclusion counts, the tuning distance axis, and the unit-level tuning/classification columns.

```bash
python export_units_table_from_nwb.py /path/to/nwb_files \
    --output /path/to/unit_tuning_summary.csv
```

Use `--recursive` to search nested folders, `--include-trial-include` to include the full per-unit trial-inclusion vector as a compact 0/1 string, and `--float-digits` to control decimal rounding in the exported CSV. This helper script should be uploaded with the Dandiset code assets so users can regenerate a dataset-wide unit summary table from downloaded NWB files.

### Validation and spot checks

After conversion, validate the NWB files:

```bash
.venv/bin/dandi validate /orcd/scratch/bcs/002/Vincent/XiaoSeversonEtAl2026/NWB/nwb_files

.venv/bin/nwbinspector /orcd/scratch/bcs/002/Vincent/XiaoSeversonEtAl2026/NWB/nwb_files
```

When validating a plain `nwb_files/` folder, `dandi validate` may report `DANDI.NO_DANDISET_FOUND`; this is expected until files are placed inside a Dandiset folder with `dandiset.yaml`. The expected NWBInspector result after the current conversion is best-practice suggestions only, mainly custom processing module names (`wall_tuning`, `trial_log`, `psth`). A session with an all-NaN `stats_p_map` column is acceptable if no units in that session have map-test p-values; the column is retained for schema consistency across files.

Generate and inspect the dataset-level unit table:

```bash
.venv/bin/python "projects/Peri-head distance PrV/export_units_table_from_nwb.py" \
    /orcd/scratch/bcs/002/Vincent/XiaoSeversonEtAl2026/NWB/nwb_files \
    --output /orcd/scratch/bcs/002/Vincent/XiaoSeversonEtAl2026/NWB/unit_tuning_summary.csv

head -5 /orcd/scratch/bcs/002/Vincent/XiaoSeversonEtAl2026/NWB/unit_tuning_summary.csv
```

Spot-check that the cutting session carries cutting metadata and that preferred distances are in physical units:

```bash
.venv/bin/python - <<'PY'
from pynwb import NWBHDF5IO

p = "/orcd/scratch/bcs/002/Vincent/XiaoSeversonEtAl2026/NWB/nwb_files/20250327_sp_session_2.nwb"
with NWBHDF5IO(p, "r", load_namespaces=True) as io:
    nwb = io.read()
    print(nwb.session_description)
    print(nwb.subject.description)
    print(nwb.units.to_dataframe()[["unit_label", "tuning_type", "pref_dist_index", "pref_dist_mm"]].head())
PY
```

### Preparing and uploading to DANDI

The upload workspace should be separate from the scratch conversion outputs. The recommended organization is:

```text
/Path/to/XiaoSeversonEtAl2026/NWB/
├── nwb_files/                    # regenerated conversion outputs
├── unit_tuning_summary.csv        # regenerated dataset-level unit table
└── dandi_001687/
    └── 001687/
        ├── dandiset.yaml
        ├── sub-*/                 # files created by dandi organize
        ├── derivatives/
        │   └── unit_tuning_summary.csv
        └── code/
            └── peri-head-distance-prv/
                ├── export_units_table_from_nwb.py
                ├── plot_figure2_from_nwb.py
                ├── README.md
                └── requirements.txt
```

`prepare_dandi_export.sh` prepares that workspace. By default it downloads/reuses the Dandiset workspace, regenerates `unit_tuning_summary.csv`, copies helper code into `code/peri-head-distance-prv/`, copies the summary CSV into `derivatives/`, and runs `dandi organize` as a dry run:

```bash
bash "projects/Peri-head distance PrV/prepare_dandi_export.sh"
```
Note: the Python keyring library may try to create a fallback encrypted store ("Please set a password for your new keyring:"). If you encounter this, and don't want to set up a keyring, you can disable it before running the script with:
```sh
export PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring
```

If the dry run looks right, organize and validate the Dandiset workspace:

```bash
bash "projects/Peri-head distance PrV/prepare_dandi_export.sh" --apply
```

After validation passes, set the DANDI API key and upload:

```bash
export DANDI_API_KEY=<your-key>  # from https://dandiarchive.org/user/settings
bash "projects/Peri-head distance PrV/prepare_dandi_export.sh" --upload
```

The older `/orcd/scratch/bcs/002/Vincent/XiaoSeversonEtAl2026/NWB/upload_to_dandi.sh` script can also be used for NWB-only uploads, but it does not copy the unit-summary CSV or helper code assets unless updated similarly.

### DANDISET
https://dandiarchive.org/dandiset/001687/draft


