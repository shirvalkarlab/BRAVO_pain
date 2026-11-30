"""Publish an existing CSV snapshot to its pinned Dropbox folder, manifest last."""

import argparse
import configparser
import fcntl
import hashlib
import io
import json
import os
from datetime import datetime
from pathlib import Path, PurePosixPath
import re
import subprocess
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

try:
    from . import state
except ImportError:
    import state


MANIFEST = "export_manifest.json"
META_LIMIT = 1024 * 1024
BLOCK = 4 * 1024 * 1024
CHUNK = 2 * BLOCK


def manifest_info(raw, names):
    manifest = json.loads(raw)
    stamp = datetime.fromisoformat(manifest["exported_at_utc"].replace("Z", "+00:00"))
    entries = manifest["files"]
    if stamp.utcoffset() is None or set(entries) != set(names):
        raise ValueError("Export timestamp or CSV inventory mismatch")
    for entry in entries.values():
        state.digest(entry["sha256"])
        if type(entry["rows"]) is not int or entry["rows"] < 0:
            raise ValueError("Invalid export row count")
    return stamp, entries


def fingerprints(stream):
    """Compute ordinary SHA-256 and Dropbox's SHA-256 of 4 MiB block digests."""
    sha = hashlib.sha256()
    dropbox = hashlib.sha256()
    while block := stream.read(BLOCK):
        sha.update(block)
        dropbox.update(hashlib.sha256(block).digest())
    return sha.hexdigest(), dropbox.hexdigest()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Dropbox:
    def __init__(self, token, namespace=None):
        self.headers = {"Authorization": "Bearer " + token}
        if namespace:
            self.headers["Dropbox-API-Path-Root"] = json.dumps(
                {".tag": "namespace_id", "namespace_id": namespace}
            )
        self.open = build_opener(NoRedirect()).open

    def request(self, route, argument, payload=None):
        headers = self.headers.copy()
        if payload is None:
            host = "api.dropboxapi.com"
            headers["Content-Type"] = "application/json"
            data = json.dumps(argument).encode()
        else:
            host = "content.dropboxapi.com"
            headers["Dropbox-API-Arg"] = json.dumps(argument, ensure_ascii=True)
            data = None if route == "download" else payload
            if route != "download":
                headers["Content-Type"] = "application/octet-stream"
        request = Request("https://" + host + "/2/files/" + route, data=data, headers=headers, method="POST")
        try:
            with self.open(request, timeout=180) as response:
                raw = response.read(META_LIMIT + 1)
        except HTTPError as error:
            # Provider error bodies can contain private paths.
            raise RuntimeError(f"Dropbox {route} failed (HTTP {error.code})") from None
        if len(raw) > META_LIMIT:
            raise ValueError("Dropbox metadata response exceeds limit")
        return raw if route == "download" else json.loads(raw or b"null")

    def metadata(self, path):
        return self.request("get_metadata", {"path": path})

    def download(self, metadata):
        # A revision lookup pins the exact remote bytes checked before publication.
        return self.request("download", {"path": "rev:" + metadata["rev"]}, b"")

    def upload(self, path, revision, stream):
        commit = {"path": path, "mode": {".tag": "update", "update": revision},
                  "autorename": False, "strict_conflict": True, "mute": True}
        block = stream.read(CHUNK)
        following = stream.read(CHUNK)
        if not following:
            return self.request("upload", commit, block)
        session = self.request("upload_session/start", {}, block)["session_id"]
        offset = len(block)
        while True:
            block, following = following, stream.read(CHUNK)
            cursor = {"session_id": session, "offset": offset}
            if not following:
                return self.request("upload_session/finish", {"cursor": cursor, "commit": commit}, block)
            self.request("upload_session/append_v2", {"cursor": cursor}, block)
            offset += len(block)


