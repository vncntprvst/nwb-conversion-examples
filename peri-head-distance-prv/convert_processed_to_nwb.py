"""
Convert processed Peri-head distance (naive sp) sessions to NWB format.

Input:  per-session v7.3 .mat files produced by export_processed_data.m
Output: one NWB file per session

Usage:
    python convert_processed_to_nwb.py \\
        --input-dir /orcd/scratch/bcs/002/Vincent/XiaoSeversonEtAl2026/NWB/intermediate_exports \\
        --output-dir /orcd/scratch/bcs/002/Vincent/XiaoSeversonEtAl2026/NWB/nwb_files \\
        [--session 20221212_sp_session_2]  # process a single session

After conversion, validate with:
    nwbinspector <output-dir> --config dandi
"""

import argparse
import csv
import json
import re
import h5py
import numpy as np
import openpyxl
from datetime import datetime, timedelta, timezone
from dateutil import tz
from pathlib import Path

from pynwb import NWBFile, NWBHDF5IO
from pynwb.file import Subject
from pynwb.epoch import TimeIntervals
from pynwb.misc import Units
from hdmf.common import DynamicTable, VectorData


INSTITUTION = "Massachusetts Institute of Technology"
LAB         = "Fan Wang Lab"
SPECIES     = "Mus musculus"
DANDISET_ID = "001687"

RAW_DIR  = Path("/orcd/archive/fan_wang/001/all_staff/Wenxi/PrV_Wall_Recordings")
XLSX_PATH = Path("/orcd/home/002/prevosto/Code/NWB/wanglab_nwb/projects/Peri-head distance PrV/WallPassing_StatusTable_frozen_20250701.xlsx")
LOCAL_PROJECT_DIR = Path(__file__).resolve().parent
LOCAL_XLSX_PATH = LOCAL_PROJECT_DIR / "WallPassing_StatusTable_frozen_20250701.xlsx"
LOCAL_CUTTING_CSV_PATH = LOCAL_PROJECT_DIR / "cutting_sp_merged_data.csv"

# Cached Excel mouse log (loaded once)
_MOUSE_LOG: dict | None = None
_SESSION_METADATA: dict | None = None


def _metadata_xlsx_path() -> Path | None:
    """Return the best available metadata workbook path."""
    if XLSX_PATH.exists():
        return XLSX_PATH
    if LOCAL_XLSX_PATH.exists():
        return LOCAL_XLSX_PATH
    return None


def _clean_str(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and np.isnan(value):
        return ""
    return str(value).replace("\x00", "").strip()


def _clean_header(value) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _clean_str(value).lower()).strip("_")


def _as_float(value, default=np.nan) -> float:
    try:
        if value is None or _clean_str(value) == "":
            return default
        return float(value)
    except Exception:
        return default


def _as_int(value) -> int | None:
    val = _as_float(value)
    if np.isnan(val):
        return None
    return int(val)


def _excel_date(val) -> str | None:
    """Convert Excel cell value to 'YYYY-MM-DD' string (handles serial numbers and datetimes)."""
    if val is None:
        return None
    if isinstance(val, (int, float)) and val > 1000:
        # Excel date serial number: days since 1899-12-30
        try:
            d = datetime(1899, 12, 30) + timedelta(days=int(val))
            return d.strftime("%Y-%m-%d")
        except Exception:
            return None
    if hasattr(val, "strftime"):
        return val.strftime("%Y-%m-%d")
    s = str(val).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d").strftime("%Y-%m-%d")
        except Exception:
            pass
    return None


def _load_mouse_log() -> dict:
    """Load the Excel mouse log once, return dict keyed by mouse_id."""
    global _MOUSE_LOG
    if _MOUSE_LOG is not None:
        return _MOUSE_LOG
    xlsx_path = _metadata_xlsx_path()
    if xlsx_path is None:
        _MOUSE_LOG = {}
        return _MOUSE_LOG
    wb = openpyxl.load_workbook(str(xlsx_path), read_only=True, data_only=True)
    ws = wb["mouse log"]
    log = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        if row[0]:
            mid = str(row[0]).strip()
            log[mid] = {
                "sex":       str(row[1]).strip() if row[1] else "U",
                "dob":       _excel_date(row[2]),
                "line":      str(row[3]).strip() if row[3] else "",
            }
    _MOUSE_LOG = log
    return log


def _load_session_rows_from_sheet(wb, sheet_name: str, header_row: int = 1) -> dict:
    """Load normalized session metadata rows from one Excel sheet."""
    if sheet_name not in wb.sheetnames:
        return {}

    ws = wb[sheet_name]
    headers = [
        _clean_header(cell.value)
        for cell in next(ws.iter_rows(min_row=header_row, max_row=header_row))
    ]
    rows = {}
    for row in ws.iter_rows(min_row=header_row + 1, values_only=True):
        if not any(value is not None for value in row):
            continue
        raw = {headers[i]: row[i] for i in range(min(len(headers), len(row))) if headers[i]}
        date = _as_int(raw.get("date"))
        session = _as_int(raw.get("session"))
        mouse_id = _clean_str(raw.get("mouse_id"))
        if date is None or session is None or not mouse_id:
            continue
        if mouse_id in {"WT"} or "TelC" in mouse_id or "GFP" in mouse_id:
            continue
        entry = {
            "source_sheet": sheet_name,
            "mouse_id": mouse_id,
            "date": date,
            "session": session,
            "wall_dist_setting": _clean_str(raw.get("wall_distance")),
            "probe": _clean_str(raw.get("probe")),
            "electrode_loc": _clean_str(raw.get("electrode_loc")),
            "electrode_depth": _as_float(raw.get("electrode_depth")),
            "closest_wall_mm": _as_float(raw.get("closest_wall_dist_mm")),
            "whiskers_intact": _clean_str(
                raw.get("whiskers_intact")
                or raw.get("whiskers_intact_after_cutting")
            ),
            "tasks_presented": _clean_str(raw.get("task_s_presented")),
            "rf_mapping": _clean_str(raw.get("rf_mapping")),
            "notes": _clean_str(raw.get("notes")),
            "spike_sorting": _clean_str(raw.get("spike_sorting")),
        }
        rows[(date, session)] = entry
    return rows


