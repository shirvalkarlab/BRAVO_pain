"""Supplement a reviewed testing calendar with participant-bound evidence of completed sessions."""
import csv
from datetime import date, datetime
import hashlib
import io
import json
import math
from pathlib import Path
import re
from zoneinfo import ZoneInfo

import pandas as pd
from openpyxl import load_workbook

if __package__:
    from . import clinic as snapshot_store
else:
    import clinic as snapshot_store

FIELDS = ["date", "stage", "event_type", "other_notes", "location"]
NOTE = "Documented testing session; see export manifest for evidence."
STAGES = {"stage_1", "stage_2", "stage_3"}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def checked_date(value):
    result = date.fromisoformat(value)
    if result.isoformat() != value:
        raise ValueError("Calendar day must be in ISO date format")
    return result


def calendar_rows(raw):
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
    if reader.fieldnames != FIELDS:
        raise ValueError("Unexpected testing calendar schema")
    rows = {}
    for row in reader:
        day = checked_date(row["date"])
        if day in rows or None in row or None in row.values():
            raise ValueError("Invalid or duplicate testing calendar row")
        rows[day] = row
    return rows


def merge_calendar(base, stage_table, evidence, cutoff, today):
    """Recalculate post-cutoff additions from complete current evidence; retain authored rows byte-for-byte."""
    reviewed = calendar_rows(base)
    if not reviewed:
        raise ValueError("Reviewed calendar must contain records")
    confirmed = {day: sources for day, sources in evidence.items() if cutoff < day <= today and sources}
    stages = list(csv.DictReader(io.StringIO(stage_table.decode("utf-8-sig"))))
    added = sorted(set(confirmed) - set(reviewed))
    line_end = "\r\n" if b"\r\n" in base else "\n"
    suffix = io.StringIO(newline="")
    writer = csv.DictWriter(suffix, fieldnames=FIELDS, lineterminator=line_end)
    for day in added:
        matches = [row["stage"] for row in stages if checked_date(row["start_date"]) <= day
                   and (not row["end_date"] or day <= checked_date(row["end_date"]))]
        if len(matches) != 1 or matches[0] not in STAGES:
            raise ValueError("A confirmed testing day lacks a unique reviewed study stage")
        new = dict(date=day.isoformat(), stage=matches[0], event_type="", other_notes=NOTE, location="")
        writer.writerow(new)
    if added and not base.endswith((b"\n", b"\r")):
        base += line_end.encode()
    return base + suffix.getvalue().encode(), {
        day.isoformat(): confirmed[day] for day in sorted(confirmed)
    }


def measured(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


# The native importer intentionally leaves an adaptive range's scalar amplitude missing.
# Recognize an explicitly written range, never approximate an actual delivered current.
NUMBER = r"(?:\d+(?:\.\d+)?|\.\d+)"
RANGE = re.compile(rf"{NUMBER}\s*(?:mA\s*)?(?:[-–—]|to)\s*{NUMBER}", re.I)
ADAPTIVE_PAIR = re.compile(rf"{NUMBER}\s*/\s*{NUMBER}")


def adaptive_setting(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:adapting|adaptive|left|right|mA|to|[LR]|[0-9.,()&/—–: +\-])+", value.strip(), re.I
    ):
        return False
    return bool(RANGE.search(value) or
                (value.strip().lower().startswith(("adaptive", "adapting")) and ADAPTIVE_PAIR.search(value)))


def direct_notes_rows(book, rows, clinic):
    """Replay the native Notes-to-step match on formula-visible cells from the verified workbook."""
    matched = []
    for row in rows:
        item = dict(row)
        if pd.isna(item["t_local"]):
            item["t_local"] = None
        if pd.isna(item["rating_source"]) or item["rating_source"] == "notes_tab":
            item.update({key: None for key in clinic.PAIN_FIELDS}, rating_source=None)
        matched.append(item)
    clinic._infer_missing_starts(matched)
    clinic._fill_by_time(matched, clinic._notes_tab_ratings(book), source="notes_tab",
                         key="_t_match", grace_s=clinic.NOTES_GRACE_S)
    return {item["row_index"] for orig, item in zip(rows, matched)
            if item["rating_source"] == "notes_tab" and
            any(measured(item[key]) and measured(orig[key]) and item[key] == orig[key] for key in clinic.PAIN_FIELDS)}


def workbook_evidence(raw, day, rows, clinic):
    book = load_workbook(io.BytesIO(raw), read_only=False, data_only=False)
    try:
        sheet = next((s for s in book if "stim testing" in s.title.lower()), None)
        if sheet is None:
            raise ValueError("Accepted testing steps have no matching worksheet")
        header = clinic._find_header_row(sheet)
        columns = clinic._column_map(sheet, header) if header is not None else {}
        notes = direct_notes_rows(book, rows, clinic) if any(
            isinstance(row["rating_source"], str) and row["rating_source"] == "notes_tab" for row in rows
        ) else set()
        observed_rows = []
        for row in rows:
            number = int(row["row_index"])
            if not 1 <= number <= sheet.max_row:
                raise ValueError("Accepted testing row is outside the workbook")
            amp = sheet.cell(number, columns["amp"]).value if "amp" in columns else None
            scalar = any(measured(row[k]) for k in ("amp_mA_Left", "amp_mA_Right"))
            if not scalar and not adaptive_setting(amp):
                continue
            # Source-native Notes ratings are parsed from measured cells and matched to
            # this step. For a Stim Testing rating confirm the actual non-formula input.
            source = row["rating_source"] if isinstance(row["rating_source"], str) else ""
            notes_rating = source == "notes_tab" and number in notes
            keys = list(clinic.PAIN_FIELDS) if source == "stim_tab" else []
            keys.append("side_effect_score")
            recorded = any(
                measured(row[key]) and key in columns
                and clinic._parse_pain_value(sheet.cell(number, columns[key]).value) == row[key]
                for key in keys
            )
            if recorded or notes_rating:
                observed_rows.append(number)
        if not observed_rows:
            return None
        # Explicit primary header dates corroborate the native receipt-bound visit date.
        # An authentic workbook may carry its date solely in its title.
        headers = {}
        for line in sheet.iter_rows(min_row=1, max_row=3, min_col=1, max_col=2):
            for cell in line:
                if isinstance(cell.value, date):
                    headers[cell.coordinate] = cell.value.date() if isinstance(cell.value, datetime) else cell.value
        if any(value != day for value in headers.values()):
            raise ValueError("Performed testing worksheet header conflicts with the accepted visit date")
        return {"kind":"clinic_sheet", "rows":sorted(set(observed_rows)),
                "date_basis":"worksheet_header_and_accepted_title" if headers else "accepted_workbook_title",
                "date_header_cells":sorted(headers)}
    finally:
        book.close()


