"""Synthetic private-folder publishing, replay, failure and content transport."""
import hashlib
import io
import json
from pathlib import Path
import sys
from urllib.error import HTTPError

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/daily_import"))
import export_publish as p

FOLDER = "/Team/RCS-Example/Data"
NAMES = [f"Oura/measure_{n}.csv" for n in range(10)] + ["REDCap/pain.csv", "REDCap/calendar.csv"]


def remote_hash(data):
    block = 4 * 1024 * 1024
    return hashlib.sha256(b"".join(hashlib.sha256(data[i:i + block]).digest()
                                  for i in range(0, len(data), block))).hexdigest()


def manifest(date, data):
    return json.dumps({"exported_at_utc": date, "files": {
        n: {"rows": 1, "sha256": hashlib.sha256(raw).hexdigest()} for n, raw in data.items()
    }}).encode()


class FakeDropbox:
    def __init__(self, folder_files):
        self.files = {FOLDER + "/" + n: data for n, data in folder_files.items()}
        self.revisions = {path: str(i) for i, path in enumerate(self.files)}
        self.writes = []

    def metadata(self, path):
        if path == FOLDER:
            return {".tag": "folder", "path_lower": path.lower(), "id": "id:team-folder"}
        data = self.files[path]
        return {".tag": "file", "path_lower": path.lower(), "rev": self.revisions[path],
                "content_hash": remote_hash(data), "id": "id:" + path}

    def download(self, metadata):
        return self.files[metadata["id"][3:]]

    def upload(self, path, rev, stream):
        assert self.revisions[path] == rev
        self.files[path] = stream.read()
        self.revisions[path] += "u"
        self.writes.append(path.removeprefix(FOLDER + "/"))
        return self.metadata(path)


@pytest.fixture
def prepared(tmp_path):
    data = {name: b"id\noriginal\n" for name in NAMES}
    api = FakeDropbox({**data, p.MANIFEST: manifest("2026-01-01T00:00:00Z", data),
                       "other.csv": b"preserve", "README.md": b"preserve too"})
    data[NAMES[0]] = b"id\nnew\n"
    bundle = tmp_path / "stage"
    for name, contents in {**data, p.MANIFEST: manifest("2026-01-02T00:00:00Z", data)}.items():
        path = bundle / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
    return {"files": NAMES.copy(), "folder_path": FOLDER, "folder_id": "id:team-folder"}, bundle, api


def test_publish_preflight_update_and_replay(prepared):
    cfg, bundle, api = prepared
    for dry in (True, False, False):
        result = p.publish(cfg, bundle, api, check_only=dry)
        assert result["files"] == 12
        assert result["status"] == ("checked" if dry else "published")
        assert api.writes == ([] if dry else [NAMES[0], p.MANIFEST])
        assert api.files[FOLDER + "/other.csv"] == b"preserve"
        assert api.files[FOLDER + "/README.md"] == b"preserve too"
    assert result["changed_csvs"] == 0
    assert api.files[FOLDER + "/" + p.MANIFEST] == (bundle / p.MANIFEST).read_bytes()


@pytest.mark.parametrize("change", [
    {"folder_path": "/"}, {"folder_path": "folder"}, {"folder_path": "//team/f"},
    {"folder_path": "/team/../f"}, {"folder_path": "/team//f"}, {"folder_id": "id:other"},
    {"files": []}, {"files": [NAMES[0]] * 12}, {"files": [*NAMES[:-1], "../REDCap/s.csv"]},
])
def test_bad_destination_before_writes(prepared, change):
    cfg, bundle, api = prepared
    with pytest.raises(ValueError):
        p.publish(cfg | change, bundle, api)
    assert not api.writes