def _load_cutting_csv_rows() -> dict:
    """Load cutting metadata from the merged CSV when available."""
    if not LOCAL_CUTTING_CSV_PATH.exists():
        return {}

    rows = {}
    with LOCAL_CUTTING_CSV_PATH.open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for raw_row in reader:
            raw = {_clean_header(k): v for k, v in raw_row.items()}
            date = _as_int(raw.get("date"))
            session = _as_int(raw.get("session"))
            mouse_id = _clean_str(raw.get("mouse_id"))
            if date is None or session is None or not mouse_id:
                continue
            rows[(date, session)] = {
                "source_sheet": "cutting_sp_merged_data.csv",
                "mouse_id": mouse_id,
                "date": date,
                "session": session,
                "wall_dist_setting": _clean_str(raw.get("wall_distance")),
                "probe": _clean_str(raw.get("probe")),
                "electrode_loc": _clean_str(raw.get("electrode_loc")),
                "electrode_depth": np.nan,
                "closest_wall_mm": _as_float(raw.get("closest_wall_dist_mm")),
                "whiskers_intact": _clean_str(raw.get("whiskers_intact_after_cutting")),
                "tasks_presented": _clean_str(raw.get("task_s_presented")),
                "rf_mapping": _clean_str(raw.get("rf_mapping")),
                "notes": _clean_str(raw.get("notes")),
                "spike_sorting": _clean_str(raw.get("spike_sorting")),
            }
    return rows


def load_session_metadata() -> dict:
    """Load session-level metadata keyed by (YYYYMMDD, session_number).

    The processed table contains both naive and cutting sessions. Prefer exact
    sheet matches over date-only fallbacks so cutting context is preserved.
    """
    global _SESSION_METADATA
    if _SESSION_METADATA is not None:
        return _SESSION_METADATA

    metadata = {}
    xlsx_path = _metadata_xlsx_path()
    if xlsx_path is not None:
        wb = openpyxl.load_workbook(str(xlsx_path), read_only=True, data_only=True)
        # Add cutting first, then local CSV can fill richer merged columns, then
        # naive last only for sessions not already represented by cutting.
        for key, value in _load_session_rows_from_sheet(wb, "cutting_sp").items():
            metadata[key] = value
        for key, value in _load_cutting_csv_rows().items():
            metadata[key] = {**metadata.get(key, {}), **value}
        for key, value in _load_session_rows_from_sheet(wb, "naive_sp").items():
            metadata.setdefault(key, value)
    else:
        metadata.update(_load_cutting_csv_rows())

    _SESSION_METADATA = metadata
    return metadata


def lookup_session_metadata(date_str: str, sess_num: int) -> dict:
    """Find session metadata by exact date+session."""
    try:
        return load_session_metadata().get((int(date_str), int(sess_num)), {})
    except Exception:
        return {}


def lookup_mouse_from_raw(date_str: str, sess_num: int) -> dict:
    """Try to find mouse metadata from raw session _info.json when Excel lookup fails."""
    sess_dir = RAW_DIR / f"{date_str}_sp" / f"session_{sess_num}" / "ephys"
    if not sess_dir.exists():
        return {}
    jsons = list(sess_dir.glob("*_info.json"))
    if not jsons:
        return {}
    m = re.search(r"_([Ee]phys\d+)_", jsons[0].name)
    if not m:
        return {}
    mouse_id = m.group(1)[0].upper() + m.group(1)[1:]  # Capitalize first letter
    log = _load_mouse_log()
    if mouse_id not in log:
        return {"mouse_id": mouse_id}
    entry = log[mouse_id]
    return {"mouse_id": mouse_id, **entry}


def decode_str(val) -> str:
    """Decode bytes/ndarray from h5py to Python str."""
    if isinstance(val, bytes):
        return val.decode("utf-8").replace("\x00", "").strip()
    if isinstance(val, np.ndarray):
        if val.dtype.kind in ("S", "U", "O"):
            s = val.flat[0]
            r = s.decode("utf-8") if isinstance(s, bytes) else str(s)
            return r.replace("\x00", "").strip()
        if val.dtype.kind == "u":  # uint16 char from MATLAB
            return "".join(chr(c) for c in val.flatten() if c != 0).strip()
    return str(val).replace("\x00", "").strip()


