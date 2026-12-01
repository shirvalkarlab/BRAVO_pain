"""Write the existing daily survey and wearable CSV formats into a fresh private staging directory."""

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

if __package__:
    from . import export_bundle_scoring as scoring
else:
    import export_bundle_scoring as scoring


STREAM_NAMES = {
    "DailyActivity": "daily_activity",
    "DailyReadiness": "daily_readiness",
    "DailyCardiovascularAge": "daily_cardiovascular_age",
    "DailySpo2": "daily_spo2",
    "DailyStress": "daily_stress",
    "HeartRate": "heart_rate",
    "Sleep": "sleep",
}
SAMPLE_STREAMS = {"DailyActivity", "HeartRate", "Sleep"}
IDENTITY_COLUMNS = ["record_index", "day", "start_time_utc", "start_time_local"]


def _plain(value):
    if hasattr(value, "tolist"):
        return value.tolist()
    return value


def _flatten(value, prefix=""):
    result = {}
    for key, item in value.items():
        name = f"{prefix}.{key}" if prefix else key
        item = _plain(item)
        if isinstance(item, dict):
            result.update(_flatten(item, name))
        elif isinstance(item, (list, tuple)):
            result[name] = json.dumps(item, allow_nan=False)
        else:
            result[name] = item
    return result


def _iso(epoch, timezone):
    return dt.datetime.fromtimestamp(float(epoch), timezone).isoformat()


def _identity(index, record, timezone):
    return {
        "record_index": index,
        "day": record.get("Metadata", {}).get("DayLabel", ""),
        "start_time_utc": _iso(record["StartTime"], dt.timezone.utc),
        "start_time_local": _iso(record["StartTime"], timezone),
    }


def summary_rows(records, timezone):
    for index, record in enumerate(records):
        yield {
            **_identity(index, record, timezone),
            **_flatten({key: value for key, value in record.items()
                        if key not in {"Data", "Missing", "Time"}}),
        }


def sample_rows(records, timezone):
    """Preserve all stored samples and missing flags, without applying analysis QC."""
    for index, record in enumerate(records):
        channels = record["ChannelNames"]
        values = _plain(record["Data"])
        missing = _plain(record["Missing"])
        explicit_times = record.get("Time")
        if len(missing) != len(values) or (explicit_times is not None and len(explicit_times) != len(values)):
            raise ValueError("Oura sample timestamps/missing flags do not match data length")
        for sample_index, (sample, flags) in enumerate(zip(values, missing)):
            if len(sample) != len(channels) or len(flags) != len(channels):
                raise ValueError("Oura sample width does not match channel names")
            epoch = (explicit_times[sample_index] if explicit_times is not None else
                     float(record["StartTime"]) + sample_index / float(record["SamplingRate"]))
            row = {
                "record_index": index, "sample_index": sample_index,
                "day": record.get("Metadata", {}).get("DayLabel", ""),
                "timestamp_epoch_seconds": epoch,
                "timestamp_utc": _iso(epoch, dt.timezone.utc),
                "timestamp_local": _iso(epoch, timezone),
            }
            for channel, value, flag in zip(channels, sample, flags):
                row[channel] = value
                row[f"{channel}__missing"] = flag
            yield row


def _write_csv(path, rows, fieldnames):
    count = 0
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
            count += 1
    return count


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_snapshot(output, reviewed, calendar, oura, provenance, record_id):
    """A manifest is written only after every CSV succeeds. The caller owns staging cleanup."""
    prefix = scoring.prefix_for(record_id)
    output = Path(output)
    if output.is_symlink() or not output.is_dir() or any(output.iterdir()):
        raise ValueError("The bundle requires an empty staging directory")
    if set(oura) != set(STREAM_NAMES) or reviewed.empty:
        raise ValueError("A complete survey table and all seven Oura streams are required")
    (output / "REDCap").mkdir(mode=0o700)
    (output / "Oura").mkdir(mode=0o700)
    counts = {}
    pain_name = f"REDCap/{prefix}_pain_data.csv"
    reviewed.to_csv(output / pain_name, index=False)
    counts[pain_name] = len(reviewed)
    calendar_name = f"REDCap/{prefix}_stim_testing_dates.csv"
    (output / calendar_name).write_bytes(calendar)
    with (output / calendar_name).open(encoding="utf-8-sig", newline="") as stream:
        counts[calendar_name] = sum(1 for _ in csv.DictReader(stream))
    if not counts[calendar_name]:
        raise ValueError("The reviewed stimulation calendar is empty")
    zone = ZoneInfo("America/Los_Angeles")
    for kind, name in STREAM_NAMES.items():
        records = oura[kind]
        rows = list(summary_rows(records, zone))
        summary_fields = set().union(*(row.keys() for row in rows))
        fields = IDENTITY_COLUMNS + sorted(summary_fields.difference(IDENTITY_COLUMNS))
        relative = f"Oura/oura_{name}.csv"
        counts[relative] = _write_csv(output / relative, rows, fields)
        if kind in SAMPLE_STREAMS:
            fields = ["record_index", "sample_index", "day", "timestamp_epoch_seconds", "timestamp_utc", "timestamp_local"]
            channels = sorted({channel for record in records for channel in record["ChannelNames"]})
            fields += [field for channel in channels for field in (channel, f"{channel}__missing")]
            relative = f"Oura/oura_{name}_samples.csv"
            counts[relative] = _write_csv(output / relative, sample_rows(records, zone), fields)
    manifest = {
        "exported_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "timezone": zone.key,
        "source": provenance,
        "files": {name: {"rows": rows, "sha256": digest(output / name)} for name, rows in counts.items()},
        "scope": "Participant-bound REDCap daily export including exclusions and reviewed rules, "
                 "reviewed testing calendar, and all seven stored decoded Oura streams before analysis exclusions.",
    }
    (output / "export_manifest.json").write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n")
    return manifest


