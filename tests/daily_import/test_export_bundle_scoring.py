"""Synthetic regressions inherited from the reviewed daily-survey exporter."""
import copy
import csv
from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/daily_import"))
import export_bundle_scoring as daily


def canonicalize(rows, rules):
    return daily.canonicalize_rows(rows, rules, "Synthetic")


def write_csv(path, fields, rows=()):
    with path.open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    return path


@pytest.fixture
def rules(tmp_path):
    definitions = {
        'synthetic_study_stages.csv': (['stage', 'start_date', 'end_date'], [dict(stage='stage_1', start_date='2025-07-01', end_date='2025-07-31'), dict(stage='stage_2', start_date='2025-08-01', end_date='')]),
        'synthetic_stim_testing_dates.csv': (['date', 'stage', 'event_type', 'other_notes', 'location'], [dict(date='2025-07-03', stage='stage_1', event_type='testing', other_notes='', location='lab'), dict(date='2025-07-04', stage='screening', event_type='visit', other_notes='', location='lab')]),
        'synthetic_stage1_daily_timestamp_corrections.csv': (['repeat_instance', 'entered_survey_start', 'corrected_survey_start', 'correction_reason'], []),
        'synthetic_stage1_daily_survey_value_corrections.csv': (['repeat_instance', 'survey_start', 'canonical_column', 'entered_value', 'corrected_value', 'correction_reason'], []),
        'synthetic_stage1_daily_survey_exclusions.csv': (['repeat_instance', 'survey_start', 'exclusion_reason'], []),
    }
    for name, (fields, rows) in definitions.items():
        write_csv(tmp_path / name, fields, rows)
    return tmp_path


def row(instance=1, start='2025-07-02 12:00:00', **changes):
    result = dict.fromkeys(daily.DAILY_COLUMNS, '')
    result.update(record_id='Synthetic', redcap_event_name='daily_arm_1', redcap_repeat_instrument=daily.DAILY_INSTRUMENT,
                  redcap_repeat_instance=str(instance), date_time_s1_daily=start, pain_nrs_s1_daily='0', pain_vas_s1_daily='0')
    result[daily.SURVEY_END_COLUMN] = str(pd.Timestamp(start) + pd.Timedelta(minutes=5)) if start else ''
    result[daily.SURVEY_COMPLETE_COLUMN] = '2'
    result.update(changes)
    return result


def replace_rule(rules, suffix, rows):
    path = rules / ('synthetic_stage1_daily_' + suffix + '.csv')
    fields = next(csv.reader(path.open()))
    write_csv(path, fields, rows)


def test_daily_source_selection_scores_missing_and_zero(rules):
    complete = row(1, **{name + '_s1_daily': '3' for name in daily.STANDARD_MPQ + daily.EXTRA_MPQ}, mpq_s1_daily='54')
    partial = row(2, throbbing_s1_daily='1', pain_nrs_s1_daily='7', pain_vas_s1_daily='0')
    missing = row(3, pain_nrs_s1_daily='6', pain_vas_s1_daily='0')
    root = row(4, redcap_repeat_instrument='', pain_nrs_s1_daily='10', pain_vas_s1_daily='100')
    other = row(5, record_id='OTHER')
    ignored = dict.fromkeys(daily.DAILY_COLUMNS, '')
    ignored['record_id'] = 'Synthetic'
    original = copy.deepcopy([complete, partial, missing, root, other, ignored])
    result = canonicalize(original, rules).set_index('repeat_instance')
    assert len(result) == 4 and result.attrs['ignored_non_survey_rows'] == 1
    assert result.loc[1, ['mpq_sens', 'mpq_aff', 'mpq_standard_0_45', 'mpq_redcap_expanded_0_54']].tolist() == [33, 12, 45, 54]
    assert result.loc[2, 'mpq_standard_0_45'] == 1 and result.loc[2, 'mpq_shooting'] == 0
    assert pd.isna(result.loc[2, 'vas_intensity']) and result.loc[2, 'vas_default_zero_suspect']
    assert result.loc[3, 'vas_intensity'] == 0 and result.loc[3, 'mpq_block_missing']
    assert pd.isna(result.loc[3, 'mpq_standard_0_45'])
    assert result.loc[4, 'nrs_intensity'] == 10 and result.loc[4, 'vas_intensity'] == 100
    assert result.loc[1, 'source_event'] == 'daily_arm_1'
    assert result.loc[1, 'source_instrument'] == daily.DAILY_INSTRUMENT
    assert original == [complete, partial, missing, root, other, ignored]


