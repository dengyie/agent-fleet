# DAG fixed-test receipt provenance implementation plan

> Agent workers execute the file responsibilities below in the existing feature worktree. Keep every execution and composition gate default-off.

**Goal:** Persist an authenticated, command-bound copy of the original NodeJournal terminal association in the existing Command receipt transaction, so publication and settlement can distinguish terminal authority from a status row or candidate DTO.

**Architecture:** NodeJournal exports only a validated terminal association from its own stable snapshot. NodeClient uploads that association alongside the existing result. The authenticated Node HTTP route passes the credential generation and association to the original Command writer. Optional reader-21 storage records both authentication provenance and the Node's journal attestation in the same transaction as terminal acceptance. A stored attestation is an authenticated Node statement, not independent Linux qualification or a physical stop verifier.

**Constraints:** Python 3.10+, existing SQLite/HTTP/NodeJournal, UTF-8 without BOM; no Run, provider event, parallel scheduler, inferred no-start, implicit execution gate or production migration. Terminal replay preserves the original receipt bytes. Unknown and incomplete proof retain occupancy. Schema installation uses the existing explicit, backed-up reader-21 migration.

## File and interface ownership

1. Node worker owns `fleet_core/workflow/dag_fixed_test_receipt.py`, `tools/platform/journal.py`, `tools/platform/node_client.py` and dedicated tests. Provide a strict bounded canonical `DagFixedTestJournalReceipt` with `payload()`, `canonical_bytes`, `receipt_digest`; `parse_dag_fixed_test_journal_receipt(raw: bytes)`; and `NodeJournal.terminal_receipt(command_id) -> dict | None`. The wire HTTP field is `journal_receipt`. Bind the existing journal association fields, its association digest, terminal journal state and SHA-256 of the exact canonical outer result. Export checks the primary row and side association together. No caller constructs authoritative journal history.
2. Hub worker owns optional provenance declarations in `workflow_fixed_test_schema.py`, a focused `workflow_fixed_test_receipt.py` reader/writer leaf, `command_repository.py`, `command_delivery_service.py`, `node_routes.py` and receipt tests. Add optional `journal_receipt=None` parameters. Verify authenticated owner, Node, current credential fingerprint, current command lease and exact signed request/result identity before persisting. Preserve original terminal replay, reject changed evidence, and never backfill authority from an unauthenticated status row. Provide `read_authenticated_fixed_test_receipt(connection, *, command: dict, context: DagAdmittedTestContext) -> DagFixedTestJournalReceipt` for downstream read-only consumers. Missing provenance fails closed.
3. Root owns delivery integration, settlement/control integration, final regression, review and documentation. Publication must reread the persisted provenance and signed command in its original writer. Resource release still additionally requires complete validated terminal closure and publication; provenance alone never settles or releases anything.

## Acceptance cycle

- [ ] Capture RED for missing exported journal association and missing persisted credential provenance.
- [ ] Implement strict codec and original-journal export; test damaged/missing side row, conflicting digest, running/unknown, one execution, restart replay and upload loss.
- [ ] Implement exact optional schema and original Command writer transaction; test valid authenticated receipt, absent/rotated credentials, mismatched command/context/boot/result, terminal duplicate, changed duplicate, deadline and injected write rollback.
- [ ] Verify predecessor migration/backup and ordinary Node/Command/v1 compatibility.
- [ ] Replace delivery's unavailable provenance guard with the bounded persisted reader; keep DTO-only and missing-provenance publication rejected.
- [ ] Run independent integration and Linux harness. Record Linux skips explicitly and keep production gates closed until its complete qualification evidence exists.

Run focused receipt tests, original NodeJournal/NodeClient/Command suites, reader-21 schema/migration/backup tests, Ruff, compilation, diff and encoding checks. Record actual results in the development references; do not sum overlapping selections.