def confirmed_sessions(steps, clinic, folder, policy, cutoff, today):
    by_file = {}
    for row in steps:
        day = row["visit_date_ts"].date()
        if cutoff < day <= today:
            key = (row["file"], row["sha256"], day)
            by_file.setdefault(key, []).append(row)
    days = {}
    for (name, sha, day), rows in sorted(by_file.items()):
        if Path(name).name != name or (folder / name).is_symlink():
            raise ValueError("Invalid source workbook path")
        raw = (folder / name).read_bytes()
        if digest(raw) != sha:
            raise ValueError("Clinic workbook changed since accepted import")
        observation = workbook_evidence(raw, day, rows, clinic)
        if observation is not None:
            days.setdefault(day, []).append({**observation, "sha256":sha})
    if policy:
        sessions = [*policy.get("documented_sessions", []),
                    {"date":policy["last_stimulation_date"], "source_kind":"operator_confirmation",
                     "evidence_sha256":policy["evidence_sha256"]}]
        for session in sessions:
            day = checked_date(session["date"])
            if cutoff < day <= today:
                evidence = {"kind":session["source_kind"], "sha256":session["evidence_sha256"]}
                if evidence not in days.setdefault(day, []):
                    days[day].append(evidence)
    return days


def verified_inputs(person, snapshots, source_uid):
    from Server.APIs.AdityaPresentation import _clinic_snapshot
    from modules import AdityaPresentation as presentation
    from modules.StimOptimizer import clinic_pain as clinic

    calendar, identity = _clinic_snapshot(person.uid)
    if calendar["status"] != "stored_snapshot":
        raise ValueError("A verified clinic receipt and snapshot are required for testing calendar updates")
    payload, stamp = clinic._cache_store.load_newest(clinic.CLINIC_PAIN_KIND, person.uid, discard_invalid=False)
    if payload is None or stamp != identity["stamp"]:
        raise ValueError("Clinic snapshot changed while reading the confirmed testing calendar")
    receipt = identity["receipt"]
    steps = payload["steps"].to_dict("records")
    presentation.clinic_calendar(payload["manifest"].to_dict("records"), steps, stamp, receipt, person.uid,
                                 clinic._visit_date_from_title, clinic._infer_setting, datetime.now().timestamp())
    folder = Path(payload["folder"])
    if (folder.name != "workbooks" or not re.fullmatch("[0-9a-f]{64}", receipt["manifest_sha256"])
            or folder != Path(snapshots) / receipt["manifest_sha256"] / "workbooks" or not folder.is_dir()):
        raise ValueError("Accepted clinic workbook snapshot directory is unavailable")
    raw = snapshot_store.read(folder.parent / "clinic.manifest", snapshot_store.META_LIMIT)
    manifest = json.loads(raw)
    if (digest(raw) != receipt["manifest_sha256"]
            or manifest["source_participant_uid"] != source_uid or receipt["source_participant_uid"] != source_uid):
        raise ValueError("Clinic snapshot source identity differs from its import receipt")
    snapshot_store.verify_snapshot(folder.parent, manifest)
    hashes = {entry["file"]:entry["sha256"] for entry in manifest["files"]}
    if (set(payload["manifest"]["file"]) != set(hashes)
            or any(row["sha256"] != hashes.get(row["file"]) for row in steps)):
        raise ValueError("Stored clinic rows differ from the completed source inventory")
    context = presentation.read_context(person.uid)
    if not context.get("revision"):
        raise ValueError("Reviewed participant context is unavailable")
    policy = presentation.home_continuity_policy(context)
    return steps, clinic, folder, policy, {
        "clinic_manifest_sha256": receipt["manifest_sha256"], "clinic_signature": stamp["signature_key"],
        "context_revision_sha256": digest(str(context["revision"]).encode())}


def supplement(person, config, rules, rule_names, snapshots, source_uid):
    cutoff = checked_date(config["after"])
    today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
    base = (rules / rule_names["testing_dates_path"]).read_bytes()
    stages = (rules / rule_names["study_stages_path"]).read_bytes()
    steps, clinic, folder, policy, proof = verified_inputs(person, snapshots, source_uid)
    observations = confirmed_sessions(steps, clinic, folder, policy, cutoff, today)
    merged, sources = merge_calendar(base, stages, observations, cutoff, today)
    return merged, {**proof, "after":cutoff.isoformat(), "base_sha256":digest(base), "stages_sha256":digest(stages),
                    "merged_sha256":digest(merged), "evidence_by_date":sources}
