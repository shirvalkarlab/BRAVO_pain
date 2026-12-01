"""Synthetic end-to-end checks of the CSV contract and the participant-bound provider reads."""
import csv
import datetime as dt
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/daily_import"))
import export_bundle as worker
from test_export_bundle_scoring import row, rules


def observation(explicit):
    data = {
        "StartTime": 1762072200, "SamplingRate": 1 / 300, "Duration": 600,
        "ChannelNames": ["HR"], "Data": np.array([[60], [-1]]), "Missing": np.array([[0], [1]]),
        "Metadata": {"DayLabel": "2025-11-02"},
        "Descriptor": {"StateLabels": ["rest", "awake"], "Nested": {"score": 0}},
    }
    if explicit:
        data["Time"] = [1762072200, 1762075800]
    return data


def snapshot():
    return {name: [observation(name == "HeartRate")] for name in worker.STREAM_NAMES}


def read_csv(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream))


def test_legacy_bundle_from_raw_reviews_and_stored_samples(tmp_path, rules):
    project = Mock()
    project.export_records.return_value = [row(), row(2, start="2025-07-03 10:00:00")]
    reviewed, calendar, digests = worker.prepare_reviews(NS(name="Synthetic"), rules, project)
    project.export_records.assert_called_once_with(format_type="json", forms=[worker.scoring.DAILY_INSTRUMENT],
                                                   records=["Synthetic"], event_name="unique", export_survey_fields=True)
    output = tmp_path / "bundle"
    output.mkdir()
    manifest = worker.write_snapshot(output, reviewed, calendar, snapshot(), {"rules": digests}, "Synthetic")
    assert len(manifest["files"]) == 12
    assert json.loads((output / "export_manifest.json").read_text()) == manifest
    assert dt.datetime.fromisoformat(manifest["exported_at_utc"]).utcoffset() == dt.timedelta(0)
    for name, record in manifest["files"].items():
        assert len(read_csv(output / name)) == record["rows"]
        assert hashlib.sha256((output / name).read_bytes()).hexdigest() == record["sha256"]
    assert [r["include_in_analysis"] for r in read_csv(output / "REDCap/synthetic_pain_data.csv")] == ["True", "False"]
    assert (output / "REDCap/synthetic_stim_testing_dates.csv").read_bytes() == calendar
    heart = read_csv(output / "Oura/oura_heart_rate_samples.csv")
    assert [r["HR"] for r in heart] == ["60", "-1"]
    assert heart[1]["HR__missing"] == "1"
    assert [r["timestamp_local"] for r in heart] == ["2025-11-02T01:30:00-07:00", "2025-11-02T01:30:00-08:00"]
    sleep = read_csv(output / "Oura/oura_sleep_samples.csv")
    assert float(sleep[1]["timestamp_epoch_seconds"]) - float(sleep[0]["timestamp_epoch_seconds"]) == 300
    summary, = read_csv(output / "Oura/oura_sleep.csv")
    assert summary["Descriptor.Nested.score"] == "0"
    assert json.loads(summary["Descriptor.StateLabels"]) == ["rest", "awake"]


@pytest.mark.parametrize("payload", [None, [], [{"record_id": "another"}]])
def test_reject_misdirected_or_empty_survey_response(tmp_path, payload):
    project = Mock()
    project.export_records.return_value = payload
    with pytest.raises(ValueError, match="bound participant"):
        worker.prepare_reviews(NS(name="Synthetic"), tmp_path, project)


def test_rule_changes_during_render_refused(tmp_path, rules, monkeypatch):
    project = Mock()
    project.export_records.return_value = [row()]
    real = worker.scoring.canonicalize_rows
    def switch(*args):
        reviewed = real(*args)
        path = rules / worker.scoring.rule_files("Synthetic")["study_stages_path"]
        path.write_bytes(path.read_bytes() + b"\n")
        return reviewed
    monkeypatch.setattr(worker.scoring, "canonicalize_rows", switch)
    with pytest.raises(ValueError, match="changed"):
        worker.prepare_reviews(NS(name="Synthetic"), rules, project)


@pytest.mark.parametrize("case", ["occupied", "symlink", "missing", "unknown_stream", "absent_stream",
                                   "empty_survey", "empty_calendar", "narrow_data", "short_flags", "short_time"])
def test_bundle_cannot_complete_with_invalid_sources(tmp_path, case):
    frame = pd.DataFrame({"a": [1]})
    output = tmp_path / "bundle"
    output.mkdir()
    data = snapshot()
    calendar = b"date\ntoday\n"
    if case == "occupied":
        (output / "existing").touch()
    if case == "symlink":
        alias = tmp_path / "linked"
        alias.symlink_to(output)
        output = alias
    if case == "missing":
        output.rmdir()
    if case == "unknown_stream":
        data["unknown"] = []
    if case == "absent_stream":
        del data["HeartRate"]
    if case == "empty_survey":
        frame = frame.iloc[:0]
    if case == "empty_calendar":
        calendar = b""
    if case == "narrow_data":
        data["HeartRate"][0]["ChannelNames"].append("extra")
    if case == "short_flags":
        data["HeartRate"][0]["Missing"] = []
    if case == "short_time":
        data["HeartRate"][0]["Time"] = [0]
    with pytest.raises(ValueError):
        worker.write_snapshot(output, frame, calendar, data, {}, "Synthetic")
    assert not (output / "export_manifest.json").exists()


