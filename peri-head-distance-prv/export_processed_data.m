% export_processed_data.m
% Export processed Peri-head distance data from MATLAB table objects to
% HDF5-readable v7.3 .mat files (one per session), for NWB conversion.
%
% Usage:
%   Run this script with MATLAB loaded via:
%   module load matlab/matlab-2025b
%   matlab -nodisplay -nosplash -batch "run('export_processed_data.m')"
%
% Output: one .mat (v7.3) file per session in OUTPUT_DIR

%% Paths
DATA_DIR   = '/orcd/archive/fan_wang/001/all_staff/Kyle/Publications/XiaoSeversonEtAl2026/NWB';
RAW_DIR    = '/orcd/archive/fan_wang/001/all_staff/Wenxi/PrV_Wall_Recordings';
XLSX_PATH  = '/orcd/home/002/prevosto/Code/NWB/wanglab_nwb/projects/Peri-head distance PrV/WallPassing_StatusTable_frozen_20250701.xlsx';
OUTPUT_DIR = '/orcd/scratch/bcs/002/Vincent/XiaoSeversonEtAl2026/NWB/intermediate_exports';

if ~exist(OUTPUT_DIR, 'dir')
    mkdir(OUTPUT_DIR);
end

%% Load processed data
fprintf('Loading MATLAB data files...\n');
load(fullfile(DATA_DIR, 'sessionTable_naive.mat'));   % -> sessionTable
load(fullfile(DATA_DIR, 'unitTable_naive.mat'));       % -> unitTable
load(fullfile(DATA_DIR, 'tuningTable_PrV_stats.mat')); % -> dataTable (rename below)
tuningTable = dataTable; clear dataTable;
load(fullfile(DATA_DIR, 'PSTH_naive.mat'));            % -> psth (struct)
fprintf('Done loading.\n');

%% Load Excel metadata
fprintf('Loading Excel metadata...\n');

T_cutting = read_session_sheet(XLSX_PATH, 'cutting_sp', 'cutting_sp');
T_naive   = read_session_sheet(XLSX_PATH, 'naive_sp', 'naive_sp');

% Prefer cutting metadata when the same date/session appears in multiple sheets.
T_sessions = [T_cutting; T_naive];
[~, unique_idx] = unique(string(T_sessions.date) + "_" + string(T_sessions.session), 'stable');
T_sessions = T_sessions(sort(unique_idx), :);

% Read mouse log sheet
opts_mice = spreadsheetImportOptions('NumVariables', 16, 'DataRange', 'A2');
opts_mice.VariableNames = {'mouse_id', 'sex', 'date_of_birth', 'mouse_line', ...
    'experiment', 'notes', 'date_enter', 'age_enter_days', 'age_enter_weeks', ...
    'date_exit', 'age_exit_days', 'age_exit_weeks', 'experiment_days', ...
    'virus_injected', 'appearances', 'extra'};
opts_mice.VariableTypes = repmat({'char'}, 1, 16);
T_mice = readtable(XLSX_PATH, opts_mice, 'Sheet', 'mouse log');
T_mice = T_mice(~cellfun(@isempty, T_mice.mouse_id), :);

% Parse date_of_birth as datetime
dob_parsed = NaT(height(T_mice), 1);
for i = 1:height(T_mice)
    try
        dob_parsed(i) = datetime(T_mice.date_of_birth{i});
    catch
    end
end
T_mice.dob = dob_parsed;

fprintf('Found %d sessions in Excel, %d mice in mouse log.\n', ...
    height(T_sessions), height(T_mice));

%% Process each session
n_sessions = height(sessionTable);
fprintf('Processing %d sessions...\n', n_sessions);

