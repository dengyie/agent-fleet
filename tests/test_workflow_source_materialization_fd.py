"""Descriptor-relative source materialization; no path is treated as authority."""
from __future__ import annotations

import asyncio
import io
import os
import stat
import tarfile
from pathlib import Path

import pytest
from test_workflow_source import git, repo_with_commit

from fleet_core.workflow.source import (
    SourceExporter,
    SourceExportError,
    _tree_hash,
    extract_source_stream_to_fd,
)
from hub.domain.workflow_contract_types import ArtifactReference, CodeRevisionReference
from hub.platform.artifacts import ArtifactStore


def source_fixture(tmp_path: Path):
    repo, base, _, _ = repo_with_commit(tmp_path)
    nested = repo / "pkg" / "tests"
    nested.mkdir(parents=True)
    (nested / "test_fixed.py").write_text("def test_fixed():\n    assert 42\n", encoding="utf-8")
    script = repo / "run-fixed.sh"
    script.write_bytes(b"#!/bin/sh\nexit 0\n")
    script.chmod(0o755)
    git(repo, "add", ".")
    git(repo, "update-index", "--chmod=+x", "run-fixed.sh")
    git(repo, "commit", "-qm", "fixed source")
    head, tree = git(repo, "rev-parse", "HEAD"), git(repo, "rev-parse", "HEAD^{tree}")
    store = ArtifactStore(tmp_path / "artifacts")
    exported = asyncio.run(SourceExporter(repo, store).export(
        "owner", "workspace", repository_id="repo-a", base_commit=base, head_commit=head, tree_id=tree))
    raw = store.read("owner", "workspace", exported.revision.source_bundle.artifact_id)
    return exported.revision, raw


