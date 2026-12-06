"""Pure delegation contracts do not grant authority from model body or trace."""
from __future__ import annotations

from dataclasses import asdict, replace

import pytest

from fleet_core.delegation import (
    DelegationBudget,
    DelegationError,
    DelegationGrant,
    DelegationTraceLink,
    ScopedArtifactReference,
    parse_delegation_request,
    parse_parent_reply,
    parse_trace_link,
)
from fleet_core.workflow.contract_types import ArtifactReference
from hub.domain.agent_delegation import (
    ParentReplyBinding,
    RegisteredDelegationTarget,
    TrustedDelegationContext,
    authorize_delegation,
    authorize_parent_reply,
    revalidate_delegation,
)

OWNER, WORKSPACE = "owner@example.test", "workspace-a"
SOURCE, TARGET = "agent:source", "agent:target"
SAFE_MAX = 9007199254740991


def artifact():
    return {"owner_id": OWNER, "workspace_id": WORKSPACE, "artifact_id": "artifact-a",
        "sha256": "a" * 64, "size": 12}


def body():
    return {"client_token": "client-a", "source_ref": SOURCE, "target_ref": TARGET,
        "parent_task_ref": "task:parent", "instruction": "Investigate the supplied artifact.\n",
        "artifact_refs": [artifact()],
        "max_budget": {"max_tokens": 100, "max_model_requests": 2, "max_active_seconds": 30}}


def context(**changes):
    value = TrustedDelegationContext(owner_id=OWNER, source_agent_ref=SOURCE, workspace_id=WORKSPACE,
        parent_task_ref="task:parent", trace_id="trace:a", agent_path=(SOURCE,), source_authority_revision=4,
        trace_children=0, parent_cancelled=False, budget_available=DelegationBudget(500, 10, 300),
        source_authorized=True)
    return replace(value, **changes)


def target(**changes):
    value = RegisteredDelegationTarget(agent_ref=TARGET, owner_id=OWNER, workspace_id=WORKSPACE,
        kind="task", authority_revision=8)
    return replace(value, **changes)


def grant(**changes):
    value = DelegationGrant("grant:a", OWNER, SOURCE, TARGET, WORKSPACE, "delegate", 7, 200)
    return replace(value, **changes)


def admit(*, raw=None, ctx=None, registered=None, current_grant=None, revoked=False, now=100):
    return authorize_delegation(parse_delegation_request(body() if raw is None else raw),
        context=ctx or context(), target=registered or target(), grant=current_grant or grant(), revoked=revoked, now=now)


def test_fixed_request_preserves_original_typed_artifact_and_budget_without_io() -> None:
    request = parse_delegation_request(body())
    assert request.source_ref == SOURCE and request.target_ref == TARGET
    assert request.artifact_refs == (ScopedArtifactReference(OWNER, WORKSPACE, ArtifactReference("artifact-a", "a" * 64, 12)),)
    assert request.max_budget == DelegationBudget(100, 2, 30)
    admission = admit()
    assert admission.effective_budget == request.max_budget and admission.grant == grant()
    assert admission.grant.revision == 7 and admission.path == (SOURCE, TARGET)
    assert admission.delivery_channel == "task"
    assert admit(registered=target(kind="native")).delivery_channel == "prompt_queue"
    assert not hasattr(admission, "execute") and not hasattr(admission, "command")


@pytest.mark.parametrize("field", ["owner_id", "source_authorized", "grant", "grant_revision", "trace_id",
    "agent_path", "workspace_id", "command", "machine", "path", "delivery_channel", "schema_version"])
def test_model_body_cannot_add_authority_or_execution_fields(field) -> None:
    raw = body()
    raw[field] = "forged"
    with pytest.raises(DelegationError, match="invalid_delegation_request"):
        parse_delegation_request(raw)


@pytest.mark.parametrize("field", list(body()))
def test_request_requires_every_fixed_field(field) -> None:
    raw = body()
    raw.pop(field)
    with pytest.raises(DelegationError):
        parse_delegation_request(raw)


@pytest.mark.parametrize("raw", [None, [], (), "request", True])
def test_request_rejects_non_object(raw) -> None:
    with pytest.raises(DelegationError):
        parse_delegation_request(raw)


@pytest.mark.parametrize("field", ["client_token", "source_ref", "target_ref", "parent_task_ref"])
@pytest.mark.parametrize("value", [True, 1, "", "has space", "../source", "/tmp/a", "C:\\temp\\a", "x" * 129, "bad\0id"])
def test_request_references_are_bounded_opaque_identifiers(field, value) -> None:
    raw = body()
    raw[field] = value
    with pytest.raises(DelegationError):
        parse_delegation_request(raw)