def read_matlab_str(f: h5py.File, key: str) -> str:
    """Read a MATLAB char array (stored as uint16 in HDF5) from an open file."""
    ds = f[key]
    data = ds[()]
    if data.dtype.kind in ("S", "O"):
        v = data.flat[0]
        r = v.decode("utf-8") if isinstance(v, bytes) else str(v)
        return r.replace("\x00", "").strip()
    if data.dtype.kind == "u" and data.dtype.itemsize == 2:
        # MATLAB char array stored as uint16
        return "".join(chr(c) for c in data.flatten() if c != 0).strip()
    if data.dtype.kind in ("u", "i", "f"):
        # Empty MATLAB variable (e.g. 0×0 or shape=(2,) zeros) — treat as empty string
        flat = data.flatten()
        if flat.size == 0 or (flat.dtype.kind in ("u", "i") and not np.any(flat)):
            return ""
    return decode_str(data)


def read_scalar(f: h5py.File, key: str, default=None):
    """Read a scalar value from an HDF5 dataset."""
    try:
        val = f[key][()]
        if isinstance(val, np.ndarray):
            return val.flat[0]
        return val
    except (KeyError, IndexError):
        return default


def load_session(mat_path: Path) -> dict:
    """Load session data from a v7.3 .mat export file using h5py."""
    d = {}
    with h5py.File(mat_path, "r") as f:
        # String scalars
        for key in [
            "session_row_name", "date_str", "unit_ids_str", "map_type_str",
            "trial_condition_str", "mouse_id_str", "sex_str", "dob_str",
            "mouse_line_str", "probe_str", "electrode_loc_str",
            "wall_dist_setting_str", "whiskers_intact_str", "tasks_str",
            "age_at_session_str", "metadata_source_str", "notes_str",
            "rf_mapping_str",
        ]:
            try:
                d[key] = read_matlab_str(f, key)
            except KeyError:
                d[key] = ""

        # Numeric scalars
        for key in ["n_units", "n_trials", "sess_num", "bin_width",
                    "n_baseline_bins", "n_pass_bins", "n_dists",
                    "closest_wall_mm_val", "electrode_depth_val"]:
            d[key] = read_scalar(f, key)

        # 1D arrays
        for key in [
            "pass_starts", "wall_distance", "spike_times_flat",
            "spike_times_index", "wall_tuned", "activated", "suppressed",
            "wall_resp", "pref_dist", "low_firing", "stats_p_tuned",
            "stats_p_map", "dist_mm_ref", "fr_base_mean", "fr_base_sem",
            "time_baseline", "time_pass", "unit_nums",
        ]:
            try:
                d[key] = f[key][()].flatten()
            except KeyError:
                d[key] = np.array([])

        # 2D arrays saved by MATLAB as (n_units, n_dists):
        # h5py reads MATLAB v7.3 with dimensions reversed → (n_dists, n_units)
        # Transpose back to (n_units, n_dists).
        for key in ["fr_mean", "fr_sem", "zfr_mean", "zfr_sem"]:
            try:
                arr = f[key][()]
                if arr.ndim == 2:
                    arr = arr.T   # (n_dists, n_units) → (n_units, n_dists)
                elif arr.ndim == 1:
                    arr = arr.reshape(1, -1)
                d[key] = arr
            except KeyError:
                d[key] = np.array([[]])

        # 2D array saved as (n_units, n_trials) → h5py reads (n_trials, n_units)
        try:
            arr = f["trial_include_mat"][()].astype(bool)
            if arr.ndim == 2:
                arr = arr.T  # (n_trials, n_units) → (n_units, n_trials)
            d["trial_include_mat"] = arr
        except KeyError:
            n_u = int(d.get("n_units", 0))
            n_t = int(d.get("n_trials", 0))
            d["trial_include_mat"] = np.ones((n_u, n_t), dtype=bool)

        # 3D arrays saved as (n_units, n_trials, n_bins) → h5py reads (n_bins, n_trials, n_units)
        # Rearrange to (n_units, n_trials, n_bins) for consistent indexing.
        for key in ["fr_baseline_all", "fr_pass_all"]:
            try:
                arr = f[key][()]
                if arr.ndim == 3:
                    # (n_bins, n_trials, n_units) → (n_units, n_trials, n_bins)
                    arr = np.transpose(arr, (2, 1, 0))
                d[key] = arr
            except KeyError:
                d[key] = None

        # trialInfo arrays (may be empty)
        for key in ["trialinfo_trial_idx", "trialinfo_repetition",
                    "trialinfo_distcond_idx", "trialinfo_curr_distance"]:
            try:
                d[key] = f[key][()].flatten()
            except KeyError:
                d[key] = np.array([])

    # Post-process parsed strings
    d["unit_ids"]  = d["unit_ids_str"].split("|")  if d["unit_ids_str"]  else []
    d["map_types"] = d["map_type_str"].split("|")  if d["map_type_str"]  else []
    d["trial_cond"] = d["trial_condition_str"].split("|") if d["trial_condition_str"] else []

    # Repair/augment metadata for older intermediate exports and preserve
    # cutting context when the session belongs to the cutting sheet.
    meta = lookup_session_metadata(d.get("date_str", ""), int(d.get("sess_num") or 0))
    if meta:
        d["metadata_source_str"] = meta.get("source_sheet", d.get("metadata_source_str", ""))
        d["mouse_id_str"] = meta.get("mouse_id", d.get("mouse_id_str", ""))
        d["probe_str"] = meta.get("probe", d.get("probe_str", ""))
        d["electrode_loc_str"] = meta.get("electrode_loc", d.get("electrode_loc_str", ""))
        d["wall_dist_setting_str"] = meta.get("wall_dist_setting", d.get("wall_dist_setting_str", ""))
        d["whiskers_intact_str"] = meta.get("whiskers_intact", d.get("whiskers_intact_str", ""))
        d["tasks_str"] = meta.get("tasks_presented", d.get("tasks_str", ""))
        d["notes_str"] = meta.get("notes", d.get("notes_str", ""))
        d["rf_mapping_str"] = meta.get("rf_mapping", d.get("rf_mapping_str", ""))
        if not np.isnan(meta.get("closest_wall_mm", np.nan)):
            d["closest_wall_mm_val"] = meta["closest_wall_mm"]
        if not np.isnan(meta.get("electrode_depth", np.nan)):
            d["electrode_depth_val"] = meta["electrode_depth"]

        log = _load_mouse_log()
        mouse = log.get(d["mouse_id_str"], {})
        if mouse:
            d["sex_str"] = mouse.get("sex", d.get("sex_str", "U"))
            d["dob_str"] = mouse.get("dob", d.get("dob_str", "")) or ""
            d["mouse_line_str"] = mouse.get("line", d.get("mouse_line_str", ""))

    return d