def test_daily_date_stages_and_exclusion_reasons(rules):
    samples = [row(1, '2025-07-03 12:00:00'), row(2, '2025-07-04 12:00:00'), row(3, '2025-08-01 12:00:00'), row(4, '2025-06-30 12:00:00'), row(5, ''), row(6)]
    samples[-1][daily.SURVEY_COMPLETE_COLUMN] = '1'
    replace_rule(rules, 'survey_exclusions', [dict(repeat_instance=1, survey_start='2025-07-03 12:00:00', exclusion_reason='reviewed synthetic exclusion')])
    result = canonicalize(samples, rules).set_index('repeat_instance')
    assert result.loc[1, 'exclusion_reason'] == 'reviewed synthetic exclusion; intentional stimulation-testing day'
    assert result.loc[2, 'include_in_analysis'] and result.loc[3, 'study_stage'] == 'stage_2'
    assert result.loc[4, 'exclusion_reason'] == 'outside Stage 1-3'
    assert result.loc[5, 'exclusion_reason'] == 'missing survey start; outside Stage 1-3'
    assert result.loc[6, 'exclusion_reason'] == 'survey incomplete'


def test_reviewed_corrections_require_identity_and_recompute(rules):
    replace_rule(rules, 'timestamp_corrections', [dict(repeat_instance=1, entered_survey_start='2025-07-02 12:00:00', corrected_survey_start='2025-08-02 13:00:00', correction_reason='synthetic reference')])
    replace_rule(rules, 'survey_value_corrections', [dict(repeat_instance=1, survey_start='2025-08-02 13:00:00', canonical_column='mpq_throbbing', entered_value=3, corrected_value=0, correction_reason='synthetic review')])
    result = canonicalize([row(throbbing_s1_daily='3', mpq_s1_daily='3')], rules).iloc[0]
    assert result.survey_start == pd.Timestamp('2025-08-02 13:00:00')
    assert pd.isna(result.survey_end) and pd.isna(result.survey_duration_min)
    assert result.timestamp_source == 'qualtrics_correction' and result.study_stage == 'stage_2'
    assert result.mpq_sens == result.mpq_standard_0_45 == result.mpq_redcap_expanded_0_54 == 0
    assert result.repeat_instance == 1 and result.source_event == 'daily_arm_1'


@pytest.mark.parametrize('field,value,message', [
    ('pain_nrs_s1_daily', '-1', 'outside 0-10'), ('pain_nrs_s1_daily', '11', 'outside 0-10'),
    ('pain_vas_s1_daily', '101', 'outside 0-100'), ('left_leg_vas_s1_daily', '-1', 'outside 0-100'),
    ('back_vas_s1_daily', '101', 'outside 0-100'), ('relief_vas_s1_daily', '-1', 'outside 0-100'),
    ('mood_vas_s1_daily', '101', 'outside 0-100'), (daily.SURVEY_COMPLETE_COLUMN, '3', 'unexpected status'),
    ('throbbing_s1_daily', '0', 'standard MPQ'), ('firey_s1_daily', '4', 'extra MPQ'),
    (daily.SURVEY_END_COLUMN, '2025-07-02 11:59:00', 'ending before'),
])
def test_daily_invalid_scores_fail_before_publication(rules, field, value, message):
    with pytest.raises(ValueError, match=message):
        canonicalize([row(**{field: value})], rules)


def test_expanded_total_must_match(rules):
    with pytest.raises(ValueError, match='do not match'):
        canonicalize([row(throbbing_s1_daily='3', mpq_s1_daily='2')], rules)