def configured_client(config):
    """Let rclone refresh its *dedicated* remote, then use CAS for uploads."""
    remote = config["rclone_remote"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", remote):
        raise ValueError("Invalid Dropbox remote name")
    credential = state.safe_path(config["rclone_config"])
    if credential.stat().st_mode & 0o077:
        raise ValueError("Dropbox publisher credential must be owner-only")
    subprocess.run([str(state.safe_path(config["rclone_binary"])), "about", remote + ":",
                    "--config", str(credential), "--retries", "1", "--low-level-retries", "1"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90, check=True,
                   env={"PATH": os.defpath, "HOME": str(credential.parent)})
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(state.read_bounded(credential, META_LIMIT).decode())
    if parser[remote]["type"] != "dropbox":
        raise ValueError("Invalid publisher remote type")
    token = json.loads(parser[remote]["token"])["access_token"]
    return Dropbox(token, config.get("namespace_id"))


def remote_file(client, path):
    metadata = client.metadata(path)
    if metadata[".tag"] != "file" or metadata["path_lower"] != path.lower():
        raise ValueError("Unexpected remote file identity")
    state.digest(metadata["content_hash"])
    return metadata


def publish(config, bundle, client, *, check_only=False):
    folder = config["folder_path"]
    parts = PurePosixPath(folder)
    if not folder.startswith("/") or folder.startswith("//") or str(parts) != folder or ".." in parts.parts or folder == "/":
        raise ValueError("Invalid Dropbox folder path")
    names = config["files"]
    if len(names) != 12 or len(set(names)) != 12 or not all(
            re.fullmatch(r"(REDCap|Oura)/[a-zA-Z0-9_-]+\.csv", name) for name in names):
        raise ValueError("Invalid publisher CSV allowlist")
    directory = client.metadata(folder)
    if directory[".tag"] != "folder" or directory["id"] != config["folder_id"] or directory["path_lower"] != folder.lower():
        raise ValueError("Dropbox destination differs from the pinned folder")
    remote = {name: remote_file(client, folder + "/" + name) for name in [*names, MANIFEST]}
    previous = client.download(remote[MANIFEST])
    if fingerprints(io.BytesIO(previous))[1] != remote[MANIFEST]["content_hash"]:
        raise ValueError("Dropbox manifest hash mismatch")
    previous_stamp, _ = manifest_info(previous, names)
    raw = state.read_bounded(bundle / MANIFEST, META_LIMIT)
    stamp, entries = manifest_info(raw, names)
    if stamp < previous_stamp or (stamp == previous_stamp and raw != previous):
        raise ValueError("Dropbox already contains a newer or conflicting export")
    hashes = {MANIFEST: fingerprints(io.BytesIO(raw))[1]}
    for name in names:
        with state.safe_path(bundle / name).open("rb") as stream:
            digest, hashes[name] = fingerprints(stream)
        if digest != entries[name]["sha256"]:
            raise ValueError("Staged CSV differs from its export manifest")
    changed = [name for name in names if remote[name]["content_hash"] != hashes[name]]
    result = {"exported_at_utc": stamp.isoformat(), "files": len(names), "changed_csvs": len(changed),
              "manifest_sha256": state.sha(raw)}
    if check_only:
        return dict(result, status="checked")

    def verify(name, metadata):
        if metadata["id"] != remote[name]["id"] or metadata["content_hash"] != hashes[name]:
            raise ValueError("Published file identity or content hash mismatch")

    for name in changed:
        with state.safe_path(bundle / name).open("rb") as stream:
            verify(name, client.upload(folder + "/" + name, remote[name]["rev"], stream))
    # Detect edits to skipped files as well as intervening changes to uploaded ones.
    for name in names:
        verify(name, remote_file(client, folder + "/" + name))
    if previous != raw:
        verify(MANIFEST, client.upload(folder + "/" + MANIFEST, remote[MANIFEST]["rev"], io.BytesIO(raw)))
    final = remote_file(client, folder + "/" + MANIFEST)
    verify(MANIFEST, final)
    if client.download(final) != raw:
        raise ValueError("Published Dropbox manifest readback mismatch")
    # Include all destination CSVs in the post-commit readback as well.
    for name in names:
        verify(name, remote_file(client, folder + "/" + name))
    return dict(result, status="published")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    with state.safe_path(args.config).open("rb") as owner:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = json.load(owner)
        print(json.dumps(publish(config, state.safe_path(args.bundle), configured_client(config),
                                 check_only=args.check_only)))


if __name__ == "__main__":
    main()
