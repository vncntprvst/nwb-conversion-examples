"""Convert Peri-head distance PrV project sessions to NWB format.

Stage 1 — processed data only: spike times, trial parameters, and
optogenetic stimulation epochs. Everything needed to reproduce manuscript
figures. Raw ephys (Blackrock NSx/NEV) and behavior videos are Stage 2.

Usage:
    python convert_to_nwb.py WallPassing_StatusTable_frozen_20250701.xlsx nwb_output/ \\
        --root-data-dir /path/to/PrV_Wall_Recordings/

    # Inspect file discovery without writing:
    python convert_to_nwb.py ... --inspect

    # Single sheet or mouse:
    python convert_to_nwb.py ... --sheet cutting_sp --mouse Ephys31
"""

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Optional

import h5py
import numpy as np
import pandas as pd
import scipy.io
from dateutil import tz
from pynwb import NWBFile, NWBHDF5IO
from pynwb.epoch import TimeIntervals
from pynwb.file import Subject


# Sheets in the Excel that contain ephys sessions to convert.
# Sheets like 'beh_whisker', 'Laser power', 'no trim_t' are excluded.
EXPERIMENT_SHEETS = [
    'cutting_sp',
    'naive_sp',
    'TelC_in SpViC_sp',
    'GFP_in SpViC_sp',
    'laser_sp',
    'SPEED',
    'one_row_sp',
]


# ── Excel / metadata ──────────────────────────────────────────────────────────

def read_excel_metadata(
    excel_path: str,
    sheet_name: Optional[str] = None,
) -> list[tuple[str, pd.DataFrame]]:
    """Return (sheet_name, DataFrame) pairs merged with the mouse log.

    If sheet_name is provided, only that sheet is returned.
    Otherwise all sheets in EXPERIMENT_SHEETS present in the file are returned.
    """
    xl = pd.ExcelFile(excel_path)
    mouse_log = pd.read_excel(xl, sheet_name='mouse log')
    mouse_log.columns = _norm_cols(mouse_log.columns)

    targets = [sheet_name] if sheet_name else [s for s in EXPERIMENT_SHEETS if s in xl.sheet_names]

    results = []
    for sheet in targets:
        df = pd.read_excel(xl, sheet_name=sheet)
        df.columns = _norm_cols(df.columns)

        # Drop header/example rows and rows with no mouse_id
        if 'mouse_id' in df.columns:
            df = df[df['mouse_id'].notna() & ~df['mouse_id'].astype(str).isin(['Example', 'WT', 'nan'])]

        if 'mouse_id' in df.columns and 'mouse_id' in mouse_log.columns:
            df = df.merge(mouse_log, on='mouse_id', how='left', suffixes=('', '_log'))

        df = _enrich_metadata(df, sheet)
        results.append((sheet, df))
        print(f"  {sheet}: {len(df)} sessions")

    return results


def _norm_cols(columns) -> list:
    return [str(c).strip().lower().replace(' ', '_') for c in columns]


def _enrich_metadata(df: pd.DataFrame, sheet_name: str) -> pd.DataFrame:
    df = df.copy()

    # Normalised date string YYYYMMDD
    if 'date' in df.columns:
        df['date_str'] = df['date'].apply(_parse_date)
    else:
        df['date_str'] = None

    # ISO 8601 age
    if 'date_of_birth' in df.columns and 'date_str' in df.columns:
        df['subject_age'] = df.apply(
            lambda r: _age_iso(r.get('date_of_birth'), r.get('date_str')), axis=1
        )
    else:
        df['subject_age'] = 'P0D'

    df['subject_species'] = 'Mus musculus'

    sex_col = next((c for c in df.columns if c == 'sex'), None)
    df['subject_sex'] = (
        df[sex_col].apply(lambda x: str(x).strip()[0].upper() if pd.notna(x) and str(x).strip() else 'U')
        if sex_col else 'U'
    )

    line_col = next((c for c in df.columns if c == 'mouse_line'), None)
    df['subject_genotype'] = df[line_col].fillna('WT') if line_col else 'WT'

    task_col = next((c for c in df.columns if 'task' in c and 'present' in c), None)
    df['session_description'] = (
        df[task_col].fillna(f'PrV wall distance experiment ({sheet_name})')
        if task_col else f'PrV wall distance experiment ({sheet_name})'
    )

    # Spike-sorting status — column name varies across sheets
    ss_col = next((c for c in df.columns if 'spike' in c and 'sort' in c), None)
    if ss_col:
        df['spike_sorting_done'] = df[ss_col].apply(
            lambda x: str(x).strip().lower() in ('done', 'y', 'yes', 'kyle') if pd.notna(x) else False
        )
    else:
        df['spike_sorting_done'] = False

    # Sessions with optogenetic stimulation
    df['is_opto'] = sheet_name == 'laser_sp'
    if task_col is not None and not df['is_opto'].all():
        df['is_opto'] = df['is_opto'] | df[task_col].apply(
            lambda x: 'photo' in str(x).lower() if pd.notna(x) else False
        )

    return df


