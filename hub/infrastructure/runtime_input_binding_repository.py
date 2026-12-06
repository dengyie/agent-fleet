"""Read original Codex launch/account/attachment authority without owning it.

The caller supplies ``read_runtime_input_binding_readonly(session_id, actor)``.
That source owns one consistent read-only snapshot of the original session,
account revision and currently retained writer attachment. It must neither
hydrate credentials nor acquire a writer, audit, repair, renew a lease or probe
the engine. Observations, transcripts and caller request bodies cannot be this
source. This adapter creates no account registry, database or native runtime.

The original owner must rotate the runtime generation whenever the turn,
account revision, workspace, engine or attachment changes, using the existing
runtime registry and writer fence. A snapshot value alone is not provenance;
only explicit trusted composition installs its source.
"""
from __future__ import annotations

from dataclasses import dataclass

from fleet_core.runtime_input import RuntimeInputError, runtime_target_digest
from hub.application.runtime_input_service import RuntimeInputBinding
from hub.domain.runtime_input import RuntimeInputScope, digest, identifier

CODEX_INPUT_VERSION = ('codex', 'codex-app-server', '0.160.0')


@dataclass(frozen=True, repr=False)
class RuntimeInputLaunchBinding:
    """Original owner's retained launch and exact current turn identity."""
    session_id: str
    machine_id: str
    attempt_id: str
    owner_id: str
    account_digest: str
    workspace_digest: str
    account_revision: str
    runtime_generation: str
    turn_digest: str
    runtime_protocol: str
    protocol_version: str
    attachment_identity: str

    def input_binding(self):
        # Keep private native turn IDs and attachment handles in the source.
        # The Hub receives only opaque identities, never a writable handle.
        RuntimeInputScope(self.owner_id, self.session_id, self.machine_id,
            self.attempt_id, True, False, '', '')
        return RuntimeInputBinding(session_id=self.session_id, machine_id=self.machine_id,
            attempt_id=self.attempt_id, target_digest=runtime_target_digest(
                machine_id=self.machine_id, session_id=self.session_id,
                attempt_id=self.attempt_id, account_digest=self.account_digest,
                workspace_digest=self.workspace_digest),
            account_digest=self.account_digest, workspace_digest=self.workspace_digest,
            authority_revision=self.account_revision, can_control=True,
            runtime_generation=self.runtime_generation, turn_digest=self.turn_digest,
            runtime_protocol=self.runtime_protocol, protocol_version=self.protocol_version,
            attachment_identity=self.attachment_identity)


@dataclass(frozen=True, repr=False)
class RuntimeInputAccountBinding:
    """Current original account owner, revision and readiness metadata."""
    owner_id: str
    machine_id: str
    account_digest: str
    revision: str
    ready: bool
    revoked: bool


@dataclass(frozen=True, repr=False)
class RuntimeInputWriterAttachment:
    """Current original writer attachment, scoped to the same launch/turn."""
    binding: RuntimeInputLaunchBinding
    attached: bool
    revoked: bool


@dataclass(frozen=True, repr=False)
class RuntimeInputBindingSnapshot:
    launch: RuntimeInputLaunchBinding
    account: RuntimeInputAccountBinding
    attachment: RuntimeInputWriterAttachment


class RuntimeInputBindingRepository:
    """Caller-owned read port; disabled/unsupported calls do not enter source."""

    def __init__(self, source=None, *, enabled=False):
        if type(enabled) is not bool:
            raise RuntimeInputError('invalid_runtime_input_policy')
        self.source, self.enabled = source, enabled

    def __call__(self, row, actor):
        if not self.enabled or row.get('agent_family') != CODEX_INPUT_VERSION[0]:
            return None
        if self.source is None:
            return None
        RuntimeInputScope(actor, row.get('session_id'), '', '', False, False, '', '')
        # Validate the original session before any source I/O, independently
        # of the service's admission checks. A copied/unsupported row cannot
        # turn this reader into a different family's account lookup.
        if (not row['session_id'].startswith('runner_')
                or not (type(row.get('managed')) in (bool, int) and row['managed'] == 1)
                or any(not identifier(row.get(key)) for key in ('machine_id', 'attempt_id'))
                or row.get('adoption_status') or row.get('launch_origin') == 'agf'
                or row.get('quarantined') or row.get('native_identity_revoked')
                or row.get('native_identity_state') != 'verified'
                or row.get('status') in {'closed', 'failed'}
                or row.get('current_state') not in {'running', 'thinking', 'tool_running',
                    'waiting_permission', 'waiting_input'}):
            return None
        try:
            snapshot = self.source.read_runtime_input_binding_readonly(row['session_id'], actor)
        except Exception:  # noqa: BLE001 -- caller-owned authority failures must fail closed
            raise RuntimeInputError('runtime_input_unavailable', 503) from None
        if type(snapshot) is not RuntimeInputBindingSnapshot:
            return None
        launch, account, attachment = snapshot.launch, snapshot.account, snapshot.attachment
        if (type(launch) is not RuntimeInputLaunchBinding
                or type(account) is not RuntimeInputAccountBinding
                or type(attachment) is not RuntimeInputWriterAttachment
                or type(attachment.binding) is not RuntimeInputLaunchBinding
                or launch.owner_id != actor or type(account.owner_id) is not str
                or account.owner_id != actor
                or any(getattr(launch, key) != row.get(key) for key in
                    ('session_id', 'machine_id', 'attempt_id'))
                or (CODEX_INPUT_VERSION[0], launch.runtime_protocol, launch.protocol_version)
                    != CODEX_INPUT_VERSION
                or type(account.ready) is not bool or account.ready is not True
                or type(account.revoked) is not bool or account.revoked is not False
                or type(attachment.attached) is not bool or attachment.attached is not True
                or type(attachment.revoked) is not bool or attachment.revoked is not False
                or not identifier(account.machine_id) or account.machine_id != launch.machine_id
                or not digest(account.account_digest)
                or account.account_digest != launch.account_digest
                or type(account.revision) is not str or account.revision != launch.account_revision
                or attachment.binding != launch):
            return None
        try:
            return launch.input_binding()
        except RuntimeInputError:
            return None
