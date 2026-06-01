Wenxi's naive silicon probe data is stored here: /orcd/archive/fan_wang/001/all_staff/Kyle/Publications/XiaoSeversonEtAl2026/NWB

Todo:
# Standardize Wenxi's PrV Peri-head distance data

# Subject metadata is entered on BrainSTEM

# Build NWB ingester

# Organize data per session/subject as matlab struct/table

# Compile CSV master spreadsheet
one row per unit

# Folder structure containing all raw data
preferably just the sessions that went into final paper

# Data types

# session data
spike_times
pass start times
wall distance
trial conditions
laser start/end
whisker condition - cut to which whisker(s)
recording apparatus metadata (from Brainstem)
channel map

# Unit metadata
response classification (activated, suppressed)
tuning classification (proximity, map, ambiguous, suppressed only, untuned)

# Table this for now
frame_times (to sync video and ephys)
whisker_data
whisker_video
raw ephys