def _parse_date(val) -> Optional[str]:
    if pd.isna(val):
        return None
    try:
        if isinstance(val, (int, float)):
            return str(int(val))
        return pd.to_datetime(str(val)).strftime('%Y%m%d')
    except Exception:
        return None


def _age_iso(dob, date_str: Optional[str]) -> str:
    try:
        birth = pd.to_datetime(dob)
        session = pd.to_datetime(date_str, format='%Y%m%d')
        return f'P{(session - birth).days}D'
    except Exception:
        return 'P0D'


# ── File discovery ────────────────────────────────────────────────────────────

def discover_session_files(
    root_dir: Path,
    mouse_id: str,
    date_str: str,
    session_num: int,
) -> dict:
    """Locate processed data files for one session.

    Expected folder structure under root_dir:
      <date>_sp/
        session_<N>/
          ephys/
            spike_times.mat                        — spike times per unit
            spikeWaveforms_<basename>.mat           — mean waveforms per unit
            <basename>_info.json                   — recording metadata (from Blackrock)
            trialInfo_<mouse_id>_<date>.csv        — trial parameters
            trialInfo_<mouse_id>_cut_<date>.csv    — whisker-cut session variant
            SpikeSorting/<basename>/
              <basename>_trialTTLs.csv             — TTL event timestamps
              kilosort2/
                cluster_group.tsv                  — phy quality labels
    """
    files: dict = {}

    session_dir = root_dir / f'{date_str}_sp' / f'session_{session_num}'
    if not session_dir.exists():
        return files

    files['session_dir'] = session_dir
    ephys_dir = session_dir / 'ephys'
    if not ephys_dir.exists():
        return files

    files['ephys_dir'] = ephys_dir
    basename = f'{date_str}_sp_{mouse_id}_session{session_num}'
    files['basename'] = basename

    # spike_times.mat
    _try_file(files, 'spike_times_mat', ephys_dir / 'spike_times.mat')

    # spikeWaveforms — exact name first, then glob fallback
    wf = ephys_dir / f'spikeWaveforms_{basename}.mat'
    if not wf.exists():
        matches = list(ephys_dir.glob('spikeWaveforms_*.mat'))
        wf = matches[0] if matches else wf
    _try_file(files, 'waveforms_mat', wf)

    # session metadata JSON
    jf = ephys_dir / f'{basename}_info.json'
    if not jf.exists():
        matches = list(ephys_dir.glob('*_info.json'))
        jf = matches[0] if matches else jf
    _try_file(files, 'info_json', jf)

    # trialInfo CSV — prefer the _cut variant (post-whisker-cutting session)
    for pat in (
        f'trialInfo_{mouse_id}_cut_{date_str}.csv',
        f'trialInfo_{mouse_id}_{date_str}.csv',
    ):
        if _try_file(files, 'trial_csv', ephys_dir / pat):
            break
    if 'trial_csv' not in files:
        matches = list(ephys_dir.glob('trialInfo_*.csv'))
        if matches:
            files['trial_csv'] = matches[0]

    # TTL CSV and Kilosort2 cluster labels — inside SpikeSorting/<basename>/
    ss_base = ephys_dir / 'SpikeSorting' / basename
    if not ss_base.exists():
        # Fallback: first subdirectory of SpikeSorting/
        ss_root = ephys_dir / 'SpikeSorting'
        subdirs = [p for p in ss_root.iterdir() if p.is_dir()] if ss_root.exists() else []
        ss_base = subdirs[0] if subdirs else ss_base

    ttl = ss_base / f'{basename}_trialTTLs.csv'
    if not ttl.exists():
        matches = list(ss_base.glob('*_trialTTLs.csv')) if ss_base.exists() else []
        ttl = matches[0] if matches else ttl
    _try_file(files, 'ttl_csv', ttl)

    _try_file(files, 'cluster_group_tsv', ss_base / 'kilosort2' / 'cluster_group.tsv')

    return files


