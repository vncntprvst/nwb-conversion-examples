Downloaded intermediate mat files from the cluster (should try to run Step 1 locally too)

### Python NWB conversion

```sh
cd "projects/Peri-head distance PrV"
.venv\Scripts\python convert_processed_to_nwb.py ^
    --input-dir E:\XiaoSeversonEtAl2026\NWB\intermediate_exports ^
    --output-dir E:\XiaoSeversonEtAl2026\NWB\local_nwb_files ^
    --overwrite
```

### Plotting Figure 2 example units

cd "projects/Peri-head distance PrV"
.venv\Scripts\python plot_figure2_from_nwb.py ^
    "E:\XiaoSeversonEtAl2026\NWB\local_nwb_files" ^
    --output "E:\XiaoSeversonEtAl2026\NWB\figures\figure2_from_nwb.png"

