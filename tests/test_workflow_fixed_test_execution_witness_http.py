"""Original authenticated HTTP/writer bindings for execution witness evidence.

Registration, observation, admission, command claim, provider lifecycle and
NodeJournal come from the original authenticated fixture. Its L2 controller
ports do not establish live Linux confinement, physical-stop or settlement
authority. These tests establish immutable authenticated persistence only.
"""
from __future__ import annotations

import base64
import hashlib
import sqlite3
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from test_workflow_fixed_test_authenticated_node import (
    _assert_held,
    authenticated as authenticated,  # noqa: PLC0414 - pytest fixture export
)
from fleet_core.workflow.dag_fixed_test_execution_witness import (
    parse_dag_fixed_test_execution_witness,
    usage_scope_digest,
)
from fleet_core.workflow.dag_fixed_test_receipt import (
    DagFixedTestJournalReceipt, dag_fixed_test_association_digest,
)
from fleet_core.workflow.identity import canonical_json
from hub.infrastructure.command_repository import CommandRepositoryError
from hub.infrastructure.workflow_fixed_test_receipt import read_authenticated_fixed_test_receipt
from tests.test_workflow_dag_fixed_test_integration import NODE, OWNER
from tests.test_workflow_repository import WORKSPACE


_RECEIPTS = "/api/platform/v1/nodes/receipts"
_WITNESSES = "platform_fixed_test_execution_witnesses"
_RECEIPT_TABLES = (
    "platform_command_receipt_provenance", "platform_node_journal_receipts",
    "platform_fixed_test_closure_publications", _WITNESSES,
)


def _migrate(setup, tmp_path):
    value = setup.value
    assert value.workflows.migrate_workflow_fixed_test_execution_witness(
        enabled=True, artifact_root=value.artifacts.root,
        backup_root=tmp_path / "before-witness",
        fixed_test_command_public_key=setup.public_key,
        fixed_test_source_command_public_key=value.workflows.artifact_input_public_key,
    ) is True


def _capture(setup, monkeypatch):
    """Interrupt only transport, after the original provider sealed evidence."""
    value = setup.value
    captured = []
    original = value.transport.post_json

    def offline(url, body, headers):
        if url.endswith(_RECEIPTS) and body["command_id"] == setup.dispatch.command_id:
            captured.append((deepcopy(body), dict(headers)))
            raise ConnectionError("test captures original receipt before Hub acceptance")
        return original(url, body, headers)

    with monkeypatch.context() as patch:
        patch.setattr(value.transport, "post_json", offline)
        assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 0}
    body, headers = captured[-1]
    saved = value.runtime.journal.get(setup.dispatch.command_id)
    assert saved["state"] == "succeeded" and saved["receipt_pending"] is True
    assert setup.retained.events.count("pytest") == 1
    assert value.commands.get(setup.dispatch.command_id)["status"] == "leased"
    return SimpleNamespace(setup=setup, body=body, headers=headers)


@pytest.fixture
def candidate(authenticated, tmp_path, monkeypatch):
    # Migrate the complete database/artifact pair before execution. A pending
    # terminal receipt has a published closure artifact but no authenticated
    # Hub reference yet, so it is deliberately not a valid backup boundary.
    _migrate(authenticated, tmp_path)
    return _capture(authenticated, monkeypatch)


def _post(candidate, body=None, headers=None):
    return candidate.setup.app.test_client().post(
        _RECEIPTS,
        json=candidate.body if body is None else body,
        headers=candidate.headers if headers is None else headers,
    )


def _rows(setup, table):
    with setup.value.workflows.transaction(write=False) as connection:
        present = connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,),
        ).fetchone()
        if not present:
            return []
        return [dict(row) for row in connection.execute(
            f"SELECT * FROM {table} WHERE command_id=?", (setup.dispatch.command_id,),
        )]


def _snapshot(setup):
    return (
        setup.value.commands.get(setup.dispatch.command_id),
        {table: _rows(setup, table) for table in _RECEIPT_TABLES},
    )