def _try_file(files: dict, key: str, path: Path) -> bool:
    if path.exists():
        files[key] = path
        return True
    return False


# ── Data loading ──────────────────────────────────────────────────────────────

def _load_mat(path: Path):
    """Load a MATLAB .mat file (v5 via scipy or v7.3/HDF5 via h5py)."""
    try:
        return scipy.io.loadmat(str(path), squeeze_me=True, struct_as_record=False)
    except NotImplementedError:
        return h5py.File(str(path), 'r')


def read_spike_sorting(files: dict) -> Optional[dict]:
    """Load spike times, waveforms, and quality labels.

    spike_times.mat expected format:
      'spike_times': cell array (n_units,) — each element is a float64 vector
                     of spike times in seconds from recording start.
      'cluster_ids' (or 'unit_ids'): int array (n_units,) — Kilosort cluster IDs.

      Alternative: 2-column matrix [spike_time, unit_id] (one row per spike).

    spikeWaveforms_<basename>.mat expected format:
      'waveforms': float array (n_units, n_channels, n_samples)
                   or (n_units, n_samples) for single-channel means.

    Returns dict with keys:
      spike_times   — list of float arrays (one per unit)
      unit_ids      — int array
      quality       — list of str ('good', 'mua', 'noise', 'unsorted')
      waveform_mean — list of float arrays or list of None
    """
    if 'spike_times_mat' not in files:
        return None

    mat = _load_mat(files['spike_times_mat'])
    available = [k for k in mat if not k.startswith('_')] if isinstance(mat, dict) else list(mat.keys())

    # Locate the spike-times variable
    spike_var = None
    for name in ('spike_times', 'spikeTimes', 'st', 'spiketimes', 'SpikeTimes'):
        if name in mat:
            spike_var = mat[name]
            break
    if spike_var is None:
        print(f'  WARNING: no spike_times variable in {files["spike_times_mat"].name}')
        print(f'  Available variables: {available}')
        return None

    # Decode into list-of-arrays (one per unit)
    if hasattr(spike_var, 'dtype') and spike_var.dtype == object:
        # MATLAB cell array → scipy object array
        spike_arrays = [np.asarray(spike_var[i], dtype=float).ravel() for i in range(len(spike_var))]
        unit_ids = np.arange(len(spike_arrays))
    elif hasattr(spike_var, 'ndim') and spike_var.ndim == 2 and spike_var.shape[1] == 2:
        # Two-column matrix: col0 = time, col1 = unit ID
        uid_arr = spike_var[:, 1].astype(int)
        unique_ids = np.unique(uid_arr)
        spike_arrays = [spike_var[uid_arr == u, 0] for u in unique_ids]
        unit_ids = unique_ids
    else:
        print(f'  WARNING: unexpected spike_times format — shape={getattr(spike_var, "shape", "?")}')
        return None

    # Override unit IDs if stored separately
    for id_name in ('cluster_ids', 'unit_ids', 'clusterIds', 'unitIds', 'cids'):
        if id_name in mat:
            unit_ids = np.asarray(mat[id_name], dtype=int).ravel()
            break

    # Quality labels from phy cluster_group.tsv
    quality = ['unsorted'] * len(unit_ids)
    if 'cluster_group_tsv' in files:
        try:
            cg = pd.read_csv(files['cluster_group_tsv'], sep='\t')
            cg.columns = _norm_cols(cg.columns)
            id_col = 'cluster_id' if 'cluster_id' in cg.columns else cg.columns[0]
            lbl_col = 'group' if 'group' in cg.columns else cg.columns[1]
            qmap = dict(zip(cg[id_col].astype(int), cg[lbl_col].astype(str)))
            quality = [qmap.get(int(uid), 'unsorted') for uid in unit_ids]
        except Exception as e:
            print(f'  WARNING: could not read cluster_group.tsv: {e}')

    # Mean waveforms
    waveform_mean: list = [None] * len(unit_ids)
    if 'waveforms_mat' in files:
        try:
            wmat = _load_mat(files['waveforms_mat'])
            for name in ('waveforms', 'meanWaveforms', 'wf', 'wave_forms', 'Waveforms'):
                if name in wmat:
                    wf = np.asarray(wmat[name])
                    if wf.ndim == 3:        # (n_units, n_channels, n_samples)
                        wf = wf.mean(axis=1)
                    waveform_mean = [wf[i] for i in range(min(wf.shape[0], len(unit_ids)))]
                    break
        except Exception as e:
            print(f'  WARNING: could not load waveforms: {e}')

    return {
        'spike_times': spike_arrays,
        'unit_ids': unit_ids,
        'quality': quality,
        'waveform_mean': waveform_mean,
    }