@pytest.mark.parametrize("value", [None, 1, True, "", " \n", "bad\0text", "\ud800", "x" * 2001])
def test_instruction_is_bounded_utf8_text(value) -> None:
    raw = body()
    raw["instruction"] = value
    with pytest.raises(DelegationError):
        parse_delegation_request(raw)


def test_unicode_instruction_boundary_and_safe_integer_budget_are_exact() -> None:
    raw = body()
    raw["instruction"] = "😀" * 2000
    raw["max_budget"] = {"max_tokens": SAFE_MAX, "max_model_requests": 0, "max_active_seconds": SAFE_MAX}
    request = parse_delegation_request(raw)
    assert len(request.instruction.encode("utf-8")) == 8000
    assert request.max_budget.max_tokens == SAFE_MAX


@pytest.mark.parametrize("field", ["max_tokens", "max_model_requests", "max_active_seconds"])
@pytest.mark.parametrize("value", [True, False, -1, 1.0, "1", None, SAFE_MAX + 1, 10 ** 400])
def test_budget_rejects_inexact_or_unbounded_values(field, value) -> None:
    raw = body()
    raw["max_budget"][field] = value
    with pytest.raises(DelegationError):
        parse_delegation_request(raw)


@pytest.mark.parametrize("budget", [None, [], {"max_tokens": 1},
    {"max_tokens": 1, "max_model_requests": 1, "max_active_seconds": 0},
    {"max_tokens": 1, "max_model_requests": 1, "max_active_seconds": 1, "unlimited": True}])
def test_budget_has_one_exact_schema_and_finite_active_time(budget) -> None:
    raw = body()
    raw["max_budget"] = budget
    with pytest.raises(DelegationError):
        parse_delegation_request(raw)


@pytest.mark.parametrize("field,value", [("path", "/tmp/secret"), ("url", "https://example.test/a"),
    ("artifact_id", "../secret"), ("sha256", "x" * 64), ("sha256", "a" * 63),
    ("size", True), ("size", -1), ("size", SAFE_MAX + 1)])
def test_artifact_uses_original_typed_sha_and_never_paths(field, value) -> None:
    raw = body()
    raw["artifact_refs"][0][field] = value
    with pytest.raises(DelegationError):
        parse_delegation_request(raw)


@pytest.mark.parametrize("field", ["owner_id", "workspace_id"])
def test_artifact_scope_must_match_current_trusted_context(field) -> None:
    raw = body()
    raw["artifact_refs"][0][field] = "other"
    with pytest.raises(DelegationError, match="artifact_forbidden"):
        admit(raw=raw)


def test_artifact_collection_is_bounded_unique_and_immutable() -> None:
    raw = body()
    raw["artifact_refs"] = [artifact(), artifact()]
    with pytest.raises(DelegationError):
        parse_delegation_request(raw)
    raw["artifact_refs"] = [{**artifact(), "artifact_id": "artifact-" + str(index)} for index in range(17)]
    with pytest.raises(DelegationError):
        parse_delegation_request(raw)
    raw["artifact_refs"] = [{**artifact(), "artifact_id": "artifact-" + str(index)} for index in range(16)]
    request = parse_delegation_request(raw)
    raw["artifact_refs"][0]["sha256"] = "b" * 64
    assert request.artifact_refs[0].reference.sha256 == "a" * 64


@pytest.mark.parametrize("changes", [{"owner_id": "other"}, {"source_agent_ref": "agent:other"},
    {"workspace_scope": "workspace-b"}, {"target_agent_ref": "agent:other"}])
def test_directional_grant_requires_every_scope_dimension(changes) -> None:
    with pytest.raises(DelegationError, match="delegation_forbidden"):
        admit(current_grant=grant(**changes))


def test_forward_grant_never_authorizes_reverse_even_for_same_owner() -> None:
    raw = body()
    raw.update(source_ref=TARGET, target_ref=SOURCE)
    with pytest.raises(DelegationError, match="delegation_forbidden"):
        admit(raw=raw, ctx=context(source_agent_ref=TARGET, agent_path=(TARGET,)), registered=target(agent_ref=SOURCE))


@pytest.mark.parametrize("changes", [{"owner_id": "other"}, {"workspace_id": "other"},
    {"parent_task_ref": "task:other"}, {"source_authorized": False}])
def test_context_authority_is_required_even_when_model_source_matches(changes) -> None:
    with pytest.raises(DelegationError, match="delegation_forbidden"):
        admit(ctx=context(**changes))