def _identity_tamper(candidate, field, value):
    """Keep forged bytes parseable so Hub must reject the source binding.

    Recomputing public checksums here creates adversarial transport bytes only;
    it never issues retained authority or inserts a positive witness row.
    """
    body = deepcopy(candidate.body)
    parsed = parse_dag_fixed_test_execution_witness(base64.b64decode(
        body["execution_witness"]["witness_bytes"], validate=True,
    ))
    identity = replace(parsed.identity, **{field: value})
    forged = parsed.payload()
    for section in (forged, forged["physical_stop"], forged["provider_zero"]):
        section["identity"] = identity.payload()
    scope = usage_scope_digest(identity)
    forged["provider_zero"]["usage_scope_digest"] = scope
    forged["provider_zero"]["usage_snapshot_digest"] = hashlib.sha256(canonical_json({
        "scope_digest": scope, "architecture_id": "dag-fixed-test-no-provider",
        "architecture_revision": 1, "invocation_attempts": 0,
        "in_flight_invocations": 0, "boundary_closed": True,
    })).hexdigest()
    raw = canonical_json(forged)
    assert parse_dag_fixed_test_execution_witness(raw).canonical_bytes == raw
    body["execution_witness"].update(
        witness_bytes=base64.b64encode(raw).decode(),
        witness_digest=hashlib.sha256(raw).hexdigest(), witness_size=len(raw),
    )
    return body


def _writer_values(candidate):
    body = candidate.body
    witness, closure = body["execution_witness"], body["closure_publication"]
    return {
        "result": body["result"], "worker_id": body["worker_id"],
        "owner_id": OWNER, "node_id": NODE,
        "credential_fingerprint": candidate.setup.value.fingerprint,
        "credential_digest": hashlib.sha256(
            candidate.headers["X-Platform-Node-Credential"].encode(),
        ).hexdigest(),
        "journal_receipt": body["journal_receipt"],
        "execution_witness_bytes": base64.b64decode(witness["witness_bytes"], validate=True),
        "execution_witness_digest": witness["witness_digest"],
        "execution_witness_size": witness["witness_size"],
        "execution_witness_receipt_digest": witness["receipt_digest"],
        "closure_bytes": base64.b64decode(closure["closure_bytes"], validate=True),
        "closure_digest": closure["closure_digest"], "closure_size": closure["closure_size"],
        "source_receipt_digest": closure["source_receipt_digest"],
        "publication_state": closure["publication_state"],
    }


def test_reader23_original_success_without_witness_remains_compatible(authenticated, monkeypatch):
    original = _capture(authenticated, monkeypatch)
    body = deepcopy(original.body)
    body.pop("execution_witness", None)
    response = _post(original, body)
    assert response.status_code == 200, response.get_json()
    assert authenticated.value.commands.get(authenticated.dispatch.command_id)["status"] == "succeeded"
    assert len(_rows(authenticated, "platform_node_journal_receipts")) == 1
    assert len(_rows(authenticated, "platform_fixed_test_closure_publications")) == 1
    assert _rows(authenticated, _WITNESSES) == []
    _assert_held(authenticated)


def test_reader24_success_without_witness_is_rejected_and_keeps_original_pending(candidate):
    body = deepcopy(candidate.body)
    body.pop("execution_witness", None)
    before = _snapshot(candidate.setup)
    response = _post(candidate, body)
    assert response.status_code == 409, response.get_json()
    assert _snapshot(candidate.setup) == before
    _assert_held(candidate.setup)


def test_missing_original_node_witness_prevents_upload(candidate, monkeypatch):
    setup = candidate.setup
    with sqlite3.connect(setup.value.runtime.journal.path) as connection:
        connection.execute("DELETE FROM fixed_test_execution_witness WHERE command_id=?",
                           (setup.dispatch.command_id,))
    before = _snapshot(setup)
    uploads = []

    def unexpected_upload(*args, **kwargs):
        uploads.append((args, kwargs))
        return 503, {"ok": False}

    monkeypatch.setattr(setup.value.runtime.client, "_post", unexpected_upload)
    saved = setup.value.runtime.journal.get(setup.dispatch.command_id)
    assert setup.value.runtime.client._upload_receipt(setup.dispatch.command_id, {
        "status": saved["state"], "result": saved["result"],
    }) is False
    assert uploads == []
    assert setup.value.runtime.journal.get(setup.dispatch.command_id)["receipt_pending"] is True
    assert _snapshot(setup) == before
    _assert_held(setup)