def read_trial_info(files: dict) -> Optional[pd.DataFrame]:
    """Load trial information from trialInfo CSV.

    Expected columns (WP_fwd20 task with Zaber wall stage):
      - Start/stop times: e.g. 't_start'/'t_stop', 'onset'/'offset', or just 't'
      - Wall position: 'wall_dist_mm', 'position_mm', or similar
      - Trial type / direction: 'trial_type', 'direction', 'task'
      - Loop number: 'loop_num', 'sweep_num'

    All columns are stored in the NWB trials table. Time columns are
    detected by name pattern.
    """
    if 'trial_csv' not in files:
        return None
    try:
        df = pd.read_csv(files['trial_csv'])
    except Exception as e:
        print(f'  WARNING: could not read trial CSV: {e}')
        return None
    if df.empty:
        return None
    df.columns = _norm_cols(df.columns)
    return df


def read_ttl_events(files: dict) -> Optional[pd.DataFrame]:
    """Load TTL event timestamps from <basename>_trialTTLs.csv.

    Expected columns:
      - Time: 't', 'time', 'timestamp', 't_start'  (seconds from recording start)
      - Event/channel: 'ttl', 'channel', 'event_id', 'value', 'digital_val'
      - Optional: 'event_type' string labels (e.g. 'trial_start', 'laser_on')
    """
    if 'ttl_csv' not in files:
        return None
    try:
        df = pd.read_csv(files['ttl_csv'])
    except Exception as e:
        print(f'  WARNING: could not read TTL CSV: {e}')
        return None
    if df.empty:
        return None
    df.columns = _norm_cols(df.columns)
    return df


def read_session_json(files: dict) -> dict:
    """Load session metadata from Blackrock info JSON."""
    if 'info_json' not in files:
        return {}
    try:
        with open(files['info_json']) as f:
            return json.load(f)
    except Exception as e:
        print(f'  WARNING: could not read info JSON: {e}')
        return {}


# ── NWB assembly ──────────────────────────────────────────────────────────────

def _detect_time_cols(df: pd.DataFrame) -> tuple[Optional[str], Optional[str]]:
    """Return (start_col, stop_col) by pattern-matching column names."""
    cols = list(df.columns)
    start = next(
        (c for c in cols if any(x in c for x in ('t_start', 'start_time', 'tstart', 'onset', 't_on'))),
        None,
    )
    stop = next(
        (c for c in cols if any(x in c for x in ('t_stop', 'stop_time', 'tstop', 'tend', 'offset', 'end_time', 't_off'))),
        None,
    )
    # Fallback: a bare 't' or 'time' column acts as the start time only
    if start is None:
        start = next((c for c in cols if c in ('t', 'time', 'timestamp')), None)
    return start, stop