@pytest.mark.parametrize("change", ["older", "concurrent", "unbound", "row", "timezone", "sha", "bytes"])
def test_corrupt_or_stale_bundle(prepared, change):
    cfg, bundle, api = prepared
    path = bundle / p.MANIFEST
    parsed = json.loads(path.read_bytes())
    if change == "older":
        parsed["exported_at_utc"] = "2025-12-31T00:00:00Z"
    if change == "concurrent":
        parsed["exported_at_utc"] = "2026-01-01T00:00:00Z"
    if change == "unbound":
        del parsed["files"][NAMES[0]]
    if change == "row":
        parsed["files"][NAMES[0]]["rows"] = -1
    if change == "timezone":
        parsed["exported_at_utc"] = "2026-01-01T12:30:00"
    if change == "sha":
        parsed["files"][NAMES[0]]["sha256"] = "wrong"
    if change == "bytes":
        (bundle / NAMES[0]).write_bytes(b"replaced")
    path.write_text(json.dumps(parsed))
    with pytest.raises(ValueError):
        p.publish(cfg, bundle, api)
    assert not api.writes


def test_resume_when_csv_was_replaced_and_manifest_commit_failed(prepared, monkeypatch):
    cfg, bundle, api = prepared
    original = api.upload

    def fail(path, rev, stream):
        if path.endswith(p.MANIFEST):
            raise RuntimeError("Conflict")
        return original(path, rev, stream)
    monkeypatch.setattr(api, "upload", fail)
    old = api.files[FOLDER + "/" + p.MANIFEST]
    with pytest.raises(RuntimeError, match="Conflict"):
        p.publish(cfg, bundle, api)
    assert api.files[FOLDER + "/" + p.MANIFEST] == old
    monkeypatch.setattr(api, "upload", original)
    assert p.publish(cfg, bundle, api)["changed_csvs"] == 0
    assert api.writes == [NAMES[0], p.MANIFEST]


@pytest.mark.parametrize("change", ["skipped", "initial_manifest", "finished_manifest", "identity", "metadata", "post_commit_csv"])
def test_detect_server_changes(prepared, monkeypatch, change):
    cfg, bundle, api = prepared
    upload, download, metadata = api.upload, api.download, api.metadata
    def mutate_on_upload(path, rev, stream):
        result = upload(path, rev, stream)
        if change == "skipped":
            api.files[FOLDER + "/" + NAMES[1]] += b"concurrent"
        if change == "identity":
            result["id"] = "id:substituted"
        return result
    def mutate_on_download(item):
        if change == "initial_manifest" or (change == "finished_manifest" and api.writes):
            return b"damaged"
        if change == "post_commit_csv" and p.MANIFEST in api.writes:
            api.files[FOLDER + "/" + NAMES[1]] = b"late edit"
        return download(item)
    def changed_metadata(path):
        result = metadata(path)
        if change == "metadata" and path == FOLDER + "/" + NAMES[0]:
            result[".tag"] = "folder"
        return result
    monkeypatch.setattr(api, "download", mutate_on_download)
    monkeypatch.setattr(api, "upload", mutate_on_upload)
    monkeypatch.setattr(api, "metadata", changed_metadata)
    with pytest.raises(ValueError):
        p.publish(cfg, bundle, api)
    assert (p.MANIFEST in api.writes) == (change in ("finished_manifest", "post_commit_csv"))


def test_hash_crosses_block_boundary():
    data = b"abcd" * (1024 * 1024 + 1)
    assert p.fingerprints(io.BytesIO(data)) == (hashlib.sha256(data).hexdigest(), remote_hash(data))


def test_transport_has_no_redirect_and_pins_download_revision(monkeypatch):
    client = p.Dropbox("synthetic", "42")
    calls = []
    def run(req, timeout):
        calls.append((req, timeout))
        return io.BytesIO(b"file" if req.full_url.endswith("/download") else b'{"x":1}')
    monkeypatch.setattr(client, "open", run)
    assert client.metadata("/Data") == {"x": 1}
    req, _ = calls[-1]
    assert req.full_url == "https://api.dropboxapi.com/2/files/get_metadata"
    assert json.loads(req.data) == {"path": "/Data"}
    assert json.loads(req.get_header("Dropbox-api-path-root")) == {".tag": "namespace_id", "namespace_id": "42"}
    assert client.download({"rev": "abc"}) == b"file"
    req, _ = calls[-1]
    assert req.full_url == "https://content.dropboxapi.com/2/files/download"
    assert req.get_method() == "POST" and req.data is None
    assert json.loads(req.get_header("Dropbox-api-arg")) == {"path": "rev:abc"}
    assert p.NoRedirect().redirect_request() is None