@pytest.mark.parametrize("remove_closure", [False, True])
def test_http_witness_without_journal_receipt_is_rejected(candidate, remove_closure):
    body = deepcopy(candidate.body)
    del body["journal_receipt"]
    if remove_closure:
        del body["closure_publication"]
    before = _snapshot(candidate.setup)
    response = _post(candidate, body)
    assert response.status_code == 409, response.get_json()
    assert _snapshot(candidate.setup) == before


def test_registration_observation_drift_rejects_original_witness(candidate):
    setup = candidate.setup
    with setup.value.workflows.transaction() as connection:
        connection.execute(
            "UPDATE platform_fixed_test_qualification_observations "
            "SET issuer_id=? WHERE owner_id=? AND workspace_id=? AND registration_id=?",
            ("other-controller", OWNER, WORKSPACE, setup.registered.registration_id),
        )
    before = _snapshot(setup)
    response = _post(candidate)
    assert response.status_code == 409, response.get_json()
    assert _snapshot(setup) == before
    _assert_held(setup)


def test_registration_digest_drift_rejects_original_witness(candidate):
    setup = candidate.setup
    with setup.value.workflows.transaction() as connection:
        connection.execute(
            "UPDATE platform_fixed_test_sandbox_registrations "
            "SET registration_digest=? WHERE owner_id=? AND workspace_id=? AND registration_id=?",
            ("0" * 64, OWNER, WORKSPACE, setup.registered.registration_id),
        )
    before = _snapshot(setup)
    response = _post(candidate)
    assert response.status_code == 409, response.get_json()
    assert _snapshot(setup) == before
    _assert_held(setup)


def test_original_http_witness_binds_bearer_and_exact_retained_bytes(candidate):
    setup, body = candidate.setup, candidate.body
    envelope = body["execution_witness"]
    assert set(envelope) == {"witness_bytes", "witness_digest", "witness_size", "receipt_digest"}
    raw = base64.b64decode(envelope["witness_bytes"], validate=True)
    retained = setup.value.runtime.journal.fixed_test_execution_witness(setup.dispatch.command_id)
    assert raw == retained["witness_bytes"]
    assert envelope["witness_digest"] == retained["witness_digest"] == hashlib.sha256(raw).hexdigest()
    assert envelope["witness_size"] == retained["witness_size"] == len(raw)
    receipt = DagFixedTestJournalReceipt(**body["journal_receipt"])
    assert envelope["receipt_digest"] == retained["receipt_digest"] == receipt.receipt_digest
    parsed = parse_dag_fixed_test_execution_witness(raw)
    commitment = hashlib.sha256(candidate.headers["X-Platform-Node-Credential"].encode()).hexdigest()
    assert parsed.identity.credential_digest == commitment
    assert commitment != setup.value.fingerprint
    assert commitment != hashlib.sha256(
        candidate.headers["X-Platform-Node-Credential"].split(":", 1)[1].encode(),
    ).hexdigest()
    assert parsed.identity.source_receipt_digest != receipt.receipt_digest

    response = _post(candidate)
    assert response.status_code == 200, response.get_json()
    saved, = _rows(setup, _WITNESSES)
    assert (saved["witness_bytes"], saved["witness_digest"], saved["witness_size"], saved["receipt_digest"]) == (
        raw, envelope["witness_digest"], len(raw), receipt.receipt_digest,
    )
    assert saved["credential_digest"] == commitment
    assert saved["credential_fingerprint"] == setup.value.fingerprint
    assert (saved["owner_id"], saved["workspace_id"], saved["registration_id"], saved["observation_sequence"]) == (
        OWNER, WORKSPACE, setup.registered.registration_id, 1,
    )
    _assert_held(setup)


@pytest.mark.parametrize("substitution", ["salted_fingerprint", "secret_only", "wrong_bearer"])
def test_credential_commitment_cannot_be_substituted_in_parseable_witness(candidate, substitution):
    if substitution == "salted_fingerprint":
        commitment = candidate.setup.value.fingerprint
    elif substitution == "secret_only":
        commitment = hashlib.sha256(
            candidate.headers["X-Platform-Node-Credential"].split(":", 1)[1].encode(),
        ).hexdigest()
    else:
        commitment = hashlib.sha256(b"node-a:different-bearer").hexdigest()
    body = _identity_tamper(candidate, "credential_digest", commitment)
    # Caller fields cannot replace the commitment computed by authentication.
    body["credential_digest"] = commitment
    before = _snapshot(candidate.setup)
    response = _post(candidate, body)
    assert response.status_code == 409, response.get_json()
    assert _snapshot(candidate.setup) == before