def build_nwbfile(row: pd.Series, sheet_name: str, session_meta: dict) -> NWBFile:
    """Create NWBFile with subject and session metadata."""
    mouse_id = str(row.get('mouse_id', ''))
    date_str = row.get('date_str') or datetime.now().strftime('%Y%m%d')
    session_num = row.get('session', 1)

    # Session start time: JSON > fallback to midnight on recording date
    start_time: Optional[datetime] = None
    for key in ('start_time', 'recording_start', 'session_start'):
        if session_meta.get(key):
            try:
                start_time = pd.to_datetime(session_meta[key]).to_pydatetime()
                break
            except Exception:
                pass
    if start_time is None:
        try:
            start_time = datetime.strptime(date_str, '%Y%m%d')
        except Exception:
            start_time = datetime.now()
    if start_time.tzinfo is None:
        start_time = start_time.replace(tzinfo=tz.tzlocal())

    identifier = f'{date_str}_{mouse_id}_session{session_num}'

    # Subject description: prefer 'experiment_' (merged column from 'Experiment ')
    exp_desc = str(row.get('experiment_', row.get('experiment', 'PrV wall distance experiment')))

    nwbfile = NWBFile(
        session_description=str(row.get('session_description', f'PrV wall distance experiment ({sheet_name})')),
        identifier=identifier,
        session_start_time=start_time,
        session_id=identifier,
        lab='Wang Lab',
        institution='MIT',
        experiment_description=f'Peri-head distance coding in the mouse brainstem — {sheet_name}',
    )
    nwbfile.subject = Subject(
        subject_id=mouse_id,
        age=str(row.get('subject_age', 'P0D')),
        sex=str(row.get('subject_sex', 'U')),
        species='Mus musculus',
        genotype=str(row.get('subject_genotype', 'WT')),
        description=exp_desc,
    )
    return nwbfile


def add_probe_electrodes(nwbfile: NWBFile, probe_name: str, electrode_loc: str) -> None:
    """Add device, electrode group, and a single placeholder electrode row.

    The electrode row is required for the units table DynamicTableRegion
    reference even when raw channel data is not included.
    """
    device = nwbfile.create_device(
        name='probe',
        description=str(probe_name),
        manufacturer='NeuroNexus',
    )
    eg = nwbfile.create_electrode_group(
        name='probe_0',
        description=f'{probe_name} in {electrode_loc}',
        location=str(electrode_loc),
        device=device,
    )
    nwbfile.add_electrode(group=eg, location=str(electrode_loc))


def add_units(nwbfile: NWBFile, spike_data: dict) -> None:
    """Populate the NWB units table from spike sorting results."""
    has_waveforms = any(w is not None for w in spike_data['waveform_mean'])

    nwbfile.add_unit_column('unit_id', 'Kilosort cluster ID')
    nwbfile.add_unit_column('quality', 'Manual curation quality label (good / mua / noise / unsorted)')
    if has_waveforms:
        nwbfile.add_unit_column('waveform_mean', 'Mean spike waveform (µV, averaged across channels if multi-channel)')

    electrodes_region = nwbfile.create_electrode_table_region([0], description='probe recording sites')

    for uid, st, qual, wf in zip(
        spike_data['unit_ids'],
        spike_data['spike_times'],
        spike_data['quality'],
        spike_data['waveform_mean'],
    ):
        kwargs: dict = dict(
            spike_times=np.asarray(st, dtype=float),
            unit_id=int(uid),
            quality=str(qual),
            electrodes=electrodes_region,
        )
        if has_waveforms and wf is not None:
            kwargs['waveform_mean'] = np.asarray(wf, dtype=float)
        nwbfile.add_unit(**kwargs)


def add_trials(nwbfile: NWBFile, trial_df: pd.DataFrame) -> None:
    """Populate the NWB trials table from the trialInfo CSV.

    Time columns are detected automatically; all other columns are stored
    as additional trial metadata with their original names.
    """
    start_col, stop_col = _detect_time_cols(trial_df)
    if start_col is None:
        print('  WARNING: no time column found in trialInfo CSV — trials table skipped')
        return

    extra_cols = [c for c in trial_df.columns if c not in (start_col, stop_col)]
    for col in extra_cols:
        is_numeric = pd.api.types.is_numeric_dtype(trial_df[col])
        nwbfile.add_trial_column(col, f'{col} (trialInfo CSV, {"float" if is_numeric else "str"})')

    for _, row in trial_df.iterrows():
        start = float(row[start_col])
        stop = float(row[stop_col]) if stop_col and pd.notna(row[stop_col]) else start + 0.001
        kwargs: dict = {'start_time': start, 'stop_time': stop}
        for col in extra_cols:
            val = row[col]
            if pd.api.types.is_numeric_dtype(trial_df[col]):
                kwargs[col] = float(val) if pd.notna(val) else float('nan')
            else:
                kwargs[col] = str(val) if pd.notna(val) else ''
        nwbfile.add_trial(**kwargs)


