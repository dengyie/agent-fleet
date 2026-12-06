"""Internal runner-bound delegation orchestration; no route/tool registration.

The private entry points participate in the source-owned original Task writer.
They do not authenticate a caller, admit a profile, or promise runtime hard
budget enforcement. Public exposure requires those later capabilities.
"""
from fleet_core.delegation import opaque_reference, parse_delegation_request
from hub.infrastructure.agent_delegation_repository import AgentDelegationRepository
from hub.infrastructure.task_repository import SqliteTaskRepository


class AgentDelegationService:
    """Narrow participant owned by the fixed Task runner source adapter."""

    def __init__(self, repository: AgentDelegationRepository, task_repository: SqliteTaskRepository):
        self.repository = repository
        self.tasks = task_repository

    @staticmethod
    def _parse_request(raw):
        return parse_delegation_request(raw)

    @staticmethod
    def _parse_token(client_token):
        return opaque_reference(client_token)

    def _submit_in_transaction(self, request, *, source, connection):
        return self.repository.submit_task(request, source=source, task_repository=self.tasks,
            connection=connection)

    def _find_in_transaction(self, client_token, *, source, connection):
        return self.repository.find_original_token(client_token, source=source, connection=connection)

    def _release_unstarted(self, operation_ref, *, machine, attempt_ref, nonce):
        """Recover only the original cancellation proof from its retained lease."""
        return self.repository.release_unstarted_for_retained_attempt(operation_ref,
            machine=machine, attempt_ref=attempt_ref, nonce=nonce)
