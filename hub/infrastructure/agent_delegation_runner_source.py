"""Call-scoped adapter for the original Runner credential and Task authority.

No source handle is minted or retained. Every call reuses hub.auth's original
credential verification and derives the source inside one original Task writer.
There is deliberately no HTTP route, main-assistant bridge or model tool here.
"""
from fleet_core.delegation import DelegationError
from hub.application.agent_delegation_service import AgentDelegationService
from hub.auth import (
    CredentialStoreUnavailable,
    extract_runner_identity,
    runner_request_context_available,
)


class TaskRunnerDelegationAdapter:
    """Fixed original-auth adapter; owner/machine/source cannot come from args."""

    def __init__(self, service: AgentDelegationService):
        self.service = service

    @staticmethod
    def _authenticated_machine():
        if not runner_request_context_available():
            raise DelegationError('delegation_runner_unsupported')
        try:
            identity = extract_runner_identity()
        except CredentialStoreUnavailable:
            raise DelegationError('delegation_runner_credentials_unavailable') from None
        if identity is None:
            raise DelegationError('delegation_runner_unsupported')
        return identity[0]

    def submit(self, raw, *, attempt_ref, nonce):
        machine = self._authenticated_machine()
        request = self.service._parse_request(raw)
        with self.service.repository._runner_transaction(machine=machine, attempt_ref=attempt_ref,
                nonce=nonce) as (connection, source):
            result = self.service._submit_in_transaction(request, source=source, connection=connection)
        return result

    def find_original(self, client_token, *, attempt_ref, nonce):
        machine = self._authenticated_machine()
        token = self.service._parse_token(client_token)
        with self.service.repository._runner_transaction(machine=machine, attempt_ref=attempt_ref,
                nonce=nonce) as (connection, source):
            result = self.service._find_in_transaction(token, source=source, connection=connection)
        return result

    def release_unstarted(self, operation_ref, *, attempt_ref, nonce):
        """Append/replay only an original proved-unstarted receipt.

        Unlike submit/find, recovery accepts an expired or cancelled source
        Task, so the repository must authenticate the retained original lease
        row and nonce inside the writer on every call.
        """
        machine = self._authenticated_machine()
        return self.service._release_unstarted(operation_ref, machine=machine,
            attempt_ref=attempt_ref, nonce=nonce)