def test_wrong_terminal_receipt_digest_is_a_writer_conflict(candidate):
    body = deepcopy(candidate.body)
    body["execution_witness"]["receipt_digest"] = "0" * 64
    before = _snapshot(candidate.setup)
    response = _post(candidate, body)
    assert response.status_code == 409, response.get_json()
    assert _snapshot(candidate.setup) == before


@pytest.mark.parametrize("mutation", [
    "missing_field", "extra_field", "bad_base64", "bad_witness_digest",
    "malformed_receipt_digest", "bad_size", "bool_size", "noncanonical_base64",
    "null", "array", "empty_bytes", "oversized_bytes", "uppercase_digest",
])
def test_http_witness_envelope_is_strict_and_bounded(candidate, mutation):
    body = deepcopy(candidate.body)
    envelope = body["execution_witness"]
    if mutation == "missing_field":
        del envelope["witness_size"]
    elif mutation == "extra_field":
        envelope["unknown"] = True
    elif mutation == "bad_base64":
        envelope["witness_bytes"] = "%%%"
    elif mutation == "bad_witness_digest":
        envelope["witness_digest"] = "0" * 64
    elif mutation == "malformed_receipt_digest":
        envelope["receipt_digest"] = "not-a-sha256"
    elif mutation == "bad_size":
        envelope["witness_size"] += 1
    elif mutation == "bool_size":
        envelope["witness_size"] = True
    elif mutation == "noncanonical_base64":
        envelope["witness_bytes"] += "\n"
    elif mutation == "null":
        body["execution_witness"] = None
    elif mutation == "array":
        body["execution_witness"] = []
    elif mutation == "empty_bytes":
        envelope["witness_bytes"] = ""
    elif mutation == "oversized_bytes":
        envelope["witness_bytes"] = base64.b64encode(b"x" * 24577).decode()
    else:
        envelope["witness_digest"] = envelope["witness_digest"].upper()
    before = _snapshot(candidate.setup)
    response = _post(candidate, body)
    assert response.status_code == 400, response.get_json()
    assert _snapshot(candidate.setup) == before


@pytest.mark.parametrize("field", ["context_digest", "request_digest", "association_digest"])
def test_wrong_original_receipt_binding_is_rejected_without_writes(candidate, field):
    body = deepcopy(candidate.body)
    receipt = body["journal_receipt"]
    receipt[field] = "0" * 64
    if field != "association_digest":
        receipt["association_digest"] = dag_fixed_test_association_digest(receipt)
        body["execution_witness"]["receipt_digest"] = DagFixedTestJournalReceipt(**receipt).receipt_digest
    before = _snapshot(candidate.setup)
    response = _post(candidate, body)
    assert response.status_code == 409, response.get_json()
    assert _snapshot(candidate.setup) == before


@pytest.mark.parametrize("identity_field", [
    "source_receipt_digest", "closure_digest", "qualification_digest",
    "context_digest", "command_digest", "args_hash", "execution_result_digest",
])
def test_parseable_witness_with_wrong_source_binding_is_rejected(candidate, identity_field):
    before = _snapshot(candidate.setup)
    body = _identity_tamper(candidate, identity_field, "0" * 64)
    response = _post(candidate, body)
    assert response.status_code == 409, response.get_json()
    assert _snapshot(candidate.setup) == before


def test_wrong_result_and_closure_are_rejected_without_writes(candidate):
    before = _snapshot(candidate.setup)
    body = deepcopy(candidate.body)
    body["result"]["result"]["test_result"]["passed"] = False
    response = _post(candidate, body)
    assert response.status_code == 409, response.get_json()
    assert _snapshot(candidate.setup) == before

    body = deepcopy(candidate.body)
    closure = body["closure_publication"]
    closure["source_receipt_digest"] = "0" * 64
    response = _post(candidate, body)
    assert response.status_code == 409, response.get_json()
    assert _snapshot(candidate.setup) == before


