#!/usr/bin/env python3
"""Create deterministic, user-testable AgentFleet CI packages.

The package builder deliberately stays separate from ``release_stage.py``.  The
release staging gate handles the five AGF binaries that a Hub can serve; this
tool creates downloadable test archives for a node and for a Linux Hub bundle.
It never signs a release, changes ``releases_dir``, or includes configuration,
database, credential, or runtime state.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tarfile
import tempfile
import zipfile


TARGET_FILES = {
    "linux-amd64": "agf-linux-amd64",
    "linux-arm64": "agf-linux-arm64",
    "darwin-arm64": "agf-darwin-arm64",
    "darwin-amd64": "agf-darwin-amd64",
    "windows-amd64": "agf-windows-amd64.exe",
}
PACKAGE_SCHEMA = 1
SAFE_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+~-]{0,63}$")
SAFE_COMMIT = re.compile(r"^[0-9a-f]{7,64}$")
SAFE_BUILD_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})$")


def fail(message: str) -> "NoReturn":
    raise SystemExit(f"test package failed: {message}")


def validate_metadata(version: str, commit: str, build_date: str) -> None:
    if not SAFE_VERSION.fullmatch(version) or ".." in version:
        fail(f"invalid version {version!r}")
    if not SAFE_COMMIT.fullmatch(commit.lower()):
        fail(f"invalid commit {commit!r}")
    if not SAFE_BUILD_DATE.fullmatch(build_date):
        fail(f"invalid build date {build_date!r}")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def copy_file(source: Path, destination: Path) -> None:
    if not source.is_file() or source.is_symlink():
        fail(f"expected regular file: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    destination.chmod(0o755 if os.access(source, os.X_OK) else 0o644)


def payload_manifest(root: Path) -> list[dict[str, object]]:
    files: list[dict[str, object]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(root).as_posix()
        if relative in {"manifest.json", "SHA256SUMS"}:
            continue
        if relative.startswith("/") or ".." in Path(relative).parts:
            fail(f"unsafe package path: {relative}")
        files.append({"path": relative, "size": path.stat().st_size, "sha256": sha256(path)})
    return files


def write_metadata(root: Path, *, version: str, commit: str, build_date: str, role: str, target: str | None, workflow: str, run_id: str) -> None:
    build_info = {
        "schema": PACKAGE_SCHEMA,
        "role": role,
        "target": target,
        "version": version,
        "commit": commit,
        "build_date": build_date,
        "workflow": workflow,
        "run_id": run_id,
    }
    # Write build-info before manifest generation so it is covered by both the
    # package manifest and SHA256SUMS.
    (root / "build-info.json").write_text(json.dumps(build_info, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    files = payload_manifest(root)
    manifest = {
        "schema": PACKAGE_SCHEMA,
        "role": role,
        "target": target,
        "version": version,
        "commit": commit,
        "build_date": build_date,
        "files": files,
    }
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    checksum_paths = sorted([item["path"] for item in files] + ["manifest.json"])
    (root / "SHA256SUMS").write_text(
        "".join(f"{sha256(root / path)}  {path}\n" for path in checksum_paths),
        encoding="utf-8",
    )


def write_readme(root: Path, *, role: str, target: str | None, version: str, commit: str, build_date: str) -> None:
    platform = target or "Linux Hub"
    lines = [
        "AgentFleet CI test package",
        "",
        f"Role: {role}",
        f"Target: {platform}",
        f"Version: {version}",
        f"Commit: {commit}",
        f"Build date: {build_date}",
        "",
        "This is an unsigned CI test bundle. It is not a production release,",
        "does not change a Hub releases_dir, and does not contain credentials,",
        "configuration, databases, or local runtime state.",
        "",
    ]
    if role == "agf":
        lines.extend(
            [
                "Node test flow:",
                "  1. Verify SHA256SUMS before installing the binary.",
                "  2. Put agf (agf.exe on Windows) in a user-controlled PATH directory.",
                "  3. Run: agf version, agf doctor, agf node install --dry-run.",
                "  4. Enroll with agf node init using a Hub-issued token.",
                "  5. Run agf heartbeat --once and record Hub node telemetry.",
                "  6. Exercise the installed AGY login, ACP, slot, resume, question,",
                "     approval, steer, cancel, quota, and upgrade gates from the test plan.",
                "",
                "The package is a raw executable, not a .pkg/.msi/.deb installer.",
                "Keep the previous executable, node.yaml, node.key, and AGY profiles",
                "for rollback. Do not use an unsigned curl download as bootstrap.",
            ]
        )
    else:
        lines.extend(
            [
                "Hub test flow:",
                "  1. Verify SHA256SUMS before extracting the archive.",
                "  2. Copy deploy/config.example.yaml and set data_dir and web_dir.",
                "  3. Run fleet-hub version and fleet-hub serve --config config.yaml.",
                "  4. Check /healthz and the Web UI, then enroll a test node.",
                "",
                "The Hub binary and web/ directory are a test deployment bundle;",
                "release_stage.py still stages only the five AGF node targets.",
            ]
        )
    (root / "README.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _tar_info(path: Path, root: Path) -> tarfile.TarInfo:
    relative = path.relative_to(root).as_posix()
    info = tarfile.TarInfo(relative)
    stat = path.stat()
    info.size = stat.st_size
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.mode = 0o755 if stat.st_mode & 0o111 else 0o644
    return info


def write_tar_gz(root: Path, archive: Path) -> None:
    with archive.open("wb") as raw:
        import gzip

        with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, filename="") as compressed:
            with tarfile.open(fileobj=compressed, mode="w") as tar:
                for path in sorted(p for p in root.rglob("*") if p.is_file()):
                    with path.open("rb") as handle:
                        tar.addfile(_tar_info(path, root), handle)


def write_zip(root: Path, archive: Path) -> None:
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as output:
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            relative = path.relative_to(root).as_posix()
            info = zipfile.ZipInfo(relative, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (0o755 if path.stat().st_mode & 0o111 else 0o644) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            output.writestr(info, path.read_bytes())


def make_package(*, source_root: Path, output_dir: Path, package_name: str, version: str, commit: str, build_date: str, role: str, target: str | None, workflow: str, run_id: str, archive_type: str, prepare) -> dict[str, object]:
    with tempfile.TemporaryDirectory(prefix=f".{package_name}.", dir=output_dir) as temporary:
        root = Path(temporary)
        prepare(root)
        copy_file(source_root / "LICENSE", root / "LICENSE")
        write_readme(root, role=role, target=target, version=version, commit=commit, build_date=build_date)
        write_metadata(root, version=version, commit=commit, build_date=build_date, role=role, target=target, workflow=workflow, run_id=run_id)
        archive = output_dir / f"{package_name}.tar.gz" if archive_type == "tar.gz" else output_dir / f"{package_name}.zip"
        if archive_type == "tar.gz":
            write_tar_gz(root, archive)
        else:
            write_zip(root, archive)
    archive_digest = sha256(archive)
    (archive.with_name(archive.name + ".sha256")).write_text(f"{archive_digest}  {archive.name}\n", encoding="utf-8")
    return {"name": archive.name, "sha256": archive_digest, "size": archive.stat().st_size, "role": role, "target": target}


def build_packages(args: argparse.Namespace) -> list[dict[str, object]]:
    dist_dir = args.dist_dir.resolve()
    output_dir = args.output_dir.resolve()
    web_dist = args.web_dist_dir.resolve() if args.web_dist_dir else None
    output_dir.mkdir(parents=True, exist_ok=True)
    validate_metadata(args.version, args.commit, args.build_date)
    for target, filename in TARGET_FILES.items():
        source = dist_dir / filename
        if not source.is_file() or source.stat().st_size == 0:
            fail(f"missing AGF target {target}: {source}")
    hub = dist_dir / "fleet-hub-linux-amd64"
    if not hub.is_file() or hub.stat().st_size == 0:
        fail(f"missing Hub binary: {hub}")
    if web_dist is None or not (web_dist / "index.html").is_file():
        fail(f"web dist with index.html is required: {web_dist}")

    packages: list[dict[str, object]] = []
    suffix = args.commit[:12]
    for target, filename in TARGET_FILES.items():
        package_name = f"agent-fleet-test-{args.version}-{suffix}-{target}"
        archive_type = "zip" if target == "windows-amd64" else "tar.gz"

        def prepare(root: Path, source=dist_dir / filename, target=target) -> None:
            copy_file(source, root / "bin" / ("agf.exe" if target == "windows-amd64" else "agf"))

        packages.append(make_package(source_root=source_root_for_license(args), output_dir=output_dir, package_name=package_name, version=args.version, commit=args.commit, build_date=args.build_date, role="agf", target=target, workflow=args.workflow, run_id=args.run_id, archive_type=archive_type, prepare=prepare))

    package_name = f"agent-fleet-test-{args.version}-{suffix}-hub-linux-amd64"

    def prepare_hub(root: Path) -> None:
        copy_file(hub, root / "bin" / "fleet-hub")
        for path in sorted(web_dist.rglob("*")):
            if path.is_file() and not path.is_symlink():
                copy_file(path, root / "web" / path.relative_to(web_dist))
        copy_file(Path(__file__).with_name("config.example.yaml"), root / "deploy" / "config.example.yaml")

    packages.append(make_package(source_root=source_root_for_license(args), output_dir=output_dir, package_name=package_name, version=args.version, commit=args.commit, build_date=args.build_date, role="hub", target="linux-amd64", workflow=args.workflow, run_id=args.run_id, archive_type="tar.gz", prepare=prepare_hub))
    return packages


def source_root_for_license(args: argparse.Namespace) -> Path:
    # The repository root is inferred from deploy/build_test_package.py and is
    # independent of the caller's current working directory.
    return Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist-dir", type=Path, required=True)
    parser.add_argument("--web-dist-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--build-date", required=True)
    parser.add_argument("--workflow", default="manual")
    parser.add_argument("--run-id", default="local")
    args = parser.parse_args()
    packages = build_packages(args)
    summary = {"schema": PACKAGE_SCHEMA, "version": args.version, "commit": args.commit, "build_date": args.build_date, "packages": packages}
    output = args.output_dir.resolve()
    (output / "test-packages.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    all_files = sorted(path for path in output.iterdir() if path.is_file())
    (output / "SHA256SUMS").write_text("".join(f"{sha256(path)}  {path.name}\n" for path in all_files if path.name != "SHA256SUMS"), encoding="utf-8")
    for package in packages:
        print(f"created {package['name']} sha256={package['sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
