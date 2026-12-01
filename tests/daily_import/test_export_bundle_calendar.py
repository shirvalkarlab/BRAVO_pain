"""Bound workbook, reviewed context, survey and CSV consistency for supplemental testing days."""
import csv
import json
from datetime import date, time, timedelta
import hashlib
import io
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock

import openpyxl
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "BRAVO"))
sys.path.insert(0, str(ROOT / "scripts/daily_import"))
from modules.StimOptimizer import clinic_pain
import export_bundle as worker
import export_bundle_calendar as calendar
from test_export_bundle import adapter
from test_export_bundle_scoring import row, rules

DAY = date(2025, 7, 8)
CUTOFF = DAY - timedelta(days=1)
TODAY = DAY + timedelta(days=30)
HEADER = ["Group", "Contacts", "Amp (mA)", "Rate (Hz)", "PW (µs)", "Timestamp", "Overall", "Side Effect"]
BASE = b"date,stage,event_type,other_notes,location\r\n2025-07-07,stage_1,type,old,home"
STAGES = b"stage,start_date,end_date\nstage_1,2025-01-01,\n"
SOURCE_UID = "2" * 32


def book(folder, *, day=DAY, cells=(), head=DAY, title="Stim Testing", suffix=""):
    path = folder / ("Synthetic In-Clinic " + day.strftime("%m_%d_%y") + suffix + ".xlsx")
    wb = openpyxl.Workbook()
    sheet = wb.active
    sheet.title = title
    if head:
        sheet["A2"] = head
    for c,value in enumerate(HEADER,1):
        sheet.cell(11,c,value)
    for r,values in enumerate(cells,12):
        for c,value in enumerate(values,1):
            if value is not None:sheet.cell(r,c,value)
    wb.save(path)
    wb.close()
    table = clinic_pain.parse_workbook(path,keep_unrated=True)
    return table.to_dict("records"), path


def values(amp, when, pain, side=None):
    return ["A","1-2+",amp,55,80,when,pain,side]


def sources(rows, folder, policy=None):
    return calendar.confirmed_sessions(rows,clinic_pain,folder,policy,CUTOFF,TODAY)


def test_actual_native_rows_require_testing_setting_and_measured_response(tmp_path):
    rows,path = book(tmp_path,cells=[
        values(None,time(10),7),                     # measured pre-stimulation baseline
        values("Adapting (0 to 2.0 & 0 to 3.0)",time(11),3),
        values(0,time(12),0),                         # measured OFF, true zero retained
        values(1.2,None,4),                           # observed setting/rating without a clock
        values(1.5,time(15),None),                    # unfilled planned outcome
        values(1.9,None,None),                        # planned ladder
        values(2.1,time(16),"=4"),                    # calculated, no direct response
        values(2.3,time(17),None,1),                  # direct side-effect observation
    ])
    ev=sources(rows,tmp_path)[DAY]
    assert len(ev)==1 and ev[0]["sha256"]==hashlib.sha256(path.read_bytes()).hexdigest()
    assert ev[0]["rows"] == [13,14,15,19]
    assert ev[0]["date_basis"] == "worksheet_header_and_accepted_title"
    assert ev[0]["date_header_cells"] == ["A2"]


def test_direct_score_when_no_typed_date_uses_committed_visit_date(tmp_path):
    rows,_=book(tmp_path,head=None,cells=[values(0.6,None,2)])
    assert sources(rows,tmp_path)[DAY][0]["date_basis"] == "accepted_workbook_title"


def test_plan_only_ignores_prospective_workbook_even_when_timestamped(tmp_path):
    rows,_=book(tmp_path,cells=[values(1,time(12),None),values(2,None,None)])
    assert rows
    assert sources(rows,tmp_path)=={}
    rows,_=book(tmp_path,cells=[values(None,time(12),3)],suffix="b")
    assert sources(rows,tmp_path)=={}