@pytest.mark.parametrize("changes", [{"owner_id": "other"}, {"workspace_id": "other"}, {"agent_ref": "agent:other"}])
def test_registered_target_is_rechecked_independently_of_request_and_grant(changes) -> None:
    with pytest.raises(DelegationError, match="delegation_forbidden"):
        admit(registered=target(**changes))


@pytest.mark.parametrize("now", [200, 201])
def test_grant_expiry_is_exclusive(now) -> None:
    with pytest.raises(DelegationError, match="delegation_grant_expired"):
        admit(now=now)
    assert admit(now=199)


def test_revocation_and_parent_cancellation_fail_closed() -> None:
    with pytest.raises(DelegationError, match="delegation_revoked"):
        admit(revoked=True)
    with pytest.raises(DelegationError, match="delegation_parent_cancelled"):
        admit(ctx=context(parent_cancelled=True))


@pytest.mark.parametrize("value", [True, -1, 1.0, "1", SAFE_MAX + 1])
def test_current_time_is_exact_and_bool_safe(value) -> None:
    with pytest.raises(DelegationError):
        admit(now=value)


def test_depth_children_and_cycle_limits_have_exact_boundaries() -> None:
    accepted = admit(ctx=context(agent_path=("agent:root", "agent:middle", SOURCE), trace_children=15))
    assert len(accepted.path) - 1 == 3
    with pytest.raises(DelegationError, match="delegation_depth_exceeded"):
        admit(ctx=context(agent_path=("agent:root", "agent:a", "agent:b", SOURCE)))
    with pytest.raises(DelegationError, match="delegation_children_exceeded"):
        admit(ctx=context(trace_children=16))
    with pytest.raises(DelegationError, match="delegation_cycle"):
        admit(ctx=context(agent_path=(TARGET, SOURCE)))


@pytest.mark.parametrize("available", [DelegationBudget(99, 2, 30), DelegationBudget(100, 1, 30), DelegationBudget(100, 2, 29)])
def test_child_budget_cannot_exceed_any_parent_remaining_dimension(available) -> None:
    with pytest.raises(DelegationError, match="delegation_budget_exceeded"):
        admit(ctx=context(budget_available=available))


def test_budget_snapshot_and_request_digest_are_deterministic_without_reserving() -> None:
    raw = body()
    reversed_raw = dict(reversed(tuple(raw.items())))
    one, two = admit(raw=raw), admit(raw=reversed_raw)
    assert one.operation_ref == two.operation_ref and one.request_digest == two.request_digest
    assert context().budget_available == DelegationBudget(500, 10, 300)
    raw["instruction"] = "Different instruction"
    changed = admit(raw=raw)
    assert changed.operation_ref == one.operation_ref and changed.request_digest != one.request_digest


@pytest.mark.parametrize("change", ["revision", "expiry", "source_revision", "target_revision", "target_kind", "revoked", "cancelled"])
def test_dispatch_revalidates_frozen_authority_and_current_revoke(change) -> None:
    admission = admit()
    current_grant, ctx, registered, revoked = grant(), context(), target(), False
    if change == "revision":
        current_grant = grant(revision=8)
    if change == "expiry":
        current_grant = grant(expires_at=300)
    if change == "source_revision":
        ctx = context(source_authority_revision=5)
    if change == "target_revision":
        registered = target(authority_revision=9)
    if change == "target_kind":
        registered = target(kind="native")
    if change == "revoked":
        revoked = True
    if change == "cancelled":
        ctx = context(parent_cancelled=True)
    with pytest.raises(DelegationError):
        revalidate_delegation(admission, context=ctx, target=registered, current_grant=current_grant, revoked=revoked, now=101)


def test_dispatch_does_not_double_charge_budget_or_reapply_child_limit() -> None:
    admission = admit()
    revalidate_delegation(admission, context=context(budget_available=DelegationBudget(0, 0, 0), trace_children=16),
        target=target(), current_grant=grant(), revoked=False, now=101)
    with pytest.raises(DelegationError, match="delegation_grant_expired"):
        revalidate_delegation(admission, context=context(), target=target(), current_grant=grant(), revoked=False, now=200)


def reply_context():
    return context(source_agent_ref=TARGET, parent_task_ref="task:child", agent_path=(SOURCE, TARGET))


def reply_binding():
    return ParentReplyBinding(delegation_ref=admit().operation_ref, owner_id=OWNER, workspace_id=WORKSPACE,
        parent_task_ref="task:parent", child_task_ref="task:child", parent_agent_ref=SOURCE,
        child_agent_ref=TARGET, trace_id="trace:a", parent_cancelled=False)