def test_materializes_below_retained_directory_fd_and_keeps_fd_caller_owned(tmp_path: Path) -> None:
    revision, raw = source_fixture(tmp_path)
    destination = tmp_path / "retained"
    destination.mkdir(mode=0o700)
    descriptor = os.open(destination, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        assert extract_source_stream_to_fd(io.BytesIO(raw), descriptor, expected=revision, should_cancel=lambda: False) == (
            "pkg/tests/test_fixed.py", "run-fixed.sh", "src.txt")
        os.fstat(descriptor)
        assert (destination / "pkg" / "tests" / "test_fixed.py").read_text(encoding="utf-8").startswith("def test_fixed")
        assert stat.S_IMODE((destination / "run-fixed.sh").stat().st_mode) == 0o755
        assert stat.S_IMODE((destination / "src.txt").stat().st_mode) == 0o644
    finally:
        os.close(descriptor)


def test_materialization_refuses_reserved_entries_and_preserves_existing_files(tmp_path: Path) -> None:
    revision, raw = source_fixture(tmp_path)
    destination = tmp_path / "retained"
    destination.mkdir(mode=0o700)
    (destination / ".pytest_cache").mkdir()
    report = destination / ".fleet-workflow-results.xml"
    report.write_bytes(b"controller-owned")
    descriptor = os.open(destination, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as source, io.BytesIO() as rewritten:
            with tarfile.open(fileobj=rewritten, mode="w") as output:
                for member in source:
                    contents = source.extractfile(member).read() if member.isfile() else None
                    output.addfile(member, io.BytesIO(contents) if contents is not None else None)
                info = tarfile.TarInfo(".pytest_cache/should-not-write")
                info.size = 1
                output.addfile(info, io.BytesIO(b"x"))
            hostile = rewritten.getvalue()
        with pytest.raises(SourceExportError, match="unsupported_source_entry"):
            extract_source_stream_to_fd(io.BytesIO(hostile), descriptor, expected=revision, should_cancel=lambda: False)
        assert report.read_bytes() == b"controller-owned"
        assert not (destination / ".pytest_cache" / "should-not-write").exists()
        assert not (destination / "pkg").exists()
    finally:
        os.close(descriptor)


def test_materialization_cancellation_cleans_partial_tree_without_closing_descriptor(tmp_path: Path) -> None:
    revision, raw = source_fixture(tmp_path)
    destination = tmp_path / "retained"
    destination.mkdir(mode=0o700)
    descriptor = os.open(destination, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    calls = 0

    def cancel() -> bool:
        nonlocal calls
        calls += 1
        return calls > 2

    try:
        with pytest.raises(SourceExportError, match="source_cancelled"):
            extract_source_stream_to_fd(io.BytesIO(raw), descriptor, expected=revision, should_cancel=cancel)
        os.fstat(descriptor)
        assert tuple(destination.iterdir()) == ()
    finally:
        os.close(descriptor)


def test_materialization_rejects_symlinked_destination_component(tmp_path: Path) -> None:
    revision, raw = source_fixture(tmp_path)
    destination = tmp_path / "retained"
    destination.mkdir(mode=0o700)
    outside = tmp_path / "outside"
    outside.mkdir()
    (destination / "pkg").symlink_to(outside, target_is_directory=True)
    descriptor = os.open(destination, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        with pytest.raises(SourceExportError):
            extract_source_stream_to_fd(io.BytesIO(raw), descriptor, expected=revision, should_cancel=lambda: False)
        assert tuple(outside.iterdir()) == ()
    finally:
        os.close(descriptor)


def test_materialization_checks_cancellation_before_success_for_empty_source(tmp_path: Path) -> None:
    tree_id = _tree_hash([], 40)
    raw_buffer = io.BytesIO()
    manifest = (
        '{{"base_commit":"{}","entries":[],"head_commit":"{}",'
        '"repository_id":"repo-a","schema_version":1,"tree_id":"{}"}}'
    ).format("1" * 40, "2" * 40, tree_id).encode("utf-8")
    with tarfile.open(fileobj=raw_buffer, mode="w") as archive:
        info = tarfile.TarInfo(".fleet-source.json")
        info.size = len(manifest)
        archive.addfile(info, io.BytesIO(manifest))
    raw = raw_buffer.getvalue()
    revision = CodeRevisionReference(
        "repo-a", "1" * 40, "2" * 40, tree_id,
        ArtifactReference("source-package", "0" * 64, len(raw)),
    )
    destination = tmp_path / "retained"
    destination.mkdir(mode=0o700)
    descriptor = os.open(destination, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        with pytest.raises(SourceExportError, match="source_cancelled"):
            extract_source_stream_to_fd(io.BytesIO(raw), descriptor, expected=revision, should_cancel=lambda: True)
        assert tuple(destination.iterdir()) == ()
        os.fstat(descriptor)
    finally:
        os.close(descriptor)


def test_materialization_checks_cancellation_after_last_member(tmp_path: Path) -> None:
    revision, raw = source_fixture(tmp_path)
    destination = tmp_path / "retained"
    destination.mkdir(mode=0o700)
    descriptor = os.open(destination, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)

    def cancel_after_members() -> bool:
        return all((destination / path).is_file() and (destination / path).stat().st_size > 0 for path in (
            "pkg/tests/test_fixed.py", "run-fixed.sh", "src.txt"))

    try:
        with pytest.raises(SourceExportError, match="source_cancelled"):
            extract_source_stream_to_fd(io.BytesIO(raw), descriptor, expected=revision,
                                        should_cancel=cancel_after_members)
        assert tuple(destination.iterdir()) == ()
        os.fstat(descriptor)
    finally:
        os.close(descriptor)


def test_materialization_maps_callback_exception_and_cleans_partial_tree(tmp_path: Path) -> None:
    revision, raw = source_fixture(tmp_path)
    destination = tmp_path / "retained"
    destination.mkdir(mode=0o700)
    descriptor = os.open(destination, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    calls = 0

    def callback() -> bool:
        nonlocal calls
        calls += 1
        if calls >= 3:
            raise RuntimeError("cancel callback failed")
        return False

    try:
        with pytest.raises(SourceExportError, match="source_extract_failed"):
            extract_source_stream_to_fd(io.BytesIO(raw), descriptor, expected=revision, should_cancel=callback)
        assert tuple(destination.iterdir()) == ()
        os.fstat(descriptor)
    finally:
        os.close(descriptor)


def test_materialization_preserves_base_exception_and_cleans_partial_tree(tmp_path: Path) -> None:
    revision, raw = source_fixture(tmp_path)
    destination = tmp_path / "retained"
    destination.mkdir(mode=0o700)
    descriptor = os.open(destination, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    calls = 0

    class SimulatedExit(BaseException):
        pass

    def callback() -> bool:
        nonlocal calls
        calls += 1
        if calls >= 3:
            raise SimulatedExit("control exit")
        return False

    try:
        with pytest.raises(SimulatedExit, match="control exit"):
            extract_source_stream_to_fd(io.BytesIO(raw), descriptor, expected=revision, should_cancel=callback)
        assert tuple(destination.iterdir()) == ()
        os.fstat(descriptor)
    finally:
        os.close(descriptor)


def test_materialization_closes_duplicate_when_inheritable_setup_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    revision, raw = source_fixture(tmp_path)
    destination = tmp_path / "retained"
    destination.mkdir(mode=0o700)
    descriptor = os.open(destination, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    original = os.set_inheritable
    original_dup = os.dup
    duplicates: list[int] = []
    calls = 0

    def record_dup(fd: int) -> int:
        duplicate = original_dup(fd)
        duplicates.append(duplicate)
        return duplicate

    def fail_second(fd: int, inheritable: bool) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("inheritable setup failed")
        original(fd, inheritable)

    monkeypatch.setattr(os, "set_inheritable", fail_second)
    monkeypatch.setattr(os, "dup", record_dup)
    try:
        with pytest.raises(SourceExportError, match="source_extract_failed"):
            extract_source_stream_to_fd(io.BytesIO(raw), descriptor, expected=revision, should_cancel=lambda: False)
        assert tuple(destination.iterdir()) == ()
        os.fstat(descriptor)
        assert len(duplicates) == 2
        with pytest.raises(OSError):
            os.fstat(duplicates[1])
    finally:
        for duplicate in duplicates:
            try:
                os.close(duplicate)
            except OSError:
                pass
        os.close(descriptor)