def prepare_reviews(person, rules, project, supplement=None):
    # Request raw JSON to preserve original REDCap strings, incomplete surveys,
    # generated completion timestamps, and form/event/repeat metadata.
    rows = project.export_records(format_type="json", forms=[scoring.DAILY_INSTRUMENT],
                                  records=[person.name], event_name="unique", export_survey_fields=True)
    if not isinstance(rows, list) or not rows or any(row.get("record_id") != person.name for row in rows):
        raise ValueError("The daily REDCap response did not match the bound participant")
    rules_before = {name: digest(rules / name) for name in scoring.rule_files(person.name).values()}
    names = scoring.rule_files(person.name)
    if supplement is None:
        reviewed = scoring.canonicalize_rows(rows, rules, person.name)
        calendar = (rules / names["testing_dates_path"]).read_bytes()
    else:
        calendar, proof = supplement
        if (proof["base_sha256"] != rules_before[names["testing_dates_path"]]
                or proof["stages_sha256"] != rules_before[names["study_stages_path"]]):
            raise ValueError("Calendar or stage source changed after building the supplement")
        reviewed = scoring.canonicalize_rows(rows, rules, person.name, testing_calendar=calendar)
    if (hashlib.sha256(calendar).hexdigest() != reviewed.attrs["timeline_testing_days_sha256"]
            or rules_before != {name: digest(rules / name) for name in rules_before}):
        raise ValueError("Reviewed rule tables changed during export")
    return reviewed, calendar, rules_before


def export(config, rules, output):
    import django
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "BRAVO.settings")
    django.setup()
    from django.conf import settings
    from Server import models
    from modules import Database
    from modules.Biomarkers import bravo_service
    from modules.Biomarkers.routines import redcap_client
    from modules.OURA import ManagedToken

    db = settings.DATABASES["default"]
    if ((db["NAME"], db["USER"]) != (config["database_name"], config["database_user"])
            or config["runtime_revision"] != os.environ["BRAVO_BUILD_REVISION"]
            or config["target_participant_uid"] == config["source_participant_uid"]):
        raise ValueError("Target deployment does not match the approved export configuration")
    person = models.Participant.objects.get(uid=config["target_participant_uid"],
                                           institute_id=config["target_institute_uid"], name=config["participant_name"])
    if person.name != config["participant_name"] or (bravo_service._load_pt_config(person, {}) or {}).get("pt") != person.name:
        raise ValueError("Target participant does not match the reviewed REDCap export")
    source = models.SourceFile.objects.get(owner=person, type="OuraRingAPISource")
    oura = Database.loadSourceFile(source.pointer, source.hashed)
    oura_digest = ManagedToken.content_digest(oura)
    if (oura_digest != source.metadata.get("ManagedOuraContentSHA256")
            or source.metadata.get("ManagedOura", {}).get("counts") != {key: len(value) for key, value in oura.items()}):
        raise ValueError("Stored Oura snapshot did not match its managed provider receipt")
    project = redcap_client._project(*redcap_client.get_redcap_credentials())
    calendar_update = None
    if "testing_calendar" in config:
        if __package__:
            from . import export_bundle_calendar
        else:
            import export_bundle_calendar
        calendar_update = export_bundle_calendar.supplement(person, config["testing_calendar"], Path(rules),
                                                            scoring.rule_files(person.name), config["clinic"]["snapshots"],
                                                            config["source_participant_uid"])
    reviewed, calendar, rule_digests = prepare_reviews(person, Path(rules), project, calendar_update)
    source_info = {"oura_snapshot_sha256": oura_digest, "rule_files_sha256": rule_digests,
                   "reviewed_survey_sha256": hashlib.sha256(reviewed.to_csv(index=False).encode()).hexdigest(),
                   "runtime_revision": config["runtime_revision"]}
    if calendar_update is not None:
        source_info["testing_calendar"] = calendar_update[1]
    return write_snapshot(output, reviewed, calendar, oura, source_info, person.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, help="Target adapter JSON or JSON containing target_config")
    parser.add_argument("--rules", required=True)
    parser.add_argument("--output", required=True, help="Empty, private staging directory")
    args = parser.parse_args()
    os.umask(0o077)
    with open(args.config) as stream:
        config = json.load(stream)
    export(config.get("target_config", config), args.rules, args.output)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Native libraries may include clinical rows in errors. Only the exception class leaves the worker.
        sys.exit(f"Provider CSV export failed ({type(error).__name__})")