for i = 1:n_sessions
    session_row_name = sessionTable.Properties.RowNames{i};
    fprintf('[%d/%d] %s\n', i, n_sessions, session_row_name);

    % Parse session_row_name: e.g. '20221212_sp_session_2'
    parts = strsplit(session_row_name, '_');
    date_str  = parts{1};             % '20221212'
    sess_num  = str2double(parts{end}); % 2
    date_num  = str2double(date_str);

    %% --- Session data from sessionTable ---
    pass_starts   = sessionTable.pass_starts{i};      % (n_trials, 1) seconds
    wall_distance = sessionTable.wall_distance{i};    % (n_trials, 1) mm
    trial_cond_raw = sessionTable.trial_condition{i}; % (n_trials, 1) cell

    n_trials = length(pass_starts);

    % trial_condition: convert cell of strings/empties to char matrix
    trial_condition = cell(n_trials, 1);
    for t = 1:n_trials
        if iscell(trial_cond_raw)
            tc = trial_cond_raw{t};
            if ischar(tc) && ~isempty(tc)
                trial_condition{t} = tc;
            else
                trial_condition{t} = '';
            end
        elseif ischar(trial_cond_raw)
            trial_condition{t} = trial_cond_raw;
        else
            trial_condition{t} = '';
        end
    end

    %% --- Unit data from unitTable and tuningTable ---
    % Find units belonging to this session in unitTable
    unit_prefix_ut = [session_row_name '_unit_'];  % '20221212_sp_session_2_unit_'
    unit_rows_ut = startsWith(unitTable.Properties.RowNames, unit_prefix_ut);
    unit_ids_ut  = unitTable.Properties.RowNames(unit_rows_ut);
    n_units = sum(unit_rows_ut);

    if n_units == 0
        fprintf('  WARNING: no units found in unitTable for %s, skipping.\n', session_row_name);
        continue
    end

    % Extract spike times (ragged array)
    spike_times_flat  = [];
    spike_times_index = zeros(n_units, 1); % cumulative end index
    trial_include_mat = false(n_units, n_trials); % (n_units x n_trials)
    wall_tuned        = false(n_units, 1);
    unit_nums         = zeros(n_units, 1);

    unit_rows_ut_idx = find(unit_rows_ut);
    for u = 1:n_units
        row_idx = unit_rows_ut_idx(u);
        sp = unitTable.spike_times{row_idx};
        spike_times_flat  = [spike_times_flat; sp(:)]; %#ok<AGROW>
        spike_times_index(u) = length(spike_times_flat);
        trial_include_mat(u,:) = unitTable.trial_include{row_idx}(:)';
        wall_tuned(u)      = unitTable.wall_tuned(row_idx);
        % Extract unit number from row name
        unit_name = unit_ids_ut{u};
        unit_num_str = unit_name(length(unit_prefix_ut)+1:end);
        unit_nums(u) = str2double(unit_num_str);
    end

    % Find matching tuning table rows
    % tuningTable row names: '20221212_sp_session_2_1' (no 'unit_')
    tune_prefix = [session_row_name '_'];
    tune_rows   = startsWith(tuningTable.Properties.RowNames, tune_prefix) & ...
                  ~contains(tuningTable.Properties.RowNames, [tune_prefix 'session']);
    tune_ids    = tuningTable.Properties.RowNames(tune_rows);
    n_units_tune = sum(tune_rows);

    % Initialize tuning arrays
    activated  = false(n_units, 1);
    suppressed = false(n_units, 1);
    wall_resp  = false(n_units, 1);
    map_type   = repmat({'untuned'}, n_units, 1);
    pref_dist  = nan(n_units, 1);
    stats_p_tuned = nan(n_units, 1);
    stats_p_map   = nan(n_units, 1);
    low_firing    = false(n_units, 1);

    % Get distance axis from first tuning row (same for all units in a session)
    tune_rows_idx = find(tune_rows);
    if ~isempty(tune_rows_idx)
        dist_mm_ref = tuningTable.distanceMM{tune_rows_idx(1)};
        n_dists = length(dist_mm_ref);
    else
        dist_mm_ref = nan;
        n_dists = 0;
    end

    fr_mean  = nan(n_units, n_dists);
    fr_sem   = nan(n_units, n_dists);
    zfr_mean = nan(n_units, n_dists);
    zfr_sem  = nan(n_units, n_dists);
    fr_base_mean = nan(n_units, 1);
    fr_base_sem  = nan(n_units, 1);

    tune_rows_all = find(tune_rows);
    for u = 1:n_units
        % Match tuning row by unit number
        target_suffix = num2str(unit_nums(u));
        match_idx = [];
        for ti = 1:length(tune_rows_all)
            rid = tune_ids{ti};
            suffix = rid(length(tune_prefix)+1:end);
            if strcmp(suffix, target_suffix)
                match_idx = tune_rows_all(ti);
                break
            end
        end

        if isempty(match_idx)
            continue
        end

        activated(u)  = tuningTable.activated(match_idx);
        suppressed(u) = tuningTable.suppressed(match_idx);
        wall_resp(u)  = tuningTable.wallResp(match_idx);
        low_firing(u) = tuningTable.low_firing(match_idx);

        % stats_p_tuned: cell containing vector of post-hoc p-values (36×1)
        %   store minimum as a single summary p-value
        spt = tuningTable.stats_p_tuned{match_idx};
        if ~isempty(spt)
            stats_p_tuned(u) = min(spt(:));
        end

        % stats_p_map: cell containing scalar p-value
        spm = tuningTable.stats_p_map{match_idx};
        if ~isempty(spm)
            stats_p_map(u) = spm(1);
        end

        pd = tuningTable.pref_dist(match_idx);
        if ~isnan(pd)
            pref_dist(u) = pd;
        end

        % map: cell of char array (e.g., 'proximity', 'map', 'ambiguous')
        mt = tuningTable.map{match_idx};
        if ~isempty(mt)
            map_type{u} = strtrim(char(mt));
        end

        fmean = tuningTable.fr_mean{match_idx};
        if ~isempty(fmean) && length(fmean) == n_dists
            fr_mean(u,:) = fmean(:)';
        end
        fsem = tuningTable.fr_sem{match_idx};
        if ~isempty(fsem) && length(fsem) == n_dists
            fr_sem(u,:) = fsem(:)';
        end
        zmean = tuningTable.zfr_mean{match_idx};
        if ~isempty(zmean) && length(zmean) == n_dists
            zfr_mean(u,:) = zmean(:)';
        end
        zsem = tuningTable.zfr_sem{match_idx};
        if ~isempty(zsem) && length(zsem) == n_dists
            zfr_sem(u,:) = zsem(:)';
        end

        % fr_base_mean / fr_base_sem: cell containing 9×1 (one per distance)
        %   take mean across distance conditions as a single baseline estimate
        fbm = tuningTable.fr_base_mean{match_idx};
        if ~isempty(fbm)
            fr_base_mean(u) = mean(fbm(:), 'omitnan');
        end
        fbs = tuningTable.fr_base_sem{match_idx};
        if ~isempty(fbs)
            fr_base_sem(u) = mean(fbs(:), 'omitnan');
        end
    end

    %% --- PSTH data ---
    psth_rows = startsWith(psth.dataTable.Properties.RowNames, unit_prefix_ut);
    n_psth = sum(psth_rows);

    time_baseline  = psth.time_baseline(:);  % (n_baseline_bins, 1)
    time_pass      = psth.time_pass(:);      % (n_pass_bins, 1)
    bin_width      = psth.bin_width;
    n_baseline_bins = length(time_baseline);
    n_pass_bins     = length(time_pass);

    % PSTH data: (n_units x n_trials x n_bins)
    fr_baseline_all = nan(n_units, n_trials, n_baseline_bins);
    fr_pass_all     = nan(n_units, n_trials, n_pass_bins);

    psth_rows_idx = find(psth_rows);
    for u = 1:n_units
        % Match psth row to unit
        psth_row_name = [unit_prefix_ut num2str(unit_nums(u))];
        psth_match = strcmp(psth.dataTable.Properties.RowNames, psth_row_name);
        if ~any(psth_match)
            continue
        end
        pidx = find(psth_match, 1);
        fb = psth.dataTable.fr_baseline{pidx};
        fp = psth.dataTable.fr_pass{pidx};
        if ~isempty(fb) && size(fb,1) == n_trials && size(fb,2) == n_baseline_bins
            fr_baseline_all(u,:,:) = fb;
        end
        if ~isempty(fp) && size(fp,1) == n_trials && size(fp,2) == n_pass_bins
            fr_pass_all(u,:,:) = fp;
        end
    end

    %% --- Load trialInfo CSV if available ---
    trialinfo_trial_idx     = int32([]);
    trialinfo_repetition    = int32([]);
    trialinfo_distcond_idx  = int32([]);
    trialinfo_curr_distance = double([]);

    raw_sess_dir = fullfile(RAW_DIR, [date_str '_sp'], ['session_' num2str(sess_num)], 'ephys');
    if exist(raw_sess_dir, 'dir')
        csv_files = dir(fullfile(raw_sess_dir, 'trialInfo_*.csv'));
        if ~isempty(csv_files)
            csv_path = fullfile(raw_sess_dir, csv_files(1).name);
            try
                T_trial = readtable(csv_path);
                trialinfo_trial_idx     = int32(T_trial.trial_idx);
                trialinfo_repetition    = int32(T_trial.repetition_idx);
                trialinfo_distcond_idx  = int32(T_trial.distCondition_idx);
                trialinfo_curr_distance = double(T_trial.curr_distance);
            catch me
                fprintf('  WARNING: could not read trialInfo CSV: %s\n', me.message);
            end
        end
    end

    %% --- Excel metadata lookup ---
    % Find session row in naive_sp by matching date and session number
    sess_match = (T_sessions.date == date_num) & (T_sessions.session == sess_num);
    mouse_id_str     = '';
    sex_str          = 'U';
    dob_str          = '';
    mouse_line_str   = '';
    probe_str        = '';
    electrode_loc_str = '';
    wall_dist_setting_str = '';
    whiskers_intact_str = '';
    tasks_str        = '';
    metadata_source_str = '';
    notes_str        = '';
    rf_mapping_str   = '';
    closest_wall_mm_val = nan;
    electrode_depth_val = nan;

    if any(sess_match)
        sess_xl = T_sessions(find(sess_match,1), :);
        mouse_id_str          = sess_xl.mouse_id{1};
        probe_str             = sess_xl.probe{1};
        electrode_loc_str     = sess_xl.electrode_loc{1};
        wall_dist_setting_str = sess_xl.wall_dist_setting{1};
        whiskers_intact_str   = sess_xl.whiskers_intact{1};
        tasks_str             = sess_xl.tasks_presented{1};
        metadata_source_str   = sess_xl.metadata_source{1};
        notes_str             = sess_xl.notes{1};
        rf_mapping_str        = sess_xl.rf_mapping{1};
        closest_wall_mm_val   = sess_xl.closest_wall_mm;
        electrode_depth_val   = sess_xl.electrode_depth;

        % Look up mouse in mouse log
        mouse_match = strcmp(T_mice.mouse_id, mouse_id_str);
        if any(mouse_match)
            m = T_mice(find(mouse_match,1), :);
            sex_str        = m.sex{1};
            mouse_line_str = m.mouse_line{1};
            if ~isnat(m.dob)
                dob_str = datestr(m.dob, 'yyyy-mm-dd');
            end
        end
    else
        fprintf('  WARNING: no Excel row found for date=%d session=%d\n', date_num, sess_num);
    end

    % Compute age at session in days (ISO 8601: P<N>D)
    age_at_session_str = '';
    if ~isempty(dob_str)
        try
            dob_dt   = datetime(dob_str, 'InputFormat', 'yyyy-MM-dd');
            sess_dt  = datetime(date_str, 'InputFormat', 'yyyyMMdd');
            age_days = days(sess_dt - dob_dt);
            age_at_session_str = sprintf('P%dD', round(age_days));
        catch
        end
    end

    %% --- Build unit_ids string (pipe-delimited) ---
    unit_ids_str = strjoin(unit_ids_ut, '|');

    %% --- Build map_type string (pipe-delimited) ---
    map_type_str = strjoin(map_type, '|');

    %% --- Build trial_condition string (pipe-delimited) ---
    trial_condition_str = strjoin(trial_condition, '|');

    %% --- Save to v7.3 mat file ---
    out_path = fullfile(OUTPUT_DIR, [session_row_name '.mat']);
    save(out_path, ...
        'session_row_name', 'date_str', 'sess_num', 'n_units', 'n_trials', ...
        'pass_starts', 'wall_distance', 'trial_condition_str', ...
        'spike_times_flat', 'spike_times_index', ...
        'trial_include_mat', 'wall_tuned', 'unit_nums', 'unit_ids_str', ...
        'activated', 'suppressed', 'wall_resp', 'map_type_str', 'pref_dist', ...
        'dist_mm_ref', 'n_dists', ...
        'fr_mean', 'fr_sem', 'zfr_mean', 'zfr_sem', ...
        'fr_base_mean', 'fr_base_sem', ...
        'stats_p_tuned', 'stats_p_map', 'low_firing', ...
        'time_baseline', 'time_pass', 'bin_width', ...
        'n_baseline_bins', 'n_pass_bins', ...
        'fr_baseline_all', 'fr_pass_all', ...
        'trialinfo_trial_idx', 'trialinfo_repetition', ...
        'trialinfo_distcond_idx', 'trialinfo_curr_distance', ...
        'mouse_id_str', 'sex_str', 'dob_str', 'mouse_line_str', ...
        'probe_str', 'electrode_loc_str', 'wall_dist_setting_str', ...
        'whiskers_intact_str', 'tasks_str', ...
        'metadata_source_str', 'notes_str', 'rf_mapping_str', ...
        'closest_wall_mm_val', 'electrode_depth_val', ...
        'age_at_session_str', ...
        '-v7.3');

    fprintf('  Saved: %s (%d units, %d trials)\n', out_path, n_units, n_trials);
