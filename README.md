# NWB conversion examples for DANDI deposition

Complete, worked examples of converting U19 experimental data to
[NWB](https://www.nwb.org/) and depositing it on the
[DANDI Archive](https://dandiarchive.org). Each example is a self-contained,
copy-and-adapt reference tied to a specific published dataset. Part of the U19 Data
Science Core
([U19-data-management-and-processing](https://github.com/vncntprvst/U19-data-management-and-processing)).

This repository contains **code only** — no datasets. Data should be obtained from the
corresponding Dandiset; result/derived tables are regenerated from the downloaded NWB
files (see each example's README). `.gitignore` blocks raw data, NWB, and large result
artifacts from being committed.

## Examples

| Example | Dataset | Description |
|---|---|---|
| [`peri-head-distance-prv/`](peri-head-distance-prv/) | DANDI **[001687](https://dandiarchive.org/dandiset/001687/draft)** (in press; embargoed until publication) | Peri-head distance coding in the mouse brainstem (Xiao–Severson et al. 2026). MATLAB export → Python NWB conversion of Kilosort2 units, trials, tuning curves, PSTHs; DANDI prep + figure-reproduction assets. |

*(Further per-modality examples will be added as datasets are deposited.)*

## Relationship to the other Core tools

- **[dataset-manager](https://github.com/vncntprvst/dataset-manager)** generates a *custom*
  conversion script per project (guided app).
- **[ingestion_scripts](https://github.com/Rhythm-n-Rodents/ingestion_scripts)** is the
  broad library of per-modality/per-language conversion examples and guidelines.
- **This repo** collects *complete, published* conversion → deposition walkthroughs that a
  re-user can follow end-to-end against a real Dandiset.

## Provenance

Extracted from `wanglab_nwb` (`projects/Peri-head distance PrV`). No datasets or credentials
are included; the DANDI upload step reads `DANDI_API_KEY` from the environment.