def add_opto_intervals(nwbfile: NWBFile, ttl_df: pd.DataFrame, row: pd.Series) -> None:
    """Add optogenetic stimulation intervals from TTL events.

    Pairs consecutive ON (value=1) / OFF (value=0) events into intervals.
    If events are string-labelled, each laser-on event is stored as an
    instantaneous interval.

    The stimulation type (pulsed / continuous) is inferred from the
    session description notes.
    """
    time_col, _ = _detect_time_cols(ttl_df)
    if time_col is None:
        time_col = next((c for c in ttl_df.columns if c in ('t', 'time', 'timestamp')), None)
    if time_col is None:
        print('  WARNING: no time column in TTL CSV — opto intervals skipped')
        return

    # Find the event/value column
    event_col = next(
        (c for c in ttl_df.columns if any(x in c for x in ('laser', 'opto', 'photo', 'ttl', 'event', 'value', 'val'))),
        None,
    )

    stim_type = 'continuous'
    tasks_str = str(row.get('session_description', '')).lower()
    if any(x in tasks_str for x in ('pulse', 'pulsed', 'photo')):
        stim_type = 'pulsed'

    opto = TimeIntervals(
        name='optogenetic_stimulation',
        description='Optogenetic stimulation epochs extracted from TTL events',
    )
    opto.add_column('stim_type', 'Stimulation waveform type (pulsed or continuous)')

    if event_col and pd.api.types.is_numeric_dtype(ttl_df[event_col]):
        # Numeric: 1 = ON, 0 = OFF
        times = ttl_df[time_col].values
        vals = ttl_df[event_col].values
        i = 0
        while i < len(vals):
            if vals[i] == 1:
                j = i + 1
                while j < len(vals) and vals[j] != 0:
                    j += 1
                t_stop = float(times[j]) if j < len(vals) else float(times[-1])
                opto.add_row(start_time=float(times[i]), stop_time=t_stop, stim_type=stim_type)
                i = j + 1
            else:
                i += 1
    else:
        # String events or unknown format — store all rows as 1 ms intervals
        for _, r in ttl_df.iterrows():
            t = float(r[time_col])
            opto.add_row(start_time=t, stop_time=t + 0.001, stim_type=stim_type)

    if len(opto) > 0:
        nwbfile.add_time_intervals(opto)
    else:
        print('  WARNING: no optogenetic events found in TTL CSV')


# ── Session conversion ────────────────────────────────────────────────────────

def convert_session(
    row: pd.Series,
    sheet_name: str,
    root_dir: Path,
    output_dir: Path,
    inspect_only: bool = False,
) -> bool:
    """Convert one session row to an NWB file. Returns True if file was written."""
    mouse_id = str(row.get('mouse_id', '')).strip()
    date_str = row.get('date_str')
    session_num = row.get('session', 1)

    if not mouse_id or not date_str:
        return False

    label = f'{mouse_id}_{date_str}_s{session_num}'
    print(f'\n--- {label}  [{sheet_name}] ---')

    if not row.get('spike_sorting_done', False):
        print('  skip: spike sorting not marked done')
        return False

    files = discover_session_files(root_dir, mouse_id, date_str, int(session_num))
    if 'ephys_dir' not in files:
        expected = root_dir / f'{date_str}_sp' / f'session_{session_num}'
        print(f'  skip: session directory not found ({expected})')
        return False

    if inspect_only:
        for key in ('spike_times_mat', 'waveforms_mat', 'info_json', 'trial_csv', 'ttl_csv', 'cluster_group_tsv'):
            status = str(files[key]) if key in files else '(not found)'
            print(f'  {key}: {status}')
        return False

    # Load all data sources
    spike_data = read_spike_sorting(files)
    trial_df = read_trial_info(files)
    ttl_df = read_ttl_events(files)
    session_meta = read_session_json(files)

    n_units = len(spike_data['spike_times']) if spike_data else 0
    n_trials = len(trial_df) if trial_df is not None else 0
    n_ttl = len(ttl_df) if ttl_df is not None else 0
    print(f'  units={n_units}  trials={n_trials}  TTL events={n_ttl}')

    if spike_data is None and trial_df is None and ttl_df is None:
        print('  skip: no data found')
        return False

    # Assemble NWB file
    nwbfile = build_nwbfile(row, sheet_name, session_meta)

    probe_name = str(row.get('probe', 'unknown'))
    electrode_loc = str(row.get('electrode_loc', row.get('electrode_loc_x', 'unknown')))
    add_probe_electrodes(nwbfile, probe_name, electrode_loc)

    if spike_data:
        add_units(nwbfile, spike_data)
    if trial_df is not None:
        add_trials(nwbfile, trial_df)
    if ttl_df is not None and row.get('is_opto', False):
        add_opto_intervals(nwbfile, ttl_df, row)

    out_path = output_dir / f'{label}.nwb'
    with NWBHDF5IO(str(out_path), 'w') as io:
        io.write(nwbfile)
    print(f'  -> {out_path}')
    return True