end

fprintf('\nExport complete. %d sessions processed.\n', n_sessions);

function T = read_session_sheet(xlsx_path, sheet_name, metadata_source)
%READ_SESSION_SHEET Return a normalized session metadata table.
%
% The naive sheet has a group-label row after the header, while cutting_sp
% starts data immediately after the header. Output variable names match the
% fields consumed by the exporter below.

    if strcmp(sheet_name, 'naive_sp')
        opts = spreadsheetImportOptions('NumVariables', 21, 'DataRange', 'A3');
        opts.VariableNames = {'session_id', 'mouse_id', 'date', 'session', ...
            'wall_dist_setting', 'probe', 'electrode_loc', 'electrode_depth', ...
            'monotonic_cells', 'suppressed_cells', 'activates_map_cells', ...
            'electrode_side', 'closest_wall_px', 'closest_wall_mm', ...
            'whisker_side', 'whiskers_intact', 'tasks_presented', ...
            'rf_mapping', 'notes', 'spike_sorting', 'extra'};
        opts.VariableTypes = repmat({'char'}, 1, 21);
        raw = readtable(xlsx_path, opts, 'Sheet', sheet_name);
    else
        opts = spreadsheetImportOptions('NumVariables', 16, 'DataRange', 'A2');
        opts.VariableNames = {'session_id', 'date', 'session', 'mouse_id', ...
            'wall_dist_setting', 'probe', 'electrode_loc', ...
            'closest_wall_px', 'closest_wall_mm', 'whiskers_intact', ...
            'tasks_presented', 'notes', 'rf_mapping', 'spike_sorting', ...
            'extra', 'whisker_tracking'};
        opts.VariableTypes = repmat({'char'}, 1, 16);
        raw = readtable(xlsx_path, opts, 'Sheet', sheet_name);
        raw.electrode_depth = repmat({''}, height(raw), 1);
    end

    keep = ~cellfun(@isempty, raw.mouse_id) & ...
           ~strcmp(raw.mouse_id, 'WT') & ...
           ~contains(raw.mouse_id, 'TelC') & ...
           ~contains(raw.mouse_id, 'GFP');
    raw = raw(keep, :);

    T = table();
    T.metadata_source   = repmat({metadata_source}, height(raw), 1);
    T.session_id        = raw.session_id;
    T.mouse_id          = raw.mouse_id;
    T.date              = cellfun(@str2double, raw.date);
    T.session           = cellfun(@str2double, raw.session);
    T.wall_dist_setting = raw.wall_dist_setting;
    T.probe             = raw.probe;
    T.electrode_loc     = raw.electrode_loc;
    T.electrode_depth   = cellfun(@str2double_or_nan, raw.electrode_depth);
    T.closest_wall_mm   = cellfun(@str2double_or_nan, raw.closest_wall_mm);
    T.whiskers_intact   = raw.whiskers_intact;
    T.tasks_presented   = raw.tasks_presented;
    T.rf_mapping        = raw.rf_mapping;
    T.notes             = raw.notes;
    T.spike_sorting     = raw.spike_sorting;
end

function x = str2double_or_nan(s)
    if isempty(s)
        x = nan;
    else
        x = str2double(s);
        if isnan(x)
            x = nan;
        end
    end
end