def test_operator_evidence_unions_worksheet_days_preserving_distinct_reviewed_provenance(tmp_path):
    rows,_=book(tmp_path,cells=[values(1,time(12),4)])
    filed=DAY + timedelta(days=2)
    refs=[{"date":filed.isoformat(),"source_kind":"slack_stimulation_summary","evidence_sha256":"a"*64},
          {"date":DAY.isoformat(),"source_kind":"clinic_sheet","evidence_sha256":"c"*64},
          {"date":(TODAY+timedelta(days=1)).isoformat(),"source_kind":"clinic_sheet","evidence_sha256":"d"*64}]
    policy={"documented_sessions":[*refs,refs[0]],"last_stimulation_date":CUTOFF.isoformat(),"evidence_sha256":"f"*64}
    evidence=sources(rows,tmp_path,policy)
    assert set(evidence)=={DAY,filed}
    assert [e["kind"] for e in evidence[DAY]]==["clinic_sheet","clinic_sheet"]
    assert len(evidence[filed])==1
    # A reviewed report can confirm a session even when the clinic sheets do not include that day.
    assert sources([],tmp_path,policy)[filed][0]["sha256"]=="a"*64


@pytest.mark.parametrize("case", ["stale","future","past","missing_sheet","source_change","conflicting_header",
                                  "invalid_row","invalid_name","symlink","bad_adaptive"])
