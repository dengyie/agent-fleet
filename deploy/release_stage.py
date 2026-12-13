#!/usr/bin/env python3
"""Build-independent release staging and live manifest verification.

The script stages the five allowlisted AGF target binaries under a new directory
using a same-filesystem atomic rename. By default it performs only local staging
and fixed-name validation. With --verify-live-hub it additionally verifies each
manifest and binary served by a Hub that is already configured to read that
staging directory (typically a shadow Hub); it never changes an active Hub.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import subprocess
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

try:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
except ImportError:  # pragma: no cover - reported as an operator-facing prerequisite
    Ed25519PublicKey = None  # type: ignore[assignment,misc]


TARGET_FILES = {
    "linux-amd64": "agf-linux-amd64",
    "linux-arm64": "agf-linux-arm64",
    "darwin-arm64": "agf-darwin-arm64",
    "darwin-amd64": "agf-darwin-amd64",
    "windows-amd64": "agf-windows-amd64.exe",
}
MAX_BINARY_BYTES = 512 * 1024 * 1024
MAX_MANIFEST_BYTES = 1 * 1024 * 1024
HASH_CHUNK_BYTES = 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RuntimeError(f"redirect refused: {req.full_url} -> {newurl} ({code})")


def fail(message: str) -> "NoReturn":
    raise SystemExit(f"release staging failed: {message}")


def fetch_json(opener, url: str) -> dict:
    try:
        with opener.open(Request(url, headers={"Accept": "application/json"}), timeout=30) as response:
            raw = response.read(MAX_MANIFEST_BYTES + 1)
            if len(raw) > MAX_MANIFEST_BYTES:
                fail(f"manifest exceeds {MAX_MANIFEST_BYTES} bytes: {url}")
            manifest = json.loads(raw)
            if not isinstance(manifest, dict):
                fail(f"manifest must be a JSON object: {url}")
            return manifest
    except (HTTPError, URLError, OSError, RuntimeError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        fail(f"fetch manifest {url}: {exc}")


def hash_file(path: Path, marker: bytes | None = None) -> tuple[int, str, bool]:
    """Hash a bounded file without loading the release into memory."""
    size = 0
    hasher = hashlib.sha256()
    found_marker = marker is None
    carry = b""
    try:
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(HASH_CHUNK_BYTES)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_BINARY_BYTES:
                    fail(f"binary exceeds {MAX_BINARY_BYTES} bytes: {path}")
                hasher.update(chunk)
                if marker is not None and not found_marker:
                    window = carry + chunk
                    if marker in window:
                        found_marker = True
                    carry = window[-(len(marker) - 1):] if len(marker) > 1 else b""
    except OSError as exc:
        fail(f"read binary {path}: {exc}")
    return size, hasher.hexdigest(), found_marker


def manifest_signature_fields(manifest: dict, target: str) -> tuple[str, str]:
    """Return legacy/v2 signatures while matching the Go JSON string contract."""
    legacy = manifest.get("signature", "")
    signature_v2 = manifest.get("signature_v2", "")
    # encoding/json treats JSON null as the zero value for a string field.
    # Keep the staging verifier aligned with FetchManifest for optional fields.
    if legacy is None:
        legacy = ""
    if signature_v2 is None:
        signature_v2 = ""
    if not isinstance(legacy, str):
        fail(f"{target}: invalid signature field")
    if not isinstance(signature_v2, str):
        fail(f"{target}: invalid signature_v2 field")
    return legacy, signature_v2


def verify_manifest(opener, hub_url: str, public_key: Ed25519PublicKey, target: str, expected_version: str, staged: Path) -> None:
    manifest_url = f"{hub_url.rstrip('/')}/api/v1/releases/agf/{target}/manifest.json"
    manifest = fetch_json(opener, manifest_url)
    version = manifest.get("version", "")
    if version != expected_version:
        fail(f"{target}: manifest version {version!r} != {expected_version!r}")
    if manifest.get("target") != target:
        fail(f"{target}: manifest target mismatch: {manifest.get('target')!r}")
    raw_digest = manifest.get("sha256", "")
    if not isinstance(raw_digest, str):
        fail(f"{target}: invalid manifest sha256")
    digest = raw_digest.lower()
    size = manifest.get("size_bytes")
    if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
        fail(f"{target}: invalid manifest sha256")
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0 or size > MAX_BINARY_BYTES:
        fail(f"{target}: invalid manifest size_bytes: {size!r}")

    canonical = f"{version}|{target}|{digest}|{size}".encode()
    legacy_signature, signature_v2 = manifest_signature_fields(manifest, target)
    raw_download_field = manifest.get("download_url", "")
    if not isinstance(raw_download_field, str):
        fail(f"{target}: invalid download_url field")
    try:
        if signature_v2:
            public_key.verify(base64.b64decode(signature_v2, validate=True), canonical + b"|" + raw_download_field.encode())
        else:
            public_key.verify(base64.b64decode(legacy_signature, validate=True), canonical)
    except Exception as exc:
        fail(f"{target}: manifest signature verification failed: {exc}")

    raw_download_url = raw_download_field.strip()
    expected_download_url = f"{hub_url.rstrip('/')}/api/v1/releases/agf/{target}/binary"
    download_url = urljoin(manifest_url, raw_download_url) if raw_download_url else expected_download_url
    parsed = urlparse(download_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        fail(f"{target}: invalid download_url: {download_url!r}")
    if not signature_v2:
        if download_url != expected_download_url:
            fail(f"{target}: legacy manifest download_url is not the configured Hub binary endpoint")
    destination = staged / TARGET_FILES[target]
    actual_size = 0
    hasher = hashlib.sha256()
    try:
        with opener.open(Request(download_url), timeout=60) as response:
            while True:
                chunk = response.read(HASH_CHUNK_BYTES)
                if not chunk:
                    break
                actual_size += len(chunk)
                if actual_size > MAX_BINARY_BYTES:
                    fail(f"{target}: downloaded binary exceeds {MAX_BINARY_BYTES} bytes")
                hasher.update(chunk)
    except (HTTPError, URLError, OSError, RuntimeError) as exc:
        fail(f"{target}: download {download_url}: {exc}")
    if actual_size != size or hasher.hexdigest() != digest:
        fail(f"{target}: live binary size/hash mismatch: got {actual_size}/{hasher.hexdigest()}, want {size}/{digest}")
    staged_size, staged_digest, _ = hash_file(destination)
    if staged_size != size or staged_digest != digest:
        fail(f"{target}: staged binary does not match live manifest")
    print(f"verified {target}: version={version} size={size} sha256={digest}")


def validate_dist(dist_dir: Path, version: str, commit: str | None = None) -> None:
    if not version.strip():
        fail("release version must not be empty")
    if not dist_dir.is_dir():
        fail(f"dist directory is not a directory: {dist_dir}")
    for target, filename in TARGET_FILES.items():
        source = dist_dir / filename
        if not source.is_file():
            fail(f"missing or empty fixed-name binary for {target}: {source}")
        size, _, has_version = hash_file(source, version.encode())
        if size <= 0:
            fail(f"missing or empty fixed-name binary for {target}: {source}")
        if not has_version:
            fail(f"{target}: expected version marker {version!r} is absent from binary")
        if commit:
            try:
                metadata = subprocess.run(["go", "version", "-m", str(source)], check=True, capture_output=True, text=True).stdout
            except (OSError, subprocess.CalledProcessError) as exc:
                fail(f"{target}: cannot inspect Go build metadata: {exc}")
            if f"build\tvcs.revision={commit}" not in metadata:
                fail(f"{target}: vcs.revision does not match {commit}")
            if "build\tvcs.modified=false" not in metadata:
                fail(f"{target}: build is not from a clean tree (vcs.modified is not false)")


def stage_dist(dist_dir: Path, staging_dir: Path, version: str, commit: str | None = None) -> None:
    validate_dist(dist_dir, version, commit)
    if staging_dir.exists():
        fail(f"staging directory already exists (refusing to replace): {staging_dir}")
    staging_dir.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{staging_dir.name}.", dir=staging_dir.parent))
    try:
        for filename in TARGET_FILES.values():
            source = dist_dir / filename
            target = temporary / filename
            # Open target writable so os.fsync() works across POSIX and Windows (_commit requires write access).
            with source.open("rb") as src_handle, target.open("wb") as dst_handle:
                shutil.copyfileobj(src_handle, dst_handle, length=HASH_CHUNK_BYTES)
                dst_handle.flush()
                os.fsync(dst_handle.fileno())
        os.replace(temporary, staging_dir)
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist-dir", type=Path, help="directory containing fixed-name AGF binaries (required for staging or self-check)")
    parser.add_argument("--staging-dir", type=Path, help="staging directory to create, or existing directory to verify in live mode")
    parser.add_argument("--hub-url", help="live Hub base URL serving the staged release")
    parser.add_argument("--hub-public-key", help="base64 Ed25519 Hub public key")
    parser.add_argument("--version", required=True, help="expected release version, e.g. v6.7.5")
    parser.add_argument("--commit", help="expected clean-tree Git commit; checks Go build metadata when supplied")
    parser.add_argument("--self-check", action="store_true", help="check fixed target filenames and metadata inputs without staging or network access")
    parser.add_argument("--verify-live-hub", action="store_true", help="verify a Hub already configured to serve --staging-dir")
    args = parser.parse_args()

    if args.self_check:
        if not args.dist_dir:
            parser.error("--dist-dir is required with --self-check")
        validate_dist(args.dist_dir, args.version, args.commit)
        print(f"self-check passed: {len(TARGET_FILES)} fixed AGF targets for {args.version} in {args.dist_dir}")
        return 0
    if not args.staging_dir:
        parser.error("--staging-dir is required unless --self-check is used")
    if args.verify_live_hub and (not args.hub_url or not args.hub_public_key):
        parser.error("--hub-url and --hub-public-key are required with --verify-live-hub")
    if not args.verify_live_hub and (args.hub_url or args.hub_public_key):
        parser.error("--hub-url and --hub-public-key require --verify-live-hub")
    if not args.verify_live_hub and not args.dist_dir:
        parser.error("--dist-dir is required when creating a staging directory")
    public_key = None
    if args.verify_live_hub:
        if Ed25519PublicKey is None:
            fail("the cryptography Python package is required for Ed25519 manifest verification")
        try:
            public_key = Ed25519PublicKey.from_public_bytes(base64.b64decode(args.hub_public_key, validate=True))
        except Exception as exc:
            fail(f"invalid Hub Ed25519 public key: {exc}")
    if args.verify_live_hub:
        if not args.staging_dir.is_dir():
            fail(f"staging directory does not exist (live verification never creates or replaces it): {args.staging_dir}")
        validate_dist(args.staging_dir, args.version, args.commit)
        opener = build_opener(NoRedirect())
        for target in TARGET_FILES:
            verify_manifest(opener, args.hub_url.rstrip("/"), public_key, target, args.version, args.staging_dir)
        print(f"live-Hub verified {len(TARGET_FILES)} staged targets at {args.staging_dir}")
    else:
        stage_dist(args.dist_dir, args.staging_dir, args.version, args.commit)
        print(f"staged {len(TARGET_FILES)} targets at {args.staging_dir}; live verification was not requested")
    return 0


if __name__ == "__main__":
    sys.exit(main())
