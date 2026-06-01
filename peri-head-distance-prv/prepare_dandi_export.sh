#!/usr/bin/env bash
# Prepare PrV peri-head distance NWB outputs for DANDI upload.
#
# Default behavior is conservative: download/open the Dandiset workspace,
# regenerate the unit summary CSV, copy helper code assets, and run a dry-run
# organize. Pass --apply to actually organize NWB files into the Dandiset
# folder, and --upload to upload after validation.

set -euo pipefail

DANDISET_ID="${DANDISET_ID:-001687}"
REPO_DIR="${REPO_DIR:-/orcd/home/002/prevosto/Code/NWB/wanglab_nwb}"
NWB_DIR="${NWB_DIR:-/orcd/scratch/bcs/002/Vincent/XiaoSeversonEtAl2026/NWB/nwb_files}"
WORK_DIR="${WORK_DIR:-/orcd/scratch/bcs/002/Vincent/XiaoSeversonEtAl2026/NWB}"
DANDI_ROOT="${DANDI_ROOT:-${WORK_DIR}/dandi_${DANDISET_ID}}"
DANDI="${DANDI:-${REPO_DIR}/.venv/bin/dandi}"
PYTHON="${PYTHON:-${REPO_DIR}/.venv/bin/python}"

PROJECT_DIR="${REPO_DIR}/projects/Peri-head distance PrV"
SUMMARY_CSV="${WORK_DIR}/unit_tuning_summary.csv"
DANDISET_DIR="${DANDI_ROOT}/${DANDISET_ID}"
CODE_DIR="${DANDISET_DIR}/code/peri-head-distance-prv"
DERIVATIVES_DIR="${DANDISET_DIR}/derivatives"

APPLY_ORGANIZE=0
UPLOAD=0
while [ "$#" -gt 0 ]; do
    case "$1" in
        --apply)
            APPLY_ORGANIZE=1
            ;;
        --upload)
            APPLY_ORGANIZE=1
            UPLOAD=1
            ;;
        -h|--help)
            cat <<EOF
Usage: bash prepare_dandi_export.sh [--apply] [--upload]

Environment overrides:
  DANDISET_ID=${DANDISET_ID}
  REPO_DIR=${REPO_DIR}
  NWB_DIR=${NWB_DIR}
  WORK_DIR=${WORK_DIR}
  DANDI_ROOT=${DANDI_ROOT}
  DANDI=${DANDI}
  PYTHON=${PYTHON}

Default mode performs a dry-run organize only.
--apply   Run the actual dandi organize and validate the Dandiset folder.
--upload  Run organize, validate, and dandi upload.
EOF
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            exit 2
            ;;
    esac
    shift
done

echo "=== Inputs ==="
echo "DANDISET_ID: ${DANDISET_ID}"
echo "REPO_DIR:    ${REPO_DIR}"
echo "NWB_DIR:     ${NWB_DIR}"
echo "DANDI_ROOT:  ${DANDI_ROOT}"
echo "DANDISET:    ${DANDISET_DIR}"

if [ ! -d "$NWB_DIR" ]; then
    echo "ERROR: NWB_DIR does not exist: $NWB_DIR" >&2
    exit 1
fi

mkdir -p "$DANDI_ROOT"
if [ ! -f "${DANDISET_DIR}/dandiset.yaml" ]; then
    echo ""
    echo "=== Downloading Dandiset workspace ==="
    (cd "$DANDI_ROOT" && "$DANDI" download "DANDI:${DANDISET_ID}")
else
    echo ""
    echo "=== Reusing existing Dandiset workspace ==="
fi

echo ""
echo "=== Generating dataset-level unit summary ==="
"$PYTHON" "${PROJECT_DIR}/export_units_table_from_nwb.py" "$NWB_DIR" --output "$SUMMARY_CSV"

echo ""
echo "=== Copying helper assets into Dandiset workspace ==="
mkdir -p "$CODE_DIR" "$DERIVATIVES_DIR"
cp "$SUMMARY_CSV" "${DERIVATIVES_DIR}/unit_tuning_summary.csv"
cp "${PROJECT_DIR}/export_units_table_from_nwb.py" "$CODE_DIR/"
cp "${PROJECT_DIR}/plot_figure2_from_nwb.py" "$CODE_DIR/"
sed -E \
    -e 's|(/[^/ ]+)+/XiaoSeversonEtAl2026/NWB/|/path/to/XiaoSeversonEtAl2026/NWB/|g' \
    -e 's|(/[^/ ]+)+/wanglab_nwb|/path/to/wanglab_nwb|g' \
    "${PROJECT_DIR}/readme.md" > "${CODE_DIR}/README.md"
cp "${PROJECT_DIR}/requirements.txt" "$CODE_DIR/"

echo ""
echo "=== DANDI organize dry run ==="
(cd "$DANDISET_DIR" && "$DANDI" organize "$NWB_DIR" -f dry)

if [ "$APPLY_ORGANIZE" -eq 0 ]; then
    echo ""
    echo "Dry run complete. Re-run with --apply to organize files into the Dandiset workspace."
    exit 0
fi

echo ""
echo "=== DANDI organize ==="
(cd "$DANDISET_DIR" && "$DANDI" organize "$NWB_DIR")

echo ""
echo "=== DANDI validate ==="
(cd "$DANDISET_DIR" && "$DANDI" validate .)

if [ "$UPLOAD" -eq 0 ]; then
    echo ""
    echo "Prepared Dandiset workspace: $DANDISET_DIR"
    echo "Run with --upload, or run manually: cd '$DANDISET_DIR' && '$DANDI' upload"
    exit 0
fi

if [ -z "${DANDI_API_KEY:-}" ]; then
    echo "ERROR: DANDI_API_KEY is not set; refusing upload." >&2
    exit 1
fi

echo ""
echo "=== DANDI upload ==="
(cd "$DANDISET_DIR" && "$DANDI" upload)