@pytest.fixture
def adapter(monkeypatch):
    runtime = "a" * 40
    monkeypatch.setenv("BRAVO_BUILD_REVISION", runtime)
    config = dict(runtime_revision=runtime, database_name="synthetic", database_user="svc",
                  target_participant_uid="1", source_participant_uid="2",
                  target_institute_uid="org", participant_name="Synthetic")
    person = NS(name="Synthetic")
    data = snapshot()
    source = NS(pointer="synthetic", hashed="hmac", metadata={"ManagedOuraContentSHA256": "test-digest",
                "ManagedOura": {"counts": {name: len(value) for name, value in data.items()}}})
    model = NS(Participant=NS(objects=Mock()), SourceFile=NS(objects=Mock()))
    model.Participant.objects.get.return_value = person
    model.SourceFile.objects.get.return_value = source
    db = Mock()
    db.loadSourceFile.return_value = data
    bravo = Mock()
    bravo._load_pt_config.return_value = {"pt": person.name}
    redcap = Mock()
    redcap.get_redcap_credentials.return_value = ["synthetic", "test"]
    managed = Mock()
    managed.content_digest.return_value = "test-digest"
    monkeypatch.setitem(sys.modules, "django", NS(setup=Mock()))
    monkeypatch.setitem(sys.modules, "django.conf", NS(settings=NS(DATABASES={"default": {"NAME": "synthetic", "USER": "svc"}})))
    monkeypatch.setitem(sys.modules, "Server", NS(models=model))
    monkeypatch.setitem(sys.modules, "modules", NS(Database=db))
    monkeypatch.setitem(sys.modules, "modules.Biomarkers", NS(bravo_service=bravo))
    monkeypatch.setitem(sys.modules, "modules.Biomarkers.routines", NS(redcap_client=redcap))
    monkeypatch.setitem(sys.modules, "modules.OURA", NS(ManagedToken=managed))
    return NS(config=config, person=person, source=source, models=model, db=db, redcap=redcap, bravo=bravo)


def test_bound_adapter_verifies_owned_managed_snapshot_and_exact_participant(adapter, rules, tmp_path):
    s = adapter
    s.redcap._project.return_value.export_records.return_value = [row(record_id="Synthetic")]
    output = tmp_path / "output"
    output.mkdir()
    manifest = worker.export(s.config, rules, output)
    s.models.Participant.objects.get.assert_called_once_with(uid="1", institute_id="org", name="Synthetic")
    s.models.SourceFile.objects.get.assert_called_once_with(owner=s.person, type="OuraRingAPISource")
    s.db.loadSourceFile.assert_called_once_with(s.source.pointer, s.source.hashed)
    assert manifest["source"]["oura_snapshot_sha256"] == "test-digest"


@pytest.mark.parametrize("case", ["database", "user", "revision", "same_target", "target_name",
                                  "mapping", "oura_digest", "oura_count"])
def test_wrong_runtime_and_source_receipts_fail_before_provider_access(adapter, rules, tmp_path, case):
    s = adapter
    if case == "database":
        s.config["database_name"] = "other"
    if case == "user":
        s.config["database_user"] = "other"
    if case == "revision":
        s.config["runtime_revision"] = "other"
    if case == "same_target":
        s.config["source_participant_uid"] = s.config["target_participant_uid"]
    if case == "target_name":
        s.person.name = "other"
    if case == "mapping":
        s.bravo._load_pt_config.return_value = None
    if case == "oura_digest":
        del s.source.metadata["ManagedOuraContentSHA256"]
    if case == "oura_count":
        s.source.metadata["ManagedOura"]["counts"]["Sleep"] = 0
    with pytest.raises(ValueError):
        worker.export(s.config, rules, tmp_path)
    s.redcap._project.assert_not_called()


@pytest.mark.parametrize("record_id", [None, "A/B", "../name", "part name", "Å"])
def test_private_participant_label_stays_in_bound_folder(record_id):
    with pytest.raises(ValueError, match="participant name"):
        worker.scoring.prefix_for(record_id)


@pytest.mark.parametrize("nested", [True, False])
def test_command_accepts_staged_target_config_and_private_paths(tmp_path, monkeypatch, nested):
    config = {"target_participant_uid": "synthetic"}
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"target_config": config} if nested else config))
    monkeypatch.setattr(sys, "argv", ["export_bundle.py", "--config", str(path), "--rules", "rules", "--output", "output"])
    mask = Mock()
    monkeypatch.setattr(worker.os, "umask", mask)
    export = Mock()
    monkeypatch.setattr(worker, "export", export)
    worker.main()
    export.assert_called_once_with(config, "rules", "output")
    mask.assert_called_once_with(0o077)