def make_session_start_time(date_str: str) -> datetime:
    """Parse YYYYMMDD date string into a timezone-aware datetime (local timezone, noon)."""
    try:
        dt = datetime.strptime(date_str, "%Y%m%d")
        dt = dt.replace(hour=12, tzinfo=tz.tzlocal())
        return dt
    except Exception:
        return datetime.now(tz=tz.tzlocal())


def build_nwb(d: dict) -> NWBFile:
    """Build a NWBFile from the loaded session dictionary."""

    session_id  = d["session_row_name"]
    date_str    = d["date_str"]
    start_time  = make_session_start_time(date_str)

    tasks    = d["tasks_str"] or "Peri-head distance coding - naive wall-passing"
    desc_parts = [tasks]
    if d["electrode_loc_str"]:
        desc_parts.append(f"Electrode: {d['electrode_loc_str']}")
    if d["whiskers_intact_str"]:
        desc_parts.append(f"Whiskers: {d['whiskers_intact_str']}")
    if d.get("metadata_source_str"):
        desc_parts.append(f"Metadata source: {d['metadata_source_str']}")
    if d.get("notes_str"):
        desc_parts.append(f"Notes: {d['notes_str']}")
    session_description = ". ".join(desc_parts)

    nwbfile = NWBFile(
        session_description=session_description,
        identifier=session_id,
        session_start_time=start_time,
        session_id=session_id,
        institution=INSTITUTION,
        lab=LAB,
        experimenter=["Xiao, Wenxi"],
        experiment_description=(
            "Silicon probe recordings in the principal trigeminal nucleus (PrV) "
            "of head-fixed mice performing a peri-head wall-passing task. "
            "Processed data include sorted spike times, trial-by-trial wall distance, "
            "tuning curves, and PSTHs aligned to wall passes. Tuning analyses use "
            "the manuscript convention: trials with wall distance less than 6 mm "
            "or greater than 24 mm are excluded, and accepted trials are grouped "
            "into 2-mm wall-distance bins. Sessions were accepted for this dataset "
            "only if at least 9 unique distances were presented in that range."
        ),
        keywords=["PrV", "whisker", "somatosensory", "wall-passing", "distance coding",
                  "peri-head", "brainstem"],
        related_publications=["doi:10.57702/wn9wd8n3"],
    )

    # --- Subject ---
    mouse_id  = d["mouse_id_str"]
    sex_str   = d["sex_str"]
    dob_str   = d["dob_str"]
    line_str  = d["mouse_line_str"]
    age_str   = d["age_at_session_str"]

    # Fallback: look up mouse info from raw _info.json when Excel had no match
    if not mouse_id:
        try:
            parts = session_id.split("_")
            raw_meta = lookup_mouse_from_raw(parts[0], int(parts[-1]))
            if raw_meta:
                mouse_id = raw_meta.get("mouse_id", "")
                sex_str  = raw_meta.get("sex", "U")
                dob_str  = raw_meta.get("dob", "") or ""
                line_str = raw_meta.get("line", "")
        except Exception:
            pass

    sex = sex_str if sex_str in ("M", "F") else "U"
    dob = None
    if dob_str:
        try:
            dob = datetime.strptime(dob_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except Exception:
            pass

    # Compute age from DOB if not already set
    if not age_str and dob is not None:
        try:
            sess_dt = datetime.strptime(date_str, "%Y%m%d").replace(tzinfo=timezone.utc)
            age_days = (sess_dt - dob).days
            age_str = f"P{age_days}D"
        except Exception:
            pass

    age = age_str or None

    nwbfile.subject = Subject(
        subject_id=mouse_id or session_id,
        sex=sex,
        species=SPECIES,
        strain=line_str or "C57BL/6J",
        age=age,
        date_of_birth=dob,
        description=(
            f"Mouse {mouse_id or 'unknown'} used in peri-head wall-passing experiment. "
            f"Probe: {d['probe_str']}. Whiskers: {d['whiskers_intact_str']}. "
            f"Metadata source: {d.get('metadata_source_str', '')}."
        ),
    )

    return nwbfile


def add_trials(nwbfile: NWBFile, d: dict) -> None:
    """Add Trials (TimeIntervals) table to the NWB file."""
    pass_starts   = d["pass_starts"].flatten()
    wall_distance = d["wall_distance"].flatten()
    trial_cond    = d["trial_cond"]
    n_trials      = len(pass_starts)

    # PSTH window defines stop_time: pass_start + 11 s (time_pass ends at ~10.9 s)
    pass_stop_offset = 11.0  # seconds

    nwbfile.add_trial_column("wall_distance_mm",
                             description=(
                                 "Measured distance from wall to animal face (mm) "
                                 "for this pass. Trials outside 6-24 mm can be "
                                 "present in the trials table, but are excluded "
                                 "from manuscript tuning analyses."
                             ))
    nwbfile.add_trial_column("trial_condition",
                             description="Trial condition label (empty for naive sessions)")

    for t in range(n_trials):
        cond_label = trial_cond[t] if t < len(trial_cond) else ""
        nwbfile.add_trial(
            start_time=float(pass_starts[t]),
            stop_time=float(pass_starts[t]) + pass_stop_offset,
            wall_distance_mm=float(wall_distance[t]),
            trial_condition=cond_label,
        )


def add_units(nwbfile: NWBFile, d: dict) -> None:
    """Add Units table with spike times and per-unit metadata.

    NOTE (hdmf 4.x): rows must be added first (add_unit), then columns
    (add_column). All metadata is collected and added after all units.
    """
    n_units          = int(d["n_units"])
    spike_times_flat = d["spike_times_flat"]
    spike_times_idx  = d["spike_times_index"].astype(int)
    unit_ids         = d["unit_ids"]
    map_types        = d["map_types"]
    trial_include    = d["trial_include_mat"]  # (n_units, n_trials) bool
    pref_dist_index, pref_dist_mm = preferred_distance_columns(d, n_units)

    nwbfile.units = Units(
        name="units",
        resolution=1.0 / 30000.0,
        description="Kilosort2 spike-sorted single units from silicon probe recording in PrV.",
    )

    # Collect per-unit data
    all_sp     = []
    all_ti     = []

    prev_idx = 0
    for u in range(n_units):
        end_idx = int(spike_times_idx[u]) if u < len(spike_times_idx) else len(spike_times_flat)
        sp = spike_times_flat[prev_idx:end_idx].astype(float).tolist()
        all_sp.append(sp)
        prev_idx = end_idx

        if trial_include.ndim == 2 and u < trial_include.shape[0]:
            all_ti.append(trial_include[u, :].tolist())
        else:
            all_ti.append([])

    # Step 1: add spike times for all units
    for u in range(n_units):
        nwbfile.add_unit(spike_times=all_sp[u])

    # Step 2: add metadata columns (hdmf 4.x requires rows to exist first)
    nwbfile.units.add_column("unit_label",
                             description="Unit identifier from spike sorting",
                             data=[unit_ids[u] if u < len(unit_ids) else f"unit_{u+1}"
                                   for u in range(n_units)])
    nwbfile.units.add_column("wall_tuned",
                             description=(
                                 "Unit is significantly wall-distance tuned under "
                                 "the manuscript analysis convention: accepted "
                                 "wall-distance trials are in the 6-24 mm range "
                                 "and grouped into 2-mm bins."
                             ),
                             data=[bool(d["wall_tuned"][u]) for u in range(n_units)])
    nwbfile.units.add_column("activated",
                             description="Unit is activated by wall proximity (boolean)",
                             data=[bool(d["activated"][u]) for u in range(n_units)])
    nwbfile.units.add_column("suppressed",
                             description="Unit is suppressed by wall proximity (boolean)",
                             data=[bool(d["suppressed"][u]) for u in range(n_units)])
    nwbfile.units.add_column("wall_responsive",
                             description="Unit shows a significant wall-passing response (boolean)",
                             data=[bool(d["wall_resp"][u]) for u in range(n_units)])
    nwbfile.units.add_column("tuning_type",
                             description=(
                                 "Functional classification from the manuscript analysis. "
                                 "All sorted units are included in this Units table, including "
                                 "untuned and low-firing units. Expected values include "
                                 "'proximity' (highest accepted-distance response at the closest "
                                 "bin), 'map' (significantly stronger response at a farther "
                                 "accepted-distance bin), 'ambiguous' (distance-selective but "
                                 "not assigned to proximity/map), 'suppressed' or "
                                 "'suppressed_only' (suppression-dominated), and 'untuned'."),
                             data=[map_types[u] if u < len(map_types) else "untuned"
                                   for u in range(n_units)])
    nwbfile.units.add_column("pref_dist_index",
                             description=(
                                 "Preferred wall-distance condition index from the source "
                                 "MATLAB tuning table (1-based index into "
                                 "processing/wall_tuning/distance_axis); NaN if untuned."
                             ),
                             data=pref_dist_index)
    nwbfile.units.add_column("pref_dist_mm",
                             description=(
                                 "Preferred accepted wall-distance bin in millimeters, mapped "
                                 "from pref_dist_index onto "
                                 "processing/wall_tuning/distance_axis. Values correspond to "
                                 "the physical distance labels used for the 2-mm tuning bins; "
                                 "NaN if untuned."
                             ),
                             data=pref_dist_mm)
    nwbfile.units.add_column("low_firing",
                             description="Unit flagged as low-firing (< threshold Hz)",
                             data=[bool(d["low_firing"][u]) for u in range(n_units)])
    # Ragged column: per-unit list of per-trial inclusion booleans
    nwbfile.units.add_column("trial_include",
                             description=(
                                 "Boolean array indicating which trials are included for this unit "
                                 "in the tuning analysis after session/unit quality filters. "
                                 "Distance-range exclusion for tuning is represented by "
                                 "processing/wall_tuning/distance_axis rather than by this flag."),
                             index=True,
                             data=all_ti)


def add_trial_include(nwbfile: NWBFile, d: dict) -> None:
    """No-op: trial_include is now stored as a ragged column in the Units table."""
    pass


def add_tuning_analysis(nwbfile: NWBFile, d: dict) -> None:
    """Add wall-distance tuning curves to a processing module.

    Uses VectorData/VectorIndex constructor pattern (hdmf 4.x).
    """
    from hdmf.common import VectorData, VectorIndex

    dist_mm = d["dist_mm_ref"].flatten()
    n_dists = int(d["n_dists"]) if d["n_dists"] else len(dist_mm)
    if n_dists == 0:
        return

    mod = nwbfile.create_processing_module(
        name="wall_tuning",
        description=(
            "Wall-distance tuning curves computed per unit across repeated "
            "wall passes at different distances. Firing rates in Hz. "
            "Manuscript convention: trials with wall distance <6 mm or >24 mm "
            "are excluded from tuning analyses; accepted trials are grouped "
            "into 2-mm wall-distance bins. Sessions included in this processed "
            "dataset have at least 9 unique presented distances in the accepted "
            "6-24 mm range."
        ),
    )

    n_units = int(d["n_units"])

    # Distance axis as a DynamicTable (not a TimeSeries — these are spatial, not temporal)
    mod.add(DynamicTable(
        name="distance_axis",
        description=(
            "Accepted wall-distance bins used as the shared x-axis for all "
            "tuning curves in this module. Trials outside 6-24 mm are excluded "
            "from this axis. Values are physical distance labels for 2-mm bins "
            "(for example, approximately 7.323 mm corresponds to the 6-8 mm bin "
            "for these sessions)."
        ),
        columns=[VectorData(name="distance_mm",
                            description=(
                                "Physical wall-distance label in millimeters for "
                                "each accepted 2-mm tuning bin."
                            ),
                            data=dist_mm.tolist())],
        id=list(range(len(dist_mm))),
    ))

    unit_labels = (d["unit_ids"][:n_units] if d["unit_ids"]
                   else [f"unit_{u+1}" for u in range(n_units)])

    def _ragged_pair(col_name: str, description: str, rows: list):
        """Build (VectorData, VectorIndex) pair for a ragged column."""
        flat = [v for row in rows for v in row]
        idx  = []
        cumsum = 0
        for row in rows:
            cumsum += len(row)
            idx.append(cumsum)
        vd = VectorData(name=col_name, description=description, data=flat)
        vi = VectorIndex(name=f"{col_name}_index", data=idx, target=vd)
        return vd, vi

    fr_mean_rows  = _rows(d["fr_mean"],  n_units, n_dists)
    fr_sem_rows   = _rows(d["fr_sem"],   n_units, n_dists)
    zfr_mean_rows = _rows(d["zfr_mean"], n_units, n_dists)
    zfr_sem_rows  = _rows(d["zfr_sem"],  n_units, n_dists)

    vd_label = VectorData(name="unit_label", description="Unit identifier (matches units table)", data=unit_labels)
    vd_fbm   = VectorData(name="fr_base_mean", description="Mean baseline firing rate averaged across distances (Hz)", data=_scalar_col(d["fr_base_mean"], n_units))
    vd_fbs   = VectorData(name="fr_base_sem",  description="SEM of baseline firing rate averaged across distances (Hz)",  data=_scalar_col(d["fr_base_sem"],  n_units))
    vd_pt    = VectorData(name="stats_p_tuned", description="Minimum post-hoc p-value for wall-distance tuning",     data=_scalar_col(d["stats_p_tuned"], n_units))
    vd_pm    = VectorData(name="stats_p_map",   description="P-value for non-monotonic (map) tuning",                data=_scalar_col(d["stats_p_map"],   n_units))

    vd_frm, vi_frm   = _ragged_pair("fr_mean",  "Mean firing rate per distance condition (Hz)",      fr_mean_rows)
    vd_frs, vi_frs   = _ragged_pair("fr_sem",   "SEM of firing rate per distance condition (Hz)",    fr_sem_rows)
    vd_zfrm, vi_zfrm = _ragged_pair("zfr_mean", "Z-scored mean firing rate per distance condition",  zfr_mean_rows)
    vd_zfrs, vi_zfrs = _ragged_pair("zfr_sem",  "Z-scored SEM of firing rate per distance condition", zfr_sem_rows)

    table = DynamicTable(
        name="tuning_curves",
        description=(
            "Per-unit tuning curves: mean and SEM firing rate at each wall distance, "
            "z-scored firing rate, baseline statistics, and significance values. "
            "Columns with one value per distance follow distance_axis order and "
            "therefore represent accepted 2-mm wall-distance bins after excluding "
            "trials <6 mm or >24 mm."
        ),
        columns=[vd_label,
                 vd_frm, vi_frm, vd_frs, vi_frs, vd_zfrm, vi_zfrm, vd_zfrs, vi_zfrs,
                 vd_fbm, vd_fbs, vd_pt, vd_pm],
        id=list(range(n_units)),
    )
    mod.add(table)


def add_psth(nwbfile: NWBFile, d: dict) -> None:
    """Add per-unit PSTHs aligned to wall-pass onset to a processing module.

    PSTHs are event-aligned analysis results, not continuous acquisition time
    series. Store them as DynamicTables with explicit relative time axes and
    flattened per-unit trial-by-time matrices.
    """
    fr_baseline = d.get("fr_baseline_all")
    fr_pass     = d.get("fr_pass_all")
    if fr_baseline is None or fr_pass is None:
        return

    time_baseline = d["time_baseline"].flatten()
    time_pass     = d["time_pass"].flatten()
    bin_width     = float(d["bin_width"])
    n_units, n_trials, _ = fr_baseline.shape

    mod = nwbfile.create_processing_module(
        name="psth",
        description=(
            "Peri-stimulus time histograms (PSTHs) aligned to wall-pass onset. "
            f"Bin width: {bin_width} s. "
            "Time axes are relative to pass_starts (wall-pass onset time = 0 s). "
            "Firing-rate matrices are stored per unit as flattened "
            "[trial, time_bin] arrays."
        ),
    )

    from hdmf.common import VectorData, VectorIndex
    unit_labels = (d["unit_ids"][:n_units] if d["unit_ids"]
                   else [f"unit_{u+1}" for u in range(n_units)])

    def _axis_table(name: str, times: np.ndarray, description: str) -> DynamicTable:
        return DynamicTable(
            name=name,
            description=description,
            columns=[
                VectorData(
                    name="time_s",
                    description="Time relative to wall-pass onset (s).",
                    data=[float(v) for v in times],
                )
            ],
            id=list(range(len(times))),
        )

    mod.add(_axis_table(
        name="baseline_time_axis",
        times=time_baseline,
        description="Time bins for baseline PSTH matrices.",
    ))
    mod.add(_axis_table(
        name="pass_time_axis",
        times=time_pass,
        description="Time bins for wall-pass PSTH matrices.",
    ))

    trials_df = nwbfile.trials.to_dataframe()
    mod.add(DynamicTable(
        name="trial_axis",
        description="Trial axis shared by PSTH matrices.",
        columns=[
            VectorData(name="trial_index", description="0-based row index in NWB trials.", data=list(range(n_trials))),
            VectorData(name="start_time", description="Trial start time in session seconds.", data=[float(v) for v in trials_df["start_time"].to_numpy()]),
            VectorData(name="wall_distance_mm", description="Wall distance for each trial (mm).", data=[float(v) for v in trials_df["wall_distance_mm"].to_numpy()]),
        ],
        id=list(range(n_trials)),
    ))

    def _psth_table(name: str, data: np.ndarray, times: np.ndarray, description: str) -> DynamicTable:
        rows = [data[u, :, :].reshape(-1).astype(float).tolist() for u in range(n_units)]
        flat = [value for row in rows for value in row]
        index = np.cumsum([len(row) for row in rows]).astype(int).tolist()
        firing_rate = VectorData(
            name="firing_rate",
            description=(
                "Flattened firing-rate matrix in Hz for this unit. Reshape each "
                f"row to ({n_trials}, {len(times)}) = [trial, time_bin]."
            ),
            data=flat,
        )
        firing_rate_index = VectorIndex(
            name="firing_rate_index",
            data=index,
            target=firing_rate,
        )
        return DynamicTable(
            name=name,
            description=description,
            columns=[
                VectorData(name="unit_label", description="Unit identifier (matches units table).", data=unit_labels),
                VectorData(name="n_trials", description="Number of trial rows in each matrix.", data=[n_trials] * n_units),
                VectorData(name="n_time_bins", description="Number of time-bin columns in each matrix.", data=[len(times)] * n_units),
                firing_rate,
                firing_rate_index,
            ],
            id=list(range(n_units)),
        )

    mod.add(_psth_table(
        name="fr_baseline",
        data=fr_baseline,
        times=time_baseline,
        description=(
            "Baseline firing-rate matrices per unit. Time axis is "
            "baseline_time_axis; trial axis is trial_axis."
        ),
    ))
    mod.add(_psth_table(
        name="fr_pass",
        data=fr_pass,
        times=time_pass,
        description=(
            "Wall-pass firing-rate matrices per unit. Time axis is "
            "pass_time_axis; trial axis is trial_axis."
        ),
    ))

    table = DynamicTable(
        name="unit_index",
        description="Maps unit index (0-based, matching PSTH table rows) to unit identifier string.",
        columns=[VectorData(name="unit_label",
                            description="Unit identifier (matches units table)",
                            data=unit_labels)],
        id=list(range(n_units)),
    )
    mod.add(table)


def add_trialinfo(nwbfile: NWBFile, d: dict) -> None:
    """Add raw trialInfo CSV data (all trials, unfiltered) to a processing module."""
    from hdmf.common import VectorData

    trial_idx = d["trialinfo_trial_idx"]
    if len(trial_idx) == 0:
        return

    n_raw = len(trial_idx)
    mod = nwbfile.create_processing_module(
        name="trial_log",
        description=(
            "Raw trial log from Zaber stage controller, including all trials "
            "(not all are included in the processed analysis)."
        ),
    )

    table = DynamicTable(
        name="trial_info",
        description=(
            "Raw trial sequence: trial index, repetition of each distance condition, "
            "distance condition index, and current wall distance (raw Zaber units)."
        ),
        columns=[
            VectorData(name="trial_idx",
                       description="Trial index (1-based)",
                       data=trial_idx.astype(int).tolist()),
            VectorData(name="repetition_idx",
                       description="Repetition number for this distance condition",
                       data=d["trialinfo_repetition"].astype(int).tolist()),
            VectorData(name="distCondition_idx",
                       description="Distance condition index (1-based)",
                       data=d["trialinfo_distcond_idx"].astype(int).tolist()),
            VectorData(name="curr_distance",
                       description="Current wall distance (raw Zaber stage units)",
                       data=d["trialinfo_curr_distance"].tolist()),
        ],
        id=list(range(n_raw)),
    )
    mod.add(table)


def _rows(arr: np.ndarray, n_units: int, n_cols: int) -> list:
    """Return arr as a list of n_units rows (each a list of n_cols floats)."""
    if arr is None or arr.size == 0:
        return [[float("nan")] * n_cols for _ in range(n_units)]
    if arr.ndim == 1:
        arr = arr.reshape(1, -1)
    rows = []
    for u in range(n_units):
        if u < arr.shape[0]:
            rows.append([float(v) for v in arr[u, :n_cols]])
        else:
            rows.append([float("nan")] * n_cols)
    return rows


def preferred_distance_columns(d: dict, n_units: int) -> tuple[list[float], list[float]]:
    """Return source preferred-distance index and physical preferred distance.

    The MATLAB tuning table field named `pref_dist` is stored as a 1-based
    condition index in the current processed exports. Preserve it as
    pref_dist_index and map it to millimeters for pref_dist_mm.
    """
    source = d.get("pref_dist", np.array([]))
    dist_axis = d.get("dist_mm_ref", np.array([])).flatten()
    pref_index = []
    pref_mm = []
    for u in range(n_units):
        value = float(source[u]) if u < len(source) else float("nan")
        pref_index.append(value)
        if np.isnan(value):
            pref_mm.append(float("nan"))
            continue

        rounded = int(round(value))
        if abs(value - rounded) < 1e-6 and 1 <= rounded <= len(dist_axis):
            pref_mm.append(float(dist_axis[rounded - 1]))
        else:
            # Future-proofing: if a later export writes physical millimeters
            # directly, keep that value instead of forcing index semantics.
            pref_mm.append(value)
    return pref_index, pref_mm


def _scalar_col(arr: np.ndarray, n_units: int) -> list:
    """Return arr as a flat list of n_units floats (NaN-padded if short)."""
    if arr is None or arr.size == 0:
        return [float("nan")] * n_units
    flat = arr.flatten()
    result = [float(flat[u]) if u < len(flat) else float("nan") for u in range(n_units)]
    return result


def convert_session(mat_path: Path, output_dir: Path, overwrite: bool = False) -> Path:
    """Convert one session .mat file to NWB."""
    session_id = mat_path.stem
    out_path   = output_dir / f"{session_id}.nwb"

    if out_path.exists() and not overwrite:
        print(f"  Skipping {session_id} (already exists)")
        return out_path

    print(f"  Loading {mat_path.name}...")
    d = load_session(mat_path)

    print(f"  Building NWB ({int(d['n_units'])} units, {int(d['n_trials'])} trials)...")
    nwbfile = build_nwb(d)
    add_trials(nwbfile, d)
    add_units(nwbfile, d)
    add_trial_include(nwbfile, d)
    add_tuning_analysis(nwbfile, d)
    add_psth(nwbfile, d)
    add_trialinfo(nwbfile, d)

    with NWBHDF5IO(str(out_path), "w") as io:
        io.write(nwbfile)

    print(f"  -> {out_path.name}")
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Convert exported processed data to NWB (one file per session).",
    )
    parser.add_argument(
        "--input-dir",
        default="/orcd/scratch/bcs/002/Vincent/XiaoSeversonEtAl2026/NWB/intermediate_exports",
        help="Directory containing per-session v7.3 .mat export files",
    )
    parser.add_argument(
        "--output-dir",
        default="/orcd/scratch/bcs/002/Vincent/XiaoSeversonEtAl2026/NWB/nwb_files",
        help="Directory for output NWB files",
    )
    parser.add_argument(
        "--session",
        default=None,
        help="Process only this session ID (e.g. 20221212_sp_session_2)",
    )
    parser.add_argument("--overwrite", action="store_true",
                        help="Overwrite existing NWB files")
    parser.add_argument("--validate", action="store_true",
                        help="Run nwbinspector on each file after conversion")
    args = parser.parse_args()

    input_dir  = Path(args.input_dir)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    if args.session:
        mat_files = [input_dir / f"{args.session}.mat"]
    else:
        mat_files = sorted(input_dir.glob("*.mat"))

    if not mat_files:
        print(f"No .mat files found in {input_dir}")
        return

    print(f"Converting {len(mat_files)} session(s) -> {output_dir}")
    converted = []
    for mat_path in mat_files:
        if not mat_path.exists():
            print(f"  WARNING: {mat_path} not found, skipping")
            continue
        try:
            out = convert_session(mat_path, output_dir, overwrite=args.overwrite)
            converted.append(out)
        except Exception as e:
            print(f"  ERROR processing {mat_path.name}: {e}")
            import traceback; traceback.print_exc()

    print(f"\nDone: {len(converted)}/{len(mat_files)} sessions converted.")

    if args.validate:
        print("\nRunning nwbinspector...")
        import subprocess
        result = subprocess.run(
            ["nwbinspector", str(output_dir), "--config", "dandi"],
            capture_output=False,
        )


if __name__ == "__main__":
    main()