def test_dedicated_parent_reply_does_not_create_reverse_grant() -> None:
    request = parse_parent_reply({"client_token": "reply-a", "delegation_ref": admit().operation_ref,
        "text": "Investigation complete.", "artifact_refs": [artifact()]})
    destination = authorize_parent_reply(request, context=reply_context(), binding=reply_binding())
    assert (destination.parent_agent_ref, destination.parent_task_ref) == (SOURCE, "task:parent")
    assert not hasattr(destination, "grant") and not hasattr(destination, "execute")
    raw = body()
    raw.update(source_ref=TARGET, target_ref=SOURCE, parent_task_ref="task:child")
    with pytest.raises(DelegationError, match="delegation_forbidden"):
        admit(raw=raw, ctx=reply_context(), registered=target(agent_ref=SOURCE))


@pytest.mark.parametrize("field", ["target_ref", "parent_task_ref", "source_ref", "grant", "command", "path"])
def test_parent_reply_has_no_client_selected_destination(field) -> None:
    raw = {"client_token": "reply-a", "delegation_ref": admit().operation_ref, "text": "Done", "artifact_refs": []}
    raw[field] = "forged"
    with pytest.raises(DelegationError):
        parse_parent_reply(raw)


@pytest.mark.parametrize("change", ["relation", "source", "owner", "workspace", "parent", "cancelled", "artifact", "path"])
def test_parent_reply_rechecks_original_relation_and_current_scope(change) -> None:
    raw = {"client_token": "reply-a", "delegation_ref": admit().operation_ref, "text": "Done", "artifact_refs": [artifact()]}
    ctx, binding = reply_context(), reply_binding()
    if change == "relation":
        raw["delegation_ref"] = "agd_wrong"
    if change == "source":
        ctx = context(source_agent_ref="agent:other", parent_task_ref="task:child", agent_path=("agent:other",))
    if change == "owner":
        binding = replace(binding, owner_id="other")
    if change == "workspace":
        binding = replace(binding, workspace_id="other")
    if change == "parent":
        binding = replace(binding, child_task_ref="task:other")
    if change == "cancelled":
        binding = replace(binding, parent_cancelled=True)
    if change == "artifact":
        raw["artifact_refs"][0]["workspace_id"] = "other"
    if change == "path":
        ctx = replace(reply_context(), agent_path=("agent:other", TARGET))
    with pytest.raises(DelegationError):
        authorize_parent_reply(parse_parent_reply(raw), context=ctx, binding=binding)


def trace_payload():
    return {"trace_id": "trace:a", "parent_ref": "task:parent", "operation_ref": admit().operation_ref,
        "session_ref": None, "command_id": None, "artifact_refs": [artifact()]}


def test_trace_is_strict_metadata_only_and_cannot_become_context() -> None:
    raw = trace_payload()
    trace = parse_trace_link(raw)
    assert isinstance(trace, DelegationTraceLink)
    assert trace.payload() == raw
    with pytest.raises(DelegationError, match="invalid_trusted_delegation_context"):
        authorize_delegation(parse_delegation_request(body()), context=trace,
            target=target(), grant=grant(), revoked=False, now=100)
    with pytest.raises(DelegationError, match="invalid_trusted_delegation_context"):
        authorize_delegation(parse_delegation_request(body()), context=asdict(context()),
            target=target(), grant=grant(), revoked=False, now=100)


@pytest.mark.parametrize("field", ["instruction", "text", "token", "path", "command", "state", "status", "source_authorized"])
def test_trace_rejects_body_credentials_and_executable_fields(field) -> None:
    raw = trace_payload()
    raw[field] = "forged"
    with pytest.raises(DelegationError):
        parse_trace_link(raw)


@pytest.mark.parametrize("changes", [{"source_authorized": 1}, {"parent_cancelled": 0}, {"trace_children": True},
    {"source_authority_revision": True}, {"trace_children": 17}, {"agent_path": [SOURCE]},
    {"agent_path": (TARGET,)}, {"agent_path": (SOURCE, SOURCE)}, {"agent_path": ([], SOURCE)},
    {"agent_path": ({"source": "forged"}, SOURCE)}])
def test_trusted_values_still_reject_malformed_internal_construction(changes) -> None:
    with pytest.raises(DelegationError):
        context(**changes)


@pytest.mark.parametrize("changes", [{"revision": True}, {"expires_at": 1.0}, {"expires_at": SAFE_MAX + 1},
    {"allowed_operation": "reply"}, {"allowed_operation": "session.control"}])
def test_grant_type_and_operation_are_fixed_even_for_internal_values(changes) -> None:
    with pytest.raises(DelegationError):
        grant(**changes)