def test_input_validation_and_date_bounds(tmp_path,case):
    head=DAY+timedelta(days=1) if case=="conflicting_header" else DAY
    rows,path=book(tmp_path,head=head,cells=[values(1,time(12),4)])
    if case=="stale":
        changed=path.read_bytes()+b"wrong";path.write_bytes(changed)
    if case=="future":rows[0]["visit_date_ts"]=pd.Timestamp(TODAY+timedelta(days=1))
    if case=="past":rows[0]["visit_date_ts"]=pd.Timestamp(CUTOFF)
    if case=="source_change":rows[0]["sha256"]="9"*64
    if case=="invalid_row":rows[0]["row_index"]=0
    if case=="invalid_name":rows[0]["file"]="../outside.xlsx"
    if case=="symlink":
        elsewhere=tmp_path/"other.xlsx";path.rename(elsewhere);path.symlink_to(elsewhere)
    if case=="missing_sheet":
        _,path=book(tmp_path,cells=[values(1,time(12),4)],title="Template",suffix="b")
        rows[0].update(file=path.name,sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    if case=="bad_adaptive":
        rows[0].update(amp_mA_Left=None,amp_mA_Right=None,t_local=pd.NaT)
        # No affirmative range cell; a raw numeric inconsistency is not an adaptive range.
    if case in {"past","future","bad_adaptive"}:
        assert sources(rows,tmp_path)=={}
    else:
        with pytest.raises(ValueError):sources(rows,tmp_path)


def test_merge_rebuilds_from_current_sources_preserves_raw_authored_rows_and_stage():
    e={DAY:[{"sha256":"x"}], CUTOFF:[], TODAY+timedelta(days=1):[{}]}
    merged,proof=calendar.merge_calendar(BASE,STAGES,e,CUTOFF,TODAY)
    assert merged.startswith(BASE+b"\r\n")
    all_rows=calendar.calendar_rows(merged)
    assert len(all_rows)==2 and all_rows[CUTOFF]==calendar.calendar_rows(BASE)[CUTOFF]
    assert all_rows[DAY]=={"date":DAY.isoformat(),"stage":"stage_1","event_type":"","other_notes":calendar.NOTE,"location":""}
    assert proof=={DAY.isoformat():[{"sha256":"x"}]}
    assert calendar.merge_calendar(BASE,STAGES,{},CUTOFF,TODAY)[0]==BASE
    # When an authored entry later covers the same day, it wins without duplication.
    curated=BASE+b'\r\n2025-07-08,stage_1,documented,curated,clinic\r\n'
    assert calendar.merge_calendar(curated,STAGES,e,CUTOFF,TODAY)[0]==curated


@pytest.mark.parametrize("base,table", [
    (b"date,stage\n",STAGES), (BASE+b"\r\n2025-07-07,stage_1,x,x,x\n",STAGES),
    (BASE.replace(b"2025-07-07",b"20250707"),STAGES), (BASE.replace(b",old,home",b",old"),STAGES),
    (BASE.split(b"\r\n")[0]+b"\r\n",STAGES), (BASE,STAGES+STAGES.split(b"\n")[1]+b"\n"),
    (BASE,b"stage,start_date,end_date\nstage_0,2025-01-01,\n"),(BASE,b"stage,start_date,end_date\nstage_1,2025-01-01,2025-07-07\n")])
def test_invalid_schema_or_nonunique_stage_refused(base,table):
    with pytest.raises(ValueError):calendar.merge_calendar(base,table,{DAY:[{}]},CUTOFF,TODAY)


@pytest.fixture
def bound(tmp_path,monkeypatch):
    temp=tmp_path/"tmp-workbooks";temp.mkdir()
    rows,wb=book(temp,cells=[values(1,time(12),2)])
    data=wb.read_bytes()
    files=[dict(file=wb.name,bytes=len(data),sha256=calendar.digest(data))]
    man={"format":1,"source_participant_uid":SOURCE_UID,"count":1,"total_bytes":len(data),"files":files}
    raw=calendar.snapshot_store.encoded(man)
    folder=tmp_path/calendar.digest(raw)/"workbooks"
    folder.parent.mkdir()
    temp.rename(folder)
    (folder.parent/"clinic.manifest").write_bytes(raw)
    (folder.parent/"COMPLETE").write_text(calendar.digest(raw)+"\n")
    person=NS(uid="person",name="Synthetic")
    stamp={"signature_key":"f"*40}
    receipt={"manifest_sha256":folder.parent.name,"source_participant_uid":SOURCE_UID}
    snapshot=Mock(return_value=({"status":"stored_snapshot"},{"stamp":stamp,"receipt":receipt}))
    payload={"steps":pd.DataFrame(rows),"manifest":pd.DataFrame([{"file":rows[0]["file"]}]),"folder":str(folder)}
    store=Mock();store.load_newest.return_value=(payload,stamp)
    monkeypatch.setattr(clinic_pain,"_cache_store",store)
    presentation=Mock();presentation.read_context.return_value={"revision":"test"}
    presentation.home_continuity_policy.return_value=None
    monkeypatch.setitem(sys.modules,"Server.APIs.AdityaPresentation",NS(_clinic_snapshot=snapshot))
    import modules
    monkeypatch.setattr(modules,"AdityaPresentation",presentation,raising=False)
    return NS(**locals())


def test_optionally_supplemented_full_bundle_uses_same_bytes_for_survey_qc(tmp_path,rules,adapter,bound):
    s=adapter
    s.person.uid=bound.person.uid
    s.config["source_participant_uid"]=SOURCE_UID
    s.redcap._project.return_value.export_records.return_value=[row(record_id="Synthetic",start="2025-07-08 16:00:00"),
                                                              row(2,record_id="Synthetic",start="2025-07-09 16:00:00")]
    output=tmp_path/"out";output.mkdir()
    s.config.update(testing_calendar={"after":CUTOFF.isoformat()},clinic={"snapshots":str(tmp_path)})
    manifest=worker.export(s.config,rules,output)
    cal=output/"REDCap/synthetic_stim_testing_dates.csv"
    with (output/"REDCap/synthetic_pain_data.csv").open() as f:
        scores=list(csv.DictReader(f))
    assert [(r["include_in_analysis"],r["stim_testing_date"]) for r in scores]==[("False","True"),("True","False")]
    assert scores[0]["exclusion_reason"]=="intentional stimulation-testing day" and scores[1]["exclusion_reason"]==""
    assert manifest["source"]["testing_calendar"]["merged_sha256"]==hashlib.sha256(cal.read_bytes()).hexdigest()
    assert DAY in calendar.calendar_rows(cal.read_bytes())
    assert all(r["nrs_intensity"]=="0" for r in scores)


@pytest.mark.parametrize("case", ["status","missing","stamp_changed","wrong_dir","no_context"])
def test_unavailable_live_inputs_cannot_shrink_accepted_output(tmp_path,bound,case):
    s=bound
    if case=="status":s.snapshot.return_value=({"status":"unavailable"},None)
    if case=="missing":s.store.load_newest.return_value=(None,s.stamp)
    if case=="stamp_changed":s.store.load_newest.return_value=(s.payload,{"signature_key":"0"*40})
    if case=="wrong_dir":s.payload["folder"]=str(tmp_path/"other")
    if case=="no_context":s.presentation.read_context.return_value={}
    with pytest.raises(ValueError):calendar.verified_inputs(s.person,tmp_path,SOURCE_UID)


def test_rule_replacement_during_supplement_is_rejected(tmp_path,rules):
    names=worker.scoring.rule_files("Synthetic")
    project=Mock()
    project.export_records.return_value=[row()]
    calendar_file=rules/names["testing_dates_path"]
    with pytest.raises(ValueError,match="source changed"):
        worker.prepare_reviews(NS(name="Synthetic"),rules,project,
                               (calendar_file.read_bytes(),{"base_sha256":"wrong","stages_sha256":"wrong"}))


@pytest.mark.parametrize("term",["adaptive TBD group 2", "adaptive planned next visit 1-2 mA",
                                 "no adaptive 0 to 2", "adaptive", "3/5", "2.5", "", None])
def test_text_or_single_number_cannot_confirm_an_adaptive_setting(term):
    assert not calendar.adaptive_setting(term)


@pytest.mark.parametrize("term",["Adapting (0 to2.0 & 0 to 3.0)", "adaptive (2.0/3.0)", "L 0-1.5 / R 0-2.5"])
def test_explicit_adaptive_bilateral_or_range_is_a_setting_without_imputing_scalar(term):
    assert calendar.adaptive_setting(term)


@pytest.mark.parametrize("case",["hash","complete","missing_workbook","unexpected_workbook","source_uid","raw_rows","raw_manifest"])
def test_immutable_clinic_input_and_reconstruction_are_bound(tmp_path,bound,case):
    s=bound
    if case=="hash":(s.folder.parent/"clinic.manifest").write_bytes(s.raw+b" ")
    if case=="complete":(s.folder.parent/"COMPLETE").write_text("wrong")
    if case=="missing_workbook":next(s.folder.glob("*.xlsx")).unlink()
    if case=="unexpected_workbook":(s.folder/"extra.xlsx").touch()
    if case=="source_uid":s.receipt["source_participant_uid"]="wrong"
    if case=="raw_rows":s.payload["steps"].loc[0,"sha256"]="b"*64
    if case=="raw_manifest":s.payload["manifest"].loc[0,"file"]="another"
    with pytest.raises(ValueError):calendar.verified_inputs(s.person,tmp_path,SOURCE_UID)


@pytest.mark.parametrize("notes_score,expected",[(4,True),("=2+2",False),(None,False)])
def test_notes_worksheet_must_have_a_real_rating_matched_to_the_same_test_step(tmp_path,notes_score,expected):
    rows,path=book(tmp_path,cells=[values(1,time(12),None),values(2,time(14),None)])
    wb=openpyxl.load_workbook(path)
    ws=wb.create_sheet("Notes")
    ws.append(["Time","Overall"])
    ws.append([time(12),notes_score])
    ws.append([time(14),8])
    wb.save(path);wb.close()
    raw=path.read_bytes()
    for row_ in rows:
        row_.update(rating_source="notes_tab",overall=4,sha256=calendar.digest(raw))
    evidence=sources(rows,tmp_path)
    if expected:
        assert evidence[DAY][0]["rows"]==[12]
    else:
        assert not evidence


def test_package_module_and_cli_error_never_expose_private_paths(tmp_path,monkeypatch,capsys):
    import runpy
    sys.path.insert(0,str(ROOT))
    monkeypatch.setattr(sys,"argv",["export_bundle","--config",str(tmp_path/"private"),"--rules","r","--output","o"])
    monkeypatch.setattr(worker.os,"umask",lambda value:0o077)
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("scripts.daily_import.export_bundle",run_name="__main__")
    assert str(exc.value)=="Provider CSV export failed (FileNotFoundError)"
