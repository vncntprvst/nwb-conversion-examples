"""Export one row per unit from processed PrV peri-head distance NWB files.

This script is intended as a lightweight re-use helper for the DANDI dataset.
It scans one or more NWB files and writes a CSV table containing session-level
metadata and the unit-level classification/properties stored in the NWB Units
table.

Example:
    python export_units_table_from_nwb.py E:/XiaoSeversonEtAl2026/NWB/nwb_files \
        --output E:/XiaoSeversonEtAl2026/NWB/unit_tuning_summary.csv
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd
from pynwb import NWBHDF5IO


DEFAULT_UNIT_COLUMNS = [
    "unit_label",
    "wall_responsive",
    "wall_tuned",
    "activated",
    "suppressed",
    "tuning_type",
    "pref_dist_index",
    "pref_dist_mm",
    "low_firing",
]

DEFAULT_FLOAT_DIGITS = 6


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Export a dataset-level unit tuning/property table from NWB files."
    )
    parser.add_argument(
        "inputs",
        type=Path,
        nargs="+",
        help="NWB files and/or directories containing *.nwb files.",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        required=True,
        help="Output CSV path.",
    )
    parser.add_argument(
        "--recursive",
        action="store_true",
        help="Recursively search input directories for *.nwb files.",
    )
    parser.add_argument(
        "--include-trial-include",
        action="store_true",
        help=(
            "Include trial_include as a compact semicolon-delimited 0/1 string. "
            "By default, only trial_include_count and trial_count are exported."
        ),
    )
    parser.add_argument(
        "--float-digits",
        type=int,
        default=DEFAULT_FLOAT_DIGITS,
        help="Number of decimal places for exported floating-point values.",
    )
    return parser.parse_args()


def iter_nwb_files(inputs: Iterable[Path], recursive: bool) -> list[Path]:
    files: list[Path] = []
    for path in inputs:
        if path.is_file() and path.suffix.lower() == ".nwb":
            files.append(path)
        elif path.is_dir():
            pattern = "**/*.nwb" if recursive else "*.nwb"
            files.extend(path.glob(pattern))
        else:
            raise FileNotFoundError(f"No NWB file or directory found at {path}")
    return sorted(set(files))


def round_float(value: float, digits: int) -> float | str:
    if np.isnan(value):
        return ""
    return round(float(value), digits)


def scalar_or_empty(value, float_digits: int) -> str | float | int | bool:
    if value is None:
        return ""
    if isinstance(value, (np.bool_, bool)):
        return bool(value)
    if isinstance(value, (np.integer, int)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        return round_float(float(value), float_digits)
    return str(value)


def as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def count_spikes(value) -> int:
    return len(as_list(value))


def trial_include_summary(value) -> tuple[int, int, str]:
    flags = [bool(v) for v in as_list(value)]
    encoded = ";".join("1" if v else "0" for v in flags)
    return len(flags), int(sum(flags)), encoded


def format_float_list(values: Iterable[float], digits: int) -> str:
    formatted = []
    for value in values:
        rounded = round_float(float(value), digits)
        formatted.append(str(rounded))
    return ";".join(formatted)


def session_distance_axis(nwb, float_digits: int) -> str:
    if "wall_tuning" not in nwb.processing:
        return ""
    module = nwb.processing["wall_tuning"]
    if "distance_axis" not in module.data_interfaces:
        return ""
    distances = module["distance_axis"].to_dataframe()["distance_mm"].to_numpy(float)
    return format_float_list(distances, float_digits)


def export_rows(nwb_path: Path, include_trial_include: bool, float_digits: int) -> list[dict]:
    rows = []
    with NWBHDF5IO(str(nwb_path), "r", load_namespaces=True) as io:
        nwb = io.read()
        units = nwb.units.to_dataframe()
        subject = nwb.subject
        distance_axis = session_distance_axis(nwb, float_digits)

        for unit_index, unit in units.iterrows():
            trial_count, trial_include_count, trial_include = trial_include_summary(
                unit["trial_include"] if "trial_include" in units.columns else []
            )
            row = {
                "nwb_file": nwb_path.name,
                "nwb_path": str(nwb_path),
                "session_id": nwb.session_id or "",
                "session_description": nwb.session_description or "",
                "session_start_time": str(nwb.session_start_time) if nwb.session_start_time else "",
                "subject_id": subject.subject_id if subject else "",
                "subject_sex": subject.sex if subject else "",
                "subject_age": subject.age if subject else "",
                "subject_species": subject.species if subject else "",
                "unit_index": int(unit_index),
                "spike_count": count_spikes(unit["spike_times"]) if "spike_times" in units.columns else 0,
                "trial_count": trial_count,
                "trial_include_count": trial_include_count,
                "tuning_distance_axis_mm": distance_axis,
            }

            for column in DEFAULT_UNIT_COLUMNS:
                row[column] = scalar_or_empty(unit[column], float_digits) if column in units.columns else ""

            if include_trial_include:
                row["trial_include"] = trial_include

            rows.append(row)
    return rows


def main() -> None:
    args = parse_args()
    nwb_files = iter_nwb_files(args.inputs, recursive=args.recursive)
    if not nwb_files:
        raise FileNotFoundError("No .nwb files found in the requested inputs")

    rows = []
    for nwb_file in nwb_files:
        rows.extend(
            export_rows(
                nwb_file,
                include_trial_include=args.include_trial_include,
                float_digits=args.float_digits,
            )
        )

    table = pd.DataFrame(rows)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    table.to_csv(args.output, index=False, float_format=f"%.{args.float_digits}f")
    print(f"Wrote {len(table)} unit rows from {len(nwb_files)} NWB files to {args.output}")


if __name__ == "__main__":
    main()