def test_exact_replay_is_idempotent_and_missing_witness_is_not_repaired(candidate):
    setup = candidate.setup
    accepted = _post(candidate)
    assert accepted.status_code == 200, accepted.get_json()
    saved, = _rows(setup, _WITNESSES)
    accepted_snapshot = _snapshot(setup)
    setup.value.clock.now += 1
    replay = _post(candidate)
    assert replay.status_code == 200, replay.get_json()
    assert _rows(setup, _WITNESSES) == [saved]
    assert _snapshot(setup) == accepted_snapshot

    with setup.value.workflows.transaction() as connection:
        connection.execute(f"DELETE FROM {_WITNESSES} WHERE command_id=?",
                           (setup.dispatch.command_id,))
    missing = _post(candidate)
    assert missing.status_code == 409, missing.get_json()
    assert _rows(setup, _WITNESSES) == []
    _assert_held(setup)


@pytest.mark.parametrize("table,operation,column", [
    ("platform_command_receipt_provenance", sqlite3.SQLITE_INSERT, None),
    ("platform_node_journal_receipts", sqlite3.SQLITE_INSERT, None),
    ("platform_fixed_test_closure_publications", sqlite3.SQLITE_INSERT, None),
    (_WITNESSES, sqlite3.SQLITE_INSERT, None),
    ("platform_commands", sqlite3.SQLITE_UPDATE, "result"),
])
def test_witness_and_original_receipt_rows_rollback_as_one_writer_unit(candidate, monkeypatch, table, operation, column):
    setup = candidate.setup
    before = _snapshot(setup)
    rejected = []
    original_connect = setup.value.commands._connect

    def connect():
        connection = original_connect()

        def deny(action, name, field, database, trigger):
            del database, trigger
            if action == operation and name == table and (column is None or field == column):
                rejected.append(name)
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        connection.set_authorizer(deny)
        return connection

    with monkeypatch.context() as patch:
        patch.setattr(setup.value.commands, "_connect", connect)
        response = _post(candidate)
    assert response.status_code >= 400, response.get_json()
    assert rejected == [table]
    assert _snapshot(setup) == before
    _assert_held(setup)


def test_current_credential_rotation_cannot_rebind_or_rewrite_original_witness(candidate):
    setup = candidate.setup
    accepted = _post(candidate)
    assert accepted.status_code == 200, accepted.get_json()
    saved, = _rows(setup, _WITNESSES)
    platform = setup.app.extensions["fleet"]["platform_repository"]
    rotated = platform.provision_node_credential(OWNER, NODE, secret="r" * 40)
    old = _post(candidate)
    assert old.status_code in {401, 403}, old.get_json()
    new_headers = dict(candidate.headers)
    new_headers["X-Platform-Node-Credential"] = rotated["credential"]
    new = _post(candidate, headers=new_headers)
    assert new.status_code == 409, new.get_json()
    assert _rows(setup, _WITNESSES) == [saved]
    with setup.value.workflows.transaction() as connection:
        receipt = read_authenticated_fixed_test_receipt(
            connection, command=setup.value.commands.get(setup.dispatch.command_id),
            context=setup.dispatch.context,
        )
    assert receipt.receipt_digest == saved["receipt_digest"]


def test_rotation_between_http_auth_and_writer_is_rechecked(candidate, monkeypatch):
    setup = candidate.setup
    service = setup.app.extensions["fleet"]["services"]["platform_delivery"]
    original = service.receipt
    attempts = []

    def rotate_after_auth(*args, **kwargs):
        assert kwargs["credential_fingerprint"] == setup.value.fingerprint
        setup.app.extensions["fleet"]["platform_repository"].provision_node_credential(
            OWNER, NODE, secret="r" * 40,
        )
        attempts.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "receipt", rotate_after_auth)
    before = _snapshot(setup)
    response = _post(candidate)
    assert attempts == [True]
    assert response.status_code == 409, response.get_json()
    assert _snapshot(setup) == before


@pytest.mark.parametrize("field,replacement", [
    ("credential_digest", None),
    ("execution_witness_digest", "0" * 64),
    ("execution_witness_receipt_digest", "0" * 64),
    ("execution_witness_size", True),
    ("execution_witness_size", 1),
    ("execution_witness_bytes", b"{}"),
    ("journal_receipt", None),
])
def test_direct_original_writer_revalidates_witness_without_http(candidate, field, replacement):
    values = _writer_values(candidate)
    values[field] = replacement
    before = _snapshot(candidate.setup)
    with pytest.raises(CommandRepositoryError, match="workflow_fixed_test_"):
        candidate.setup.value.commands.record_receipt(
            candidate.body["command_id"], candidate.body["status"], **values,
        )
    assert _snapshot(candidate.setup) == before