@pytest.mark.parametrize('case,message', [('unexpected', 'unexpected REDCap instruments'), ('none', 'No stage_1'), ('duplicate', 'identity is not unique'), ('columns', 'missing daily survey columns'), ('rules', 'Required reviewed')])
def test_daily_export_contract_rejects_ambiguous_inputs(rules, case, message):
    samples = [row()]
    if case == 'unexpected': samples[0]['redcap_repeat_instrument'] = 'another_form'
    if case == 'none': samples[0]['record_id'] = 'OTHER'
    if case == 'duplicate': samples.append(row())
    if case == 'columns': del samples[0]['mood_vas_s1_daily']
    if case == 'rules': (rules / 'synthetic_study_stages.csv').unlink()
    with pytest.raises(ValueError, match=message): canonicalize(samples, rules)


@pytest.mark.parametrize('suffix,entry,message', [
    ('timestamp_corrections', dict(repeat_instance=99, entered_survey_start='2025-07-02 12:00:00', corrected_survey_start='2025-07-02 13:00:00', correction_reason='test'), 'exactly one survey for timestamp'),
    ('survey_exclusions', dict(repeat_instance=99, survey_start='2025-07-02 12:00:00', exclusion_reason='test'), 'exactly one survey for reviewed exclusion'),
    ('survey_value_corrections', dict(repeat_instance=99, survey_start='2025-07-02 12:00:00', canonical_column='mpq_throbbing', entered_value=3, corrected_value=0, correction_reason='test'), 'exactly one survey for value'),
    ('survey_value_corrections', dict(repeat_instance=1, survey_start='2025-07-02 12:00:00', canonical_column='nrs_intensity', entered_value=3, corrected_value=0, correction_reason='test'), 'not supported'),
    ('survey_value_corrections', dict(repeat_instance=1, survey_start='2025-07-02 12:00:00', canonical_column='mpq_throbbing', entered_value=3, corrected_value=4, correction_reason='test'), 'outside 0-3'),
    ('survey_value_corrections', dict(repeat_instance=1, survey_start='2025-07-02 12:00:00', canonical_column='mpq_throbbing', entered_value=2, corrected_value=0, correction_reason='test'), 'expected mpq_throbbing'),
])
def test_correction_identity_and_value_guards(rules, suffix, entry, message):
    replace_rule(rules, suffix, [entry])
    with pytest.raises(ValueError, match=message): canonicalize([row(throbbing_s1_daily='3')], rules)


@pytest.mark.parametrize('suffix', ['timestamp_corrections', 'survey_value_corrections', 'survey_exclusions'])
def test_rule_missing_columns_and_duplicates(rules, suffix):
    path = rules / ('synthetic_stage1_daily_' + suffix + '.csv')
    fields = next(csv.reader(path.open()))
    write_csv(path, ['wrong'])
    with pytest.raises(ValueError, match='missing columns'): canonicalize([row()], rules)
    entry = dict.fromkeys(fields, 'test')
    write_csv(path, fields, [entry, entry])
    with pytest.raises(ValueError, match='duplicate'): canonicalize([row()], rules)


def test_stage_and_calendar_validation_and_optional_low_level_paths(rules):
    paths = dict(study_stages_path=rules / 'synthetic_study_stages.csv', testing_dates_path=rules / 'synthetic_stim_testing_dates.csv', corrections_path=rules / 'absent', exclusions_path=rules / 'absent')
    frame = pd.DataFrame([row()]).replace('', pd.NA)
    assert daily._canonicalize_daily_surveys(frame, **paths).iloc[0].survey_duration_min == 5
    write_csv(paths['study_stages_path'], ['stage'])
    with pytest.raises(ValueError, match='Study-stage table'): daily._load_study_stages(paths['study_stages_path'])
    write_csv(paths['testing_dates_path'], ['date'])
    with pytest.raises(ValueError, match='Stim-testing calendar is missing'): daily._load_testing_dates(paths['testing_dates_path'])
    fields = ['date', 'stage', 'event_type', 'other_notes', 'location']
    item = dict(zip(fields, ['2025-07-01', 'stage_1', '', '', '']))
    write_csv(paths['testing_dates_path'], fields, [item, item])
    with pytest.raises(ValueError, match='duplicate dates'): daily._load_testing_dates(paths['testing_dates_path'])