# ── CLI ───────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description='Convert processed PrV session data to NWB (Stage 1: spike times + trials).',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Convert all sessions where spike sorting is done:
  python convert_to_nwb.py WallPassing_StatusTable_frozen_20250701.xlsx nwb_output/ \\
      --root-data-dir /path/to/PrV_Wall_Recordings/

  # Inspect file discovery for one sheet (no files written):
  python convert_to_nwb.py WallPassing_StatusTable_frozen_20250701.xlsx nwb_output/ \\
      --root-data-dir /path/to/PrV_Wall_Recordings/ --sheet cutting_sp --inspect

  # Single mouse, with NWB Inspector validation:
  python convert_to_nwb.py ... --mouse Ephys31 --validate
        """,
    )
    parser.add_argument('excel_path', help='Excel metadata spreadsheet')
    parser.add_argument('output_dir', help='Directory for output NWB files')
    parser.add_argument('--root-data-dir', required=True, help='Root of PrV_Wall_Recordings/ folder tree')
    parser.add_argument('--sheet', help='Process only this experiment sheet (default: all)')
    parser.add_argument('--mouse', help='Process only sessions from this Mouse ID')
    parser.add_argument('--inspect', action='store_true',
                        help='Report discovered files for each session without writing NWB')
    parser.add_argument('--validate', action='store_true',
                        help='Run NWB Inspector validation on written files')
    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    if not args.inspect:
        output_dir.mkdir(parents=True, exist_ok=True)

    root_dir = Path(args.root_data_dir)

    print(f'Excel:      {args.excel_path}')
    print(f'Output:     {output_dir}')
    print(f'Data root:  {root_dir}')
    print()

    print('Reading Excel metadata...')
    sheets_and_dfs = read_excel_metadata(args.excel_path, sheet_name=args.sheet)

    n_written = 0
    for sheet_name, df in sheets_and_dfs:
        if args.mouse:
            df = df[df['mouse_id'] == args.mouse]
        for _, row in df.iterrows():
            if convert_session(row, sheet_name, root_dir, output_dir, inspect_only=args.inspect):
                n_written += 1

    action = 'inspected' if args.inspect else 'converted'
    total = sum(len(df) for _, df in sheets_and_dfs)
    print(f'\nDone. {n_written}/{total} sessions {action}.')

    if args.validate and not args.inspect:
        print('\nValidating NWB files...')
        try:
            from nwbinspector import inspect_nwbfile, format_messages, Importance
            for nwb_path in sorted(output_dir.glob('*.nwb')):
                results = [r for r in inspect_nwbfile(nwbfile_path=nwb_path)
                           if r.importance >= Importance.BEST_PRACTICE_SUGGESTION]
                if results:
                    print(f'\n{nwb_path.name}:')
                    for msg in format_messages(results):
                        print(f'  {msg}')
                else:
                    print(f'  OK  {nwb_path.name}')
        except ImportError:
            print('  nwbinspector not installed; skipping')


if __name__ == '__main__':
    main()
