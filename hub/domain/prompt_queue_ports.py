"""Queue storage/issuance ports shared by the application and infrastructure."""
from __future__ import annotations

from collections.abc import Callable, Mapping
import sqlite3
from typing import Any, Protocol

from fleet_core.prompt_queue import QueueError, QueueMutation, QueueSubmission
from hub.domain.prompt_queue import CompletionEvidence, QueueScope

EnqueuePrompt = Callable[[sqlite3.Connection, QueueScope, str, str], Mapping[str, Any]]


class QueueSourceReleaseError(QueueError):
    """A source resource failed after the Supervisor transaction ended.

    ``committed`` records only the original Supervisor transaction outcome;
    None means its final commit/rollback state could not be established.
    It never proves that a native command executed or that a source settled.
    """

    def __init__(self, *, committed: bool | None):
        code = 'queue_source_release_failed' if committed is False else 'queue_source_release_unknown'
        super().__init__(code, 503)
        self.committed = committed


class PromptQueueStore(Protocol):
    def init(self) -> None: ...
    def submit(self, scope: QueueScope, submission: QueueSubmission) -> dict: ...
    def mutate(self, scope: QueueScope, mutation: QueueMutation) -> dict: ...
    def snapshot(self, scope: QueueScope) -> dict: ...
    def find_operation(self, scope: QueueScope, *, client_token: str | None = None,
                       request_id: str | None = None) -> dict: ...
    def history(self, scope: QueueScope, limit: int = 20, before: str | None = None) -> dict: ...
    def events(self, scope: QueueScope, after: str | None = None, limit: int = 100) -> dict: ...
    def promote(self, scope: QueueScope, evidence: CompletionEvidence,
                enqueue: EnqueuePrompt) -> dict | None: ...
    def reconcile(self, scope: QueueScope, evidence: CompletionEvidence) -> dict | None: ...