@pytest.mark.parametrize("payload,expected", [(b"ab", ["upload"]),
    (b"123456", ["upload_session/start", "upload_session/finish"]),
    (b"1234567", ["upload_session/start", "upload_session/append_v2", "upload_session/finish"])])
def test_conditional_upload_handles_session_offsets(monkeypatch, payload, expected):
    monkeypatch.setattr(p, "CHUNK", 3)
    client = p.Dropbox("synthetic")
    actual, assembled = [], bytearray()
    def transmit(request, timeout):
        route = request.full_url.split("/2/files/")[1]
        arg = json.loads(request.get_header("Dropbox-api-arg"))
        actual.append(route)
        assert request.get_header("Content-type") == "application/octet-stream"
        if route.endswith("finish") or route.endswith("append_v2"):
            assert arg["cursor"] == {"session_id": "test", "offset": len(assembled)}
        if route == "upload" or route.endswith("finish"):
            commit = arg.get("commit", arg)
            assert commit == {"path": "/path", "mode": {".tag": "update", "update": "revision"},
                              "autorename": False, "strict_conflict": True, "mute": True}
        assembled.extend(request.data)
        return io.BytesIO(b'{"session_id":"test"}')
    monkeypatch.setattr(client, "open", transmit)
    client.upload("/path", "revision", io.BytesIO(payload))
    assert actual == expected and bytes(assembled) == payload


def test_provider_error_is_bounded_and_sanitized(monkeypatch):
    c = p.Dropbox("synthetic")
    def fail(*args, **kw):
        raise HTTPError("unused", 409, "private raw details", {}, None)
    monkeypatch.setattr(c, "open", fail)
    with pytest.raises(RuntimeError, match=r"^Dropbox get_metadata failed \(HTTP 409\)$"):
        c.metadata("/folder")
    monkeypatch.setattr(c, "open", lambda *a, **kw: io.BytesIO(b"a" * (p.META_LIMIT + 1)))
    with pytest.raises(ValueError, match="exceeds limit"):
        c.metadata("/folder")


def test_only_dedicated_private_rclone_config(prepared, monkeypatch):
    cfg, bundle, _ = prepared
    credential = bundle / "dedicated"
    credential.write_text('[sample]\ntype = dropbox\ntoken = {"access_token":"SYNTHETIC"}\n')
    credential.chmod(0o600)
    cfg = cfg | {"rclone_binary": str(bundle / "rclone"), "rclone_config": str(credential), "rclone_remote": "sample"}
    calls = []
    monkeypatch.setattr(p.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    c = p.configured_client(cfg)
    assert c.headers == {"Authorization": "Bearer SYNTHETIC"}
    assert calls[0][1:5] == ["about", "sample:", "--config", str(credential)]
    with pytest.raises(ValueError, match="remote name"):
        p.configured_client(cfg | {"rclone_remote": "a:--other"})
    credential.chmod(0o644)
    with pytest.raises(ValueError, match="owner-only"):
        p.configured_client(cfg)
    credential.chmod(0o600)
    credential.write_text("[sample]\ntype = other\n")
    with pytest.raises(ValueError, match="remote type"):
        p.configured_client(cfg)


def test_main_uses_cli_files(monkeypatch, prepared, capsys):
    cfg, bundle, api = prepared
    config = bundle.parent / "config"
    config.write_text(json.dumps(cfg))
    monkeypatch.setattr(p, "configured_client", lambda _: api)
    monkeypatch.setattr(sys, "argv", ["export_publish.py", "--config", str(config), "--bundle", str(bundle), "--check-only"])
    p.main()
    assert json.loads(capsys.readouterr().out)["status"] == "checked"
