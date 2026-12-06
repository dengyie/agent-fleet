# Native Agent session HTTP contract

This document defines the operator-facing HTTP contract for native Agent
sessions. The browser uses the public Hub API only; it does not invoke a local
CLI, read node files, or call main-assistant management RPCs. Authentication
uses the existing operator or administrator account identity. Runner, machine,
and ingest credentials do not authorize these routes.

Session metadata and event fields remain the existing public DTOs. Responses do
not expose node paths, credentials, signed command payloads, or native database
details. Errors use the shared bounded shape with a stable `error` code and
request ID.

## Local interactive `agf` sessions

[The local CLI contract](native-cli-api.md) adds sessions named
`runner_<machine-hash16>_cli_<hex32>` to the existing directory and event APIs.
There is no browser endpoint for an executable, shell string, terminal stdin,
native path or arbitrary PID. Operator/account authorization, ordinary-message
idempotency and signed Supervisor receipts retain their existing boundaries.

Interactive provenance is projected from persisted events in Hub ingestion
order: `launch_origin="agf"`, `terminal_kind="pty"|"conpty"` and
`native_identity_state="unknown"|"pending"|"verified"|"unbound"`. A namespace
or family label alone does not confer authority. Active interactive sessions
reject ordinary follow-up as `session_busy`; a missing exact identity rejects it
as `native_session_unbound`. A completed Claude/Pi terminal can use the existing
message API only after exact native identity, capture readiness and Supervisor
ownership are established. Codex new interactive sessions currently lack an
exact ID handshake; ZCode/Hermes interactive sessions lack binding adapters.
Their message delivery remains unavailable. Previously verified Runner
continuation and the independent ZCode desktop bridge retain their contracts.

The local `--session-id` launch option is reserved and currently refuses
execution. `agf agy` now submits an explicitly account-bound native task through
the public HTTP API and streams retained events using Hub cursors. It reuses the
existing Agy ACP worker and website permission-answer channel; it does not
start a second local ACP/TTY session. Interactive PTY sessions do not gain `answer_native_request`.

PTY/ConPTY output is a redacted `source_record` with best-effort capture quality,
never an inferred `assistant_message`. Verified native JSONL produces the usual
message/tool DTOs; private exact bindings route archive synchronization into the
same Fleet session. Source-byte row identity and durable Hub event receipts
deduplicate replay after a node checkpoint failure. Clients still identify
events by the Hub ingestion cursor, not vendor sequence, timestamps or text.
See the CLI contract for terminal-line limits, native-read budgets and offline
replay; lack of a confirmed upload is not proof of an empty conversation.

Session repository schema **7** atomically upgrades schema 6 with
`launch_origin`, `launch_origin_cursor`, `terminal_kind`, `terminal_kind_cursor`,
`native_identity_state` and `native_identity_state_cursor`. Old rows default to
unknown identity and receive no new authority. Invalid prior column shapes,
out-of-range stored values/cursors and future schema versions fail closed;
failed migration rolls back additions and the version update. Provenance
ordering uses Hub cursors so replayed older start metadata cannot revoke or
invent newer evidence. This does not add another command queue or event store.

The P0 durable prompt queue is implemented on the feature branch
`codex/agent-workbench-prompt-queue` behind `prompt_queue_enabled` and
`prompt_queue_dispatch_enabled` (both default to false). It shares the
Supervisor command database and execution lane: saving an item is not a native
turn, `accepted`/`appended` receipts do not prove completion, and only a
command-bound v1 completion envelope can release the slot. The implementation
adds encrypted bodies, CAS mutations, actor-scoped lookup, unknown barriers,
and legacy direct compatibility for sessions with no queue participation
record. Its currently verified node family is the explicit-account AGY ACP
fixture; see the [P0 acceptance record](testing/prompt-queue-acceptance.md).
There is no production deployment or real vendor pilot evidence for this
branch.

## Ordinary message delivery

### Gated current-turn input

The feature branch adds a separate native-input contract at checkpoint
`31eba45`. It does not change ordinary messages into current-turn steering.
All native-input and family gates default to false; production composition
has no original account/workspace binding reader, so the presence of the
routes cannot enable a real native write. See the
[native control acceptance boundary](development/agent-workbench/native-control-acceptance.md).

When the native-input service is explicitly assembled, authenticated session
detail may include `runtime_input` with exactly `available`, `capabilities`,
`runtime_generation` and `reason_code`. Unavailable capability has an empty
capability list and null generation. The generation is an opaque
`rig_` plus 64 lowercase hex characters, not a native turn identifier.

`POST /api/sessions/<session_id>/steering` accepts exactly
`{client_token, text, expected_runtime_generation}`. Text is bounded to
1–2000 Unicode characters and 8000 UTF-8 bytes. The independent
`POST /api/sessions/<session_id>/interrupt` accepts exactly
`{client_token, expected_runtime_generation}`. Native protocol methods,
parameters, thread/turn IDs, paths, PIDs and arbitrary actions are rejected.
Both routes require current operator/source/account authority and return
HTTP 202 with `{receipt, request_id}`. The top-level request ID identifies
the HTTP attempt; `receipt.request_id` is the durable `ri_` operation ID.

The receipt contains `request_id`, `command_id`, `session_id`, `operation`,
`runtime_generation`, `created_s`, `state`, `reason_code`, `writer_blocked`
and `replayed`. An interrupt outcome also carries `completion_observed`.
States are `pending`, `accepted`, `rejected` or `unknown`. Accepted proves
native acknowledgement only. A matching foreground completion, completed
registered children and verified writer release are separate evidence.
First outcome is immutable; later uncertainty cannot replace accepted.
The initial implementation admits at most one unresolved operation per
session, including interruption, and conservatively fences rejected results.

Recovery uses only
`POST /api/sessions/<session_id>/runtime-input/operations/lookup` with exactly
`{client_token}`. This POST is read-only: it queries the original source-owned
operation without issuing a command or replaying input. Tokens stay out of
URLs and query strings. All native-control successes, errors and unavailable
paths use `Cache-Control: no-store`.

The Supervisor uses its separate machine authentication for bounded runtime
observations, dispatch authorization and outcomes. A dispatch permit binds
the original signed command, actor-authorized target and generation and
expires within two seconds and before command expiry. The node verifies it
again at the original mailbox's native write boundary. This is an explicit
remote lease window, not an atomic cross-process revocation guarantee.
Unknown results never automatically replay, queue, switch account or move
to a replacement runtime. Frontend checkpoints are `79a2f74`/`06b41a2`;
explicit fallback is `eec27ba`, and owned observation/completion publication
is `fa39f58`. These local checkpoints do not supply the missing production
account/workspace binding reader or real-family acceptance.

A user may explicitly convert an original rejected **steer** into one queue
item using `POST /api/sessions/<session_id>/runtime-input/<request_id>/queue-fallback`,
with exactly `{client_token}` and a fresh token. The Hub rechecks the original
actor/session/account/workspace/attempt binding and independent current queue
authority, decrypts the original authenticated body within seven days, and
creates the queue item, audit association and exact rejected-lane release in
one original command-database transaction. Accepted, pending, unknown and
interrupt operations cannot use this route. A competing fallback token cannot
create a second item. An unresolved runtime lane also blocks ordinary fresh
queue submissions; recovering a known queue token remains read-only.

The response is HTTP 202 with `{receipt,queue,replayed,request_id}`. The original
native receipt stays rejected; the separate queue metadata is exactly
`{item_id,state,command_id,revision}`. Recovery uses only the dedicated
`POST .../queue-fallback/lookup` with the original fallback token (HTTP 200),
without body hydration, current runtime replay, key access or queue service
maintenance. Missing lookup returns 404; the browser may offer an explicit
same-token retry, but never sends it automatically. The journal freezes the
parent native request plus the new token before the business POST and isolates
them by origin/account/session across tabs.

`POST /api/sessions/<session_id>/messages` accepts an ordinary user turn:

```json
{
  "text": "Continue reviewing the failing tests.",
  "client_token": "browser-operation-7e83"
}
```

`client_token` is optional for compatibility with existing `{ "text" }`
callers. When supplied, it must be a non-empty string of at most 128
characters, with no surrounding whitespace or ASCII control characters. A
present `null`, empty, or invalid token returns 400 `invalid_client_token`.
Text must be 1–2000 characters after the existing control-payload validation;
invalid or oversized text returns 400 `invalid_message`.

The Hub binds the token to the authenticated operator, session, operation
(`append_user_turn`), and canonical validated payload. It stores a token digest
and content digest with the existing Supervisor command in the same SQLite
`BEGIN IMMEDIATE` transaction. The raw token and message body are not copied to
the idempotency record. An exact retry returns the original command ID and its
current status; it never enqueues a second command. This is also the recovery
path after a lost HTTP response, so no separate token-lookup endpoint is
needed. A client recovering after refresh must retain and replay the original
text and token.

Successful admission returns HTTP 202:

```json
{
  "session_id": "sess_abc123",
  "command_id": "cmd_0123456789abcdef0123456789abcdef",
  "status": "queued"
}
```

`status` reflects the current outbox or receipt state. A 202 confirms Hub
admission only; it does not confirm Agent application or completion. The
returned `command_id` can be used with the existing operator command-receipt
API, and later transcript events remain the evidence of Agent output.

The token is globally unique within this message-operation store. Reusing it
with a different operator, session, operation, or canonical text returns 409
`idempotency_conflict`. The response contains no original command ID, body,
token, or receipt. A failed, rejected, or expired command is still the original
operation: replay returns that same terminal status. A new intentional send
requires a new token.

First-time admission rechecks current session and adoption authorization.
Revocation prevents a new message from being queued and returns 409
`adoption_revoked`. An exact retry by the same operator may recover a command
accepted before revocation; that path reads its receipt and does not enqueue.
Unauthenticated callers receive the existing 401 response. Store failures
return a bounded 503; they never include SQLite paths or exception text.

Interactive question answers keep their existing, separate
`request_id`/`client_token` protocol with `selected` and/or `text`. They are not
stored as ordinary message operations and retain their current reservation and
reconciliation behavior.

## Native ACP permission answers

A live, owned Agy ACP worker can emit a validated `interaction_request`:

```json
{
  "kind": "interaction_request",
  "payload": {
    "request_id": "agy_4f6e168ed6a51a9b9b73f661599a0eb3",
    "question_type": "single",
    "prompt": "Run the test command?",
    "options": [
      {"id": "option_0", "label": "Allow once"},
      {"id": "option_1", "label": "Reject once"}
    ],
    "allow_custom": false,
    "delivery": "native_permission"
  }
}
```

The marker is additive. It allows only `single`/`confirm`, at least one offered
option and no custom answer. The browser checks `answer_native_request` in the
session's `allowed_actions`; ordinary questions continue to check
`append_user_turn`. A family label alone cannot enable native answers. Capture
enables this channel only after a managed structured worker persists explicit
`runtime_protocol="acp"` and `interactive_questions=true` metadata. Hub admission
also checks current owned Runner authority, ACP evidence, the capability and
nonterminal session state.

Answer using the existing question endpoint, preserving the token on retries:

```http
POST /api/sessions/<session_id>/messages
Content-Type: application/json
```

```json
{
  "request_id": "agy_4f6e168ed6a51a9b9b73f661599a0eb3",
  "client_token": "permission-response-b928",
  "selected": "option_0"
}
```

A one-element `selected` array is also accepted. Empty text is compatible with
the existing question form; nonempty text or multiple selections returns 400
`invalid_interaction_answer`. The Hub reserves this exact question/answer/token
and authenticated operator before creating one signed `answer_native_request`
command. Its payload contains only the public request ID and one public option
ID. It never appends a new user turn. The general `/control` endpoint rejects
direct native-answer dispatch with 409 `session_action_unavailable` so callers
cannot bypass the question reservation.

Terminal reconnects can read current pending questions with
`GET /api/sessions/<session_id>/interactions`. The authenticated operator,
managed/control authority and original personal AGY account are revalidated.
The response is `{ok:true,session_id,interactions:[...]}` with at most 32 public
request payloads, ordered by sequence and request ID. Closed/failed sessions
return an empty list. Answered/reserved questions are excluded; native RPC
IDs, answer reservations and client tokens are never returned. The bounded
lookup uses `(session_id,status,sequence,request_id)` on `interaction_requests`.

`POST /api/sessions/<session_id>/control` accepts an optional `client_token`
for `cancel_attempt`, `operator_requested`, no payload. The existing signed
outbox deduplicates by authenticated actor/session/token. Retrying the same
cancel after HTTP response loss recovers its command ID. Other control shapes
cannot use this token. A delivery receipt is not process absence proof: clients
must wait for the final control receipt and show unknown on unconfirmed stop.

HTTP 202 returns `{ "session_id": "...", "command_id": "cmd_...", "status":
"queued" }`. This is admission. An exact retry recovers the same command ID;
question admission continues to use `queued`, while the current delivery outcome
is read with `GET /api/supervisor/receipts/<command_id>`. Reusing a reserved
question with another token, selection or operator returns 409
`interaction_answered` without the original answer or command. Concurrent retries
may briefly return 409 `interaction_pending`; retry the original request. Closed
questions return 409 `interaction_expired`, missing capability returns 409
`interaction_unavailable`, revoked authority is denied by existing session
authorization, and storage failures return bounded 503 without SQLite details.
Question state, capability and authorization are rechecked on replay; recovery
after a session closes uses the original command receipt endpoint.

The node resolves the private mailbox from the Supervisor-owned session, checks
the exact worker PID/start identity, session and current mailbox incarnation,
then validates the unexpired request and offered option. Native RPC and option
IDs remain only in the worker. A `succeeded`/`answered` receipt requires the ACP
response bytes to have flushed and the current worker to acknowledge delivery.
Only then does capture emit `interaction_response` and resume the running state.
Expired/unavailable requests produce rejected receipts. A timeout or ambiguous
post-write outcome yields failed `execution_unknown`; the signed journal
replays that receipt and never sends the selection again. Late ACKs cannot turn
an unknown outcome into a confirmed answer. A new worker incarnation does not
reuse pending requests from an earlier worker.

## Session name, client metadata, and conversation content

`GET /api/sessions` and `GET /api/sessions/<session_id>` keep the existing
`public_session_dto` shape and add observed display metadata when the native
source provides it:

```json
{
  "session": {
    "session_id": "sess_abc123",
    "machine_id": "my-mac",
    "agent_family": "codex",
    "adapter": "native_transcript",
    "client_version": "0.1.2",
    "native_title": "Review the API boundary",
    "model": "codex-model-x",
    "provider": "openai",
    "native_started_at": "2026-11-22T10:00:00Z",
    "started_at": "2026-11-22T10:00:02Z",
    "updated_at": "2026-11-22T10:35:00Z",
    "finished_at": null
  }
}
```

The title is taken only from an explicit native title/session-name record.
When none exists, `title_preview` is the first observed, redacted user message;
it is a visibly different fallback, not a fabricated native name. The directory
and chat heading prefer `native_title`, then `title_preview`, then a neutral
Agent/session identifier. Provider, model, adapter, version, and timestamps are
included only when explicitly observed. Unsupported fields are omitted.

### Bounded recovery for retained native sessions

New node releases also reconcile display metadata for already-retained native
session identities. They read only source-declared title, model, provider,
client version and start-time fields. This read-only pass reuses the retained
session's machine, family, exact native identity and original working
directory; ambiguous matches, mismatched identity/workspace, changed or unsafe
files and unknown native-store schemas produce no metadata. It runs locally
through the encrypted session spool and existing runner upload, not through a
new browser API or CLI/version probe.

JSONL metadata recovery reads at most a 256 KiB prefix and 2 MiB tail, parsing
up to 4096 complete rows from each. It never rewinds the conversation cursor,
re-emits messages, stores raw metadata payloads in the recovery checkpoint or
opens a vendor store for writing. Codex v5, ZCode and Hermes metadata is read from the
single exact session row in their existing read-only SQLite connection. The
ZCode `time_created` integer is milliseconds since Unix epoch; Hermes
`started_at` is Unix seconds. Only finite, valid timestamps become
`native_started_at`. Codex v5 `threads.name` (when explicitly set) takes
precedence over its `title`; its thread ID, cwd and rollout path must all
match. Unknown `state_*.sqlite` versions are not guessed or scanned.

When a bounded prefix has an explicitly observed fact that is absent from the
current tail, the persisted `session_metadata` event carries
`fill_missing:true`. The Hub uses this only to fill an empty metadata column;
it cannot replace a value already projected from newer events. Current tail
facts use the ordinary per-field ingestion cursor, so a later model/title
change still takes effect. The checkpoint is written only after metadata has
entered the durable local spool. A lost HTTP response retries those same
spooled event IDs. If publishing succeeded but the separate metadata
checkpoint write failed, the next pass may append a new metadata observation;
field projection is idempotent and conversation messages are not repeated.
Metadata text equality is never used as event identity. An old capture index without this
checkpoint is supported; malformed or future checkpoint versions fail closed
and retry safely. There is no session-database migration.

Some clients do not record an explicit session name, provider, model or
client version. Pi's numeric session `version` is a transcript-format number,
not an Agent client version, and is intentionally omitted. A bounded prefix or
tail cannot promise discovery of records outside those windows. Existing
historical conversation text is never rewritten to manufacture missing facts.

`native_started_at` is populated only from an explicit native session header.
If a client does not provide one, `started_at` is the Hub's first observation
time and the UI labels it accordingly. Duration runs from the native start when
present, otherwise from that first Hub observation, until `finished_at` or the
current time. It is a displayed duration, not an Agent-reported runtime.

### ZCode desktop tool-event capture

ZCode desktop continues to supply visible user/assistant text through its
message-page bridge. When the exact desktop session reports idle, the node also
opens the existing ZCode store read-only and queries `part` rows bound to that
exact native session ID. Each scan is bounded to 256 SQLite rows and the native
reader's existing 4 MiB total-byte and 256 KiB per-field limits. It emits only
completed/error tool parts as the existing `tool_call` and `tool_result` DTOs;
synthetic, model-only, hidden, and `reasoning` parts are excluded. The native
SQLite row cursor is private node checkpoint state, not a public cursor or
identity.

The ZCode reader does not advance past the first visible assistant tool part
whose native state is `pending` or `running`. ZCode can update that same SQLite
row in place when the call completes; advancing to later rowids first would
make the final call/result permanently unreachable. Once that row becomes
`completed` or `error`, the next bounded idle scan emits it and continues in
rowid order. A vendor row that remains pending indefinitely therefore holds
later tool evidence at that checkpoint; the Hub still exposes already-ingested
message pages and events. Hidden, synthetic and model-only pending rows do not
hold the cursor. Each scan remains capped at 256 rows and existing byte/field
limits; this is an idle-scan recovery strategy, not a live tool stream.

Desktop message and metadata checkpoints advance only after their events are
accepted into the encrypted local spool. A failed append or quota rejection
leaves the source item eligible for retry. If the spool write succeeded but the
private checkpoint write failed, desktop message retries reuse an opaque event
ID derived from the exact native session ID, message ID and projected content;
Hub ingestion deduplicates the retry. Message content itself is never used as
identity. These IDs do not replace the public Hub cursor.

The private desktop checkpoint is written through a fsynced sibling file and
atomic replacement, so an interrupted update leaves the previous checkpoint
intact. A legacy checkpoint that is truncated, invalid UTF-8/JSON, oversized,
or has an invalid cursor shape is retained and that session's sync fails closed
with the bounded local code `desktop_checkpoint_invalid`; the node does not
rewind automatically because older releases may have assigned unstable event
IDs to historical messages. Other sessions continue syncing, and no damaged
checkpoint bytes or local path are uploaded to the Hub.

For retry safety, the node derives an opaque source `event_id` from the family,
exact session ID, SQLite row identity, event position, and canonical projected
event. The existing encrypted spool retries the same event IDs after upload
failure; the Hub's ingestion cursor remains the sole public event identity and
deduplication authority. After processing the page, the checkpoint records the
returned native row cursor; every returned tool event must first be accepted
into the local spool. Tool evidence is collected on idle scans, so it is not a
live stream while the desktop Agent is working. Missing, unsupported, or
temporarily unreadable store layouts preserve the prior cursor and do not imply
complete history. No SQLite path, raw vendor row, or internal reasoning is
returned by the public API.

The event DTO remains the source for each user-visible message, tool call/result,
and lifecycle transition. Message payloads may include `message_id` and
`content_mode` (`delta` or `snapshot`): deltas append to the same native message,
while snapshots replace that message's current text. These are real source
updates persisted as separate Hub events and merged using Hub ingestion cursors;
vendor sequence numbers and equal text are never used for identity. Codex
rollouts provide snapshots and, where available, text deltas; Claude stream
records provide visible text deltas; Pi, ZCode model I/O, and ZCode desktop
message pages generally provide completed snapshots. ZCode desktop metadata
uses only explicit title/model/provider fields from its native session summary.
A source that has no streaming surface stays completed-message-only. User-visible
assistant text, tool evidence, interaction questions/answers, state changes,
and capture gaps are retained. Internal `thinking`/`reasoning`, system prompts,
and unrecognized source fields are not conversation content.

The event endpoint accepts `include_source=0` (or `false`) to exclude separate
`source_record` archive rows. Native chat always uses this option so raw source
records cannot leak into the browser's conversation response. Omitting the
parameter preserves the existing operator diagnostic behavior; use
`include_source=1` only when deliberately reading the separate source archive.
Duplicate or unrecognized values return 400 `invalid_include_source`. This does
not change the event cursor contract: hidden source-record rows may leave gaps
between returned Hub cursors, and clients continue from the last returned
cursor.

## Observable Agent evidence

Both session detail and directory DTOs add `agent_evidence`; callers that do not
use it remain compatible. The fixed fields describe observations for this
session independently of current control authorization. For example, an Agy
session that negotiated ACP, emitted visible deltas and a native permission
question may contain:

```json
{
  "agent_evidence": {
    "family": "agy",
    "adapter_support": "supported",
    "installation": "unknown",
    "protocol": {"name": "acp", "state": "observed", "source": "session_metadata"},
    "capture": {"source": "structured_stream", "quality": "structured", "history": "unknown"},
    "features": {
      "visible_text": {"state": "observed", "source": "session_event"},
      "text_deltas": {"state": "observed", "source": "session_event"},
      "message_identity": {"state": "observed", "source": "session_event"},
      "tool_calls": {"state": "unknown", "source": "none"},
      "tool_results": {"state": "unknown", "source": "none"},
      "interactive_questions": {"state": "observed", "source": "session_event"},
      "native_permissions": {"state": "observed", "source": "session_event"},
      "model": {"state": "unknown", "source": "none"},
      "provider": {"state": "unknown", "source": "none"},
      "native_title": {"state": "unknown", "source": "none"},
      "client_version": {"state": "unknown", "source": "none"},
      "native_started_at": {"state": "unknown", "source": "none"},
      "resume_identity": {"state": "unknown", "source": "none"},
      "usage": {"state": "unsupported", "source": "public_contract"},
      "hidden_reasoning": {"state": "unsupported", "source": "public_contract"}
    }
  }
}
```

The three feature states mean observed fact, absence of evidence, and absence
from Fleet's current public contract respectively. `unknown` never means the
vendor cannot produce the field. `installation` remains `unknown`; historical
session capture cannot prove current binary availability/authentication.
`protocol.name` is `acp`, `cli_json`, `native_transcript`, `desktop_bridge`, or
`unknown`. Generic structured output alone does not determine a protocol.
`capture.history` is `unknown`, `retained_source_from_checkpoint`, or
`gaps_observed`; none claims recovery of never-captured vendor history.

The evidence has no arbitrary strings or raw metadata values; values such as a
model/name already live in existing bounded display fields. It cannot expand
`allowed_actions`. Ordinary questions do not count as native permissions without
the explicit validated native-delivery marker. Events are projected from stored
redacted rows, with a fixed set union per bounded ingest batch. Exact retries
recover projection after a bounded `503 session_unavailable` without changing
stored events; malformed duplicate payloads cannot add new facts.

Session metadata SQLite schema v6 adds protocol/projection fields in the existing
atomic migration. Old sessions default to unknown and empty observations until
normal ingestion/replay; no full-history migration scan is performed. Per-family
source details, enum/provenance meanings, corruption handling and protocol upgrade
criteria are specified by [Agent observation contract](agent-observability.md).

## Event history

`POST /api/session-events` and `POST /api/runner-session-events` retain the
validated redacted event independently of the optional encrypted raw copy.
The Hub defaults to `AGENT_FLEET_SESSION_RAW_CAPTURE_ENABLED=0`: ordinary
operator events, reasoning/tool display records, ingestion cursors and control
receipts are persisted, without an additional encrypted copy of each event.
The existing feature-gate file/environment/explicit-argument precedence applies.
Keeping the encryption key configured still permits restricted reads of old raw
rows; turning off new raw writes does not remove or decrypt old data implicitly.
Set the switch to `1` only when the additional diagnostic copy is needed.

When either the per-session raw-byte budget or the default **128 MiB total raw
payload budget for the entire database** is full, a valid redacted event is still
durable and participates in the contiguous `accepted_through` acknowledgement;
the raw copy is omitted with the bounded ingest reason `raw_quota_exceeded`.
The public batch response does not expose that internal raw-storage detail.
Retries use the existing session/stream/sequence receipts and do not create a
second redacted event. A genuine missing sequence still prevents acknowledgement
from advancing past that gap.

Both quotas are checked under the same SQLite write transaction; concurrent
writers in different sessions cannot multiply the database budget. Existing
over-budget raw rows expire through retention; admission does not delete them.
New persisted JSON uses compact UTF-8, preserving the existing decoded DTO and
event identity. Existing escaped JSON remains readable and deduplicates normally.

Encrypted raw rows normally retain for 14 days. If transcript-volume free space
falls below 4 GiB or reusable SQLite pages fall below 512 MiB, the existing
retention worker uses the two-day raw window. It processes no more than 200
batches of at most 1,000 rows in one cycle, deletes only eligible encrypted raw
rows, and leaves redacted events and their Hub cursors unchanged. Raw removal
is recorded as content-free aggregate audit counts; it never rolls back the
redacted event acknowledgement.

`GET /api/sessions/<session_id>/events` supports three mutually exclusive
positions. All event cursors are decimal Hub ingestion cursors, returned as
strings. They are independent of vendor sequence, event text, emitted time,
and source stream identity. Each query reads at most `limit + 1` rows; `limit`
defaults to 100 and is clamped to 1–1000.

The existing forward read remains available and returns the first page after
the supplied cursor in ascending ingestion order:

```http
GET /api/sessions/sess_abc123/events?after_cursor=42&limit=100
```

Use the last event's `cursor` (also returned as `next_cursor`) for another
forward page. An empty page preserves the requested cursor.

For first load, request the latest page:

```http
GET /api/sessions/sess_abc123/events?tail=1&limit=100
```

Tail results are still returned oldest-to-newest. `has_more` means older
records exist, `before_cursor` is the first/oldest returned event, and
`next_cursor` is the last/newest returned event. Save `next_cursor` for live
forward updates. If the history is empty, `next_cursor` is `"0"`; an event
ingested immediately after the empty read is therefore still visible to the
next `after_cursor=0` request.

Load an older page with the first event's cursor:

```http
GET /api/sessions/sess_abc123/events?before_cursor=40&limit=100
```

`before_cursor` is exclusive. Results are in ascending ingestion order,
`has_more` indicates that still older records exist, and `before_cursor` in the
response is the oldest event in that page. Repeating with this response value
continues without overlap. `next_cursor` is the newest event in the returned
page; use the saved tail checkpoint for live updates rather than replacing it
with an older-page cursor.

`tail`, `before_cursor`, and `after_cursor` cannot be combined. The existing
`at_sequence` deep link resolves to a Hub cursor before reading; for compatibility
with clients that always send an after cursor, it may be paired with an omitted
`after_cursor` or `after_cursor=0`. A nonzero after cursor cannot be combined
with `at_sequence`. Invalid syntax, duplicate cursor parameters, values
above SQLite's signed 64-bit cursor range, or a cursor beyond the repository's
high-water mark return 400 `invalid_cursor`.

Event cursors do not expire. A cursor for a clipped or deleted event remains a
valid exclusive boundary, and an unused numeric position at or below the
high-water mark is also treated as a boundary. Reads return whatever retained
events are still available around it; clipping cannot restore deleted history.
The Hub ingestion cursor is the only event identity used for this pagination.

Example response:

```json
{
  "events": [
    {
      "event_id": "evt_abc",
      "session_id": "sess_abc123",
      "sequence": 8,
      "kind": "assistant_message",
      "emitted_at": "2026-11-22T10:30:00Z",
      "payload": {"text": "The tests pass.", "is_complete": true},
      "cursor": "43"
    }
  ],
  "after_cursor": "42",
  "before_cursor": "43",
  "next_cursor": "43",
  "has_more": false
}
```

The native chat client requests the same endpoint with `include_source=0`; its
message timeline still includes every retained, allowlisted user-visible text,
tool, and lifecycle event, without fetching the separate source archive.

## Bounded diagnostic windows

`GET /api/sessions/<id>/policy-signals` returns at most the newest 1,000
signals, with `scope: "latest"` and `limit: 1000` alongside `signals`.
The selected window is ordered chronologically; equal timestamps retain
insertion order. This is a recent diagnostic view, not a full-history export.
Existing operator/account authorization and bounded error responses apply.

Repository audit reads also select at most the newest 1,000 rows before
ordering the result by increasing audit ID. Both repository readers accept
an integer-only `limit` in 1..1000 and reject invalid limits before opening
the database. These read limits do not delete stored audit or policy rows.

## Indexed transcript initialization and retention

Transcript schema 2 retains its existing event and receipt identity. Warm
initialization verifies an already installed stream-identity index using
schema metadata instead of grouping all historical rows again. A missing
legacy index still requires the original one-time duplicate check; existing
conflicting legacy data remains readable and is not silently deduplicated.
Unknown declared transcript versions fail before schema initialization rather
than being overwritten with the current version.

Two additive indexes serve different queries:

- `idx_delivery_receipts_event(session_id,event_id)` supports parent deletion
  without scanning unrelated delivery aliases from the same session.
- `idx_redacted_retention_time` indexes session identity and the normalized
  explicit timestamp. Relative/unknown dates are indexed as NULL.

Each index is installed in a transaction and an unexpected named definition
is rejected. Previous writers maintain these indexes through ordinary SQLite
writes. The first installation scans existing rows and requires its normal
index/temp space; metadata-only warm startup does not make this initial build
free. No content table or timestamp column is copied or rewritten.

Whole-session retention now seeks at most 64 sessions per transaction, using
indexed checks for unknown timestamps and activity at/after the cutoff. One
unknown timestamp protects the entire session. Only fully expired sessions
without native-cache identities qualify. A transaction deletes at most the
configured parent-event batch (capped at 1,000), including matching raw copies
and existing FK cascades. Sessions are checked again in every transaction, so
new activity between batches prevents further deletion. Invalid batch values
(non-integer, boolean, zero or negative) fail before any retention database job.

The existing bounded sweep coordinator advances its in-memory session boundary
only after commit, including when a page contains only active sessions. The
scan wraps at the end; a restart begins another sweep. This boundary is a
scheduling hint, not a saved eligibility decision. Rollback never advances it.
Recovery snapshots and receiver deployment guards remain required; neither
index installation nor retention runs a physical VACUUM.

The native chat reader retains an explicitly requested before-cursor page when
the endpoint returns `503 native_history_pending`. Its existing read backoff
retries that same cursor; it advances the older boundary only after a successful
page. Existing messages stay visible during recovery, and these read retries
never resend user messages or control commands. Other errors retain their
existing explicit-retry behavior.

## Storage inspection and node-history boundary

The read-only operator command requires an existing database:

```sh
python3 -m tools.session.transcript_storage --db /path/to/transcripts --sample-rows 500 --timeout 15
```

It reports physical/logical file bytes, WAL/SHM bytes, reusable SQLite pages,
raw-payload counters and a distributed rowid sample grouped by allowlisted event
kind. The sample is capped at 1,000 records, 64 KiB per record and 4 MiB total.
`sample.complete` means the sampling pass completed, not that the whole database
was scanned. Clipped samples are lower bounds. `reencoded_original_bytes` and
`utf8_compact_bytes` compare only successfully decoded sample records; they are
not a guaranteed whole-database saving. No transcript content, session/event IDs,
credentials or paths are returned. Missing/unsupported/corrupt storage returns
`storage_report_unavailable`; the process deadline returns `storage_report_timeout`.
The command does not initialize, migrate, checkpoint or modify the database.

Expired whole-session cleanup also deletes its exact matching raw rows in the
same transaction, including raw byte-counter updates. It does not purge raw
copies belonging to retained sessions. Existing orphan metadata from earlier
maintenance is not automatically repaired by startup.

An operator can repair historical orphan **ordering/receipt indexes only** with
an existing, separate, standalone SQLite snapshot:

```sh
python3 -m tools.session.transcript_repair --db /path/to/transcripts \
  --backup /path/to/frozen-snapshot --state /private/repair-progress.json --apply --budget 30
```

Use the existing deployment lock and an external process timeout when operating
on production. Each short transaction scans at most 2,000 indexed rows (default
1,000). A row is removed only if its exact cursor/receipt exists in the snapshot
and its parent is still absent in the live database. The tool never deletes
event bodies, raw rows, sessions or the cursor high-water mark. It rejects
replaced snapshots, snapshots with nonempty WAL/journal files, incompatible
schemas, and mismatched progress. Both databases must have supported schema
markers, exact child columns/keys and the expected parent foreign keys. Triggers
on either repair target or other tables referencing those targets are rejected,
including case variants of SQLite table names. Every batch checks the schema
version under the write lock; a concurrent migration stops further deletion.
Repeat with the same state until `complete`.
Writer contention yields an incomplete, resumable result. After a process or
state-file failure, replay is safe; aggregate counts cover persisted progress
and may omit the last committed batch if its state write failed. Keep the
snapshot until the repair and recovery checks are complete. Freed pages are
reused by SQLite; this command does not shrink the physical file or run VACUUM.

Native JSONL history now uses a **recent payload cache on the Hub**. Codex,
Claude Code, Pi and ZCode CLI can attach a private, versioned source locator to
an event after re-projecting the exact native row through the existing bridge
and redactor. Only an identical `(kind, payload)` digest qualifies. The node
must have its supervisor signing key and credential configured. File paths stay
in the node's existing private recovery record; references never appear in a
public event DTO. SQLite/desktop sources (including AGY and Hermes), stateful
projections that cannot be reproduced exactly, and unmatched legacy records
keep their payloads. This release does not claim to make every provider's
history recoverable from a file locator.

A new `native_cache_schema=1` migration atomically creates the cache index,
per-session/global byte counters, their triggers and bounded query indexes.
Unknown, incomplete or incompatible layouts fail closed. It does not scan or
rewrite old content at startup. A node can separately backfill legacy locators:
it builds a resumable text-free local index, queries at most 64 Hub ingestion
rows per request, and binds only exact payload matches. Matching content is a
recovery proof, **never a deduplication key**: every original event ID, sequence,
delivery alias and Hub cursor remains separate and unchanged. The temporary
index is limited to 64 MiB per file and a 128 MiB node admission budget; failures
leave the original Hub content intact. Capture checkpoints and ACKs do not rewind.

The maintenance target is 7 days of cached payloads, up to 500 recoverable events
or 8 MiB per session, and 2 GiB across recoverable payloads. Oldest original Hub
cursors are evicted first under byte/count pressure. Each transaction changes at
most 200 payloads. The background sweep runs only with a configured signing
channel. These are payload-cache targets, not a bound on the whole SQLite file:
legacy/unrecoverable content, lightweight identities, counters and indexes are
outside this budget, and maintenance catches up in bounded batches. A fetched
page stays pinned for 5 minutes, including when the usual budget is exceeded.
Eviction removes the optional raw copy in the same transaction and keeps all
sequence/ACK/cursor rows. Ordinary whole-session retention preserves sessions
with node-backed identities. Missing handoff evidence returns unavailable rather
than generating an incomplete continuation prompt.

The public API remains `GET /api/sessions/<id>/events` with the existing `tail`,
`before_cursor`, `after_cursor`, `limit`, and `include_source` parameters. A
fully cached or restored page returns the same HTTP 200 DTO and original Hub
cursors. A cold page queues one fixed signed `read_native_history` operation,
coalesced durably by operator/session/page within a 5-minute window. Requests
contain at most 16 private references and expire within 120 seconds; the node
reads at most 16 MiB and reports at most 256 KiB. It does not adopt a process,
execute a CLI, call a model, change a source, or change control precedence.

While awaiting the node, the HTTP response is deliberately an error rather than
a successful page containing missing text:

```http
GET /api/sessions/runner_example/events?before_cursor=800&limit=50
HTTP/1.1 503 Service Unavailable
Retry-After: 2
```

```json
{"ok":false,"error":"native_history_pending","detail":"会话正文暂未就绪，请重试当前页","request_id":"opaque"}
```

Retry the **identical page** and retain its current cursor until HTTP 200. No
second public lookup API or native pagination identity is introduced. A missing
file reports `native_source_missing`; a changed byte range or incompatible
projection reports `native_source_changed`; unsupported registration reports
`native_history_unsupported`. An expired read reports `native_history_timeout`
(the server cannot distinguish a powered-off node from an unreachable network).
A node/read-store failure reports `native_history_unavailable`; bounded read
exhaustion reports `native_history_budget`. These return HTTP 503, never an empty
HTTP 200 history. A terminal failed page can retry in the next coalescing window.
Every public retry rechecks existing operator/account authorization. Node,
runner and ingest credentials cannot read this endpoint.

Two internal machine endpoints complete the existing transport:

- `POST /api/supervisor/native-history/report` accepts `{command_id, items}`
  using the owning supervisor credential. The command must be dispatched,
  unexpired and bound to that machine/session; its exact event set must match.
  Each `{event_id, kind, payload}` must match the retained digest, or a fixed
  `{event_id, error}` records unavailability. An entire page commits atomically;
  response-loss replay restores the same rows, never creates events. Success is
  `{ok:true, restored:4}`. Content mismatch is bounded 409; malformed reports are
  400; SQLite failure is 503.
- `POST /api/runner-native-history/index` accepts
  `{session_id, after_cursor:0, matches:[]}` from the owning runner. It returns
  `{items:[{event_id,payload_hash}], next_cursor:"64", has_more:true}`. Submit up
  to 64 `{event_id,ref}` bindings as `matches` with the next request. Empty/sparse
  pages still advance the original Hub scan cursor; no text is returned.

Neither endpoint accepts a local path or command to execute. Native files and
spool checkpoints remain the node's responsibility. SQLite deletions and payload
replacement create reusable pages; physical compaction requires its own verified
backup and maintenance procedure. MangoDrive remains optional independent backup,
not a full-history mirror required for each cache eviction. See the
[storage plan](superpowers/plans/2026-12-04-transcript-thin-cache.md).

## Session directory

`GET /api/sessions` returns the existing `public_session_dto` rows plus
`has_more` and `next_cursor`. The default page size is 100 and the public
maximum is 1000. Follow the cursor to read the remainder of the same snapshot:

```http
GET /api/sessions?machine=my-mac&limit=50
GET /api/sessions?machine=my-mac&limit=50&cursor=<next_cursor>
```

The first request freezes the maximum session-directory position. The opaque
cursor carries that snapshot and the exclusive keyset position and is bound to
the `machine` and optional `capability` filters. A malformed cursor, a cursor from another
filter, or a position beyond the current directory high-water mark returns 400
`invalid_cursor`.

Directory order is assigned once per session. Existing rows receive a
deterministic migration order using their stored update/start time and
`session_id` as a tie-breaker; newly seen sessions receive a later position.
Session identity binds its machine, so updates to state or timestamps do not
reorder a traversal. Concurrent inserts after the snapshot appear when the
client restarts from the first page. Updates to listed rows use their current
public DTO values. The cursor has no time-based expiry. A cursor beyond the
current directory high-water mark is rejected; after replacing the database,
clients should start a new traversal because old numeric positions may
coincidentally be valid.

The legacy `active=1` view remains a live slice and does not accept a directory
cursor. Session pages do not change event pagination or expose repository
positions as DTO fields.

`capability=message|control|read` selects sessions using the same current
authority projection as session detail and command admission. `message` requires
available ordinary message delivery, `control` requires at least one allowed
action, and `read` requires no allowed actions. Family names or historical
`managed` flags alone never grant access. Revoked adoptions and disabled global
issuance gates are respected. Invalid/repeated capability parameters, or mixing
this filter with `active=1`, return 400 `invalid_cursor`. Omit the parameter for
the unchanged unfiltered contract and existing cursors.

Each request examines at most `limit` candidate sessions plus the existing
one-row lookahead. Filtering never scans the entire directory in one request.
A matching page may therefore be empty with `has_more=true`; clients must follow
the advancing `next_cursor` to continue. This lets old controllable sessions be
found after large read-only history imports. The browser follows at most five
1000-candidate pages per user action, stopping once it finds matches or reaches
the end; additional candidates remain reachable with Load more. Changing the
capability resets the traversal. Native source titles/text are never used to
merge identities or confer control on a read-only imported copy.

The snapshot freezes directory membership/order, not current authorization.
Authority changes take effect on each read and are rechecked on every write.
A session gaining the selected capability after its position was passed is
discoverable by refreshing from the first page; returned IDs are safe to dedupe
within a traversal. Clients must not infer a successful Agent action from a
filtered directory result.

The administrator assistant's `session.list` accepts the same optional
`capability` and `cursor` fields and delegates to this application-service page.
It returns `has_more`/`next_cursor` and mirrors `has_more` as `possibly_more`.
Calls omitting both fields retain their existing live-slice response. This tool
does not enqueue or adopt while discovering the original controllable identity.

## Compatibility and verification

The existing PR #109 call `{ "text": "..." }`, its interaction-answer request,
and forward event polling continue to work. The client must send and retain a
normal-message `client_token` to use response-loss recovery; it must request
`tail`/`before_cursor` to use reverse event paging, and consume `next_cursor` to
traverse the directory. PR #110's task target and task creation endpoints are
separate and already available on `main`.

The HTTP and SQLite regression suite is:

```sh
PYTHONPATH=. python3 -m pytest tests/test_session_schema.py \
  tests/test_session_bridge.py tests/test_native_session_api.py \
  tests/test_session_query_api.py \
  tests/test_agent_lifecycle.py \
  tests/test_session_repository.py tests/test_transcript_repository.py \
  tests/test_transcript_cursors.py \
  tests/test_session_interactions.py tests/test_adoption_control_http.py \
  tests/test_adoption_control_guard.py tests/test_supervisor_control.py \
  tests/test_zcode_session_binding.py tests/test_native_continuation.py \
  tests/test_review_node_sync.py -q
```

The native display regressions cover explicit title/model/client extraction,
snapshot and delta assembly, hidden-reasoning exclusion, metadata projection,
v4-to-v5 migration rollback, and the browser's source-record exclusion. Real
Chrome coverage for the new metadata and source boundary is:

```sh
FLEET_PLAYWRIGHT_MODULE=/path/to/playwright \
FLEET_BROWSER_CHANNEL=chrome PYTHONPATH=. \
python3 -m pytest tests/test_native_chat_frontend.py \
  -k 'source-record or native-metadata or directory-metadata' -q
```

These tests exercise Hub authorization and local SQLite behavior. They do not
run Agent CLIs, contact external models, or prove a production deployment.

### 内容块与补充元数据

Codex `turn_context` 的实际 model/provider 与 Pi `session_info.name` 投影到既有
session_metadata；未知值保持缺失。Claude 每个原生文本 content block 和 Pi
每个文本块拥有独立 message_id，避免工具前后的文本被 snapshot 覆盖。Claude
stream delta、block stop 和最终完整快照使用同一块身份；Hub cursor 继续是事件
唯一身份，message_id 只负责消息展示更新。ZCode 桌面分页推进保留元数据 checkpoint，
相同标题/模型不会在每次扫描重复上报。

agy Runner 新执行通过 `agy acp`，继续使用既有
assistant_message/tool_call/tool_result DTO。每轮连接具有独立的消息命名空间，
可见文本增量按该轮消息身份追加，工具更新按原生 tool ID 在节点内部合并；
Hub ingestion cursor 仍是唯一公开事件身份。大段可见文本分片而不丢弃尾部，
工具预览超界时有明确截断标记，完整脱敏字段进入单独 source archive。
旧 print 记录可继续只读，但保留旧原生 ID 不会授予 ACP 续聊能力。
源端未提供的标题、版本、模型或历史不做推断。内部 reasoning/thinking 不作为聊天内容。

## Managed continuation results

Managed follow-up turns publish immutable, command-bound results independently of the startup task snapshot. A node posts the completed result to `POST /api/runner-continuation-results` using its existing runner credential. The command must be the same machine/session's dispatched `append_user_turn`, and the result task ID must match that command attempt. Repeating the exact result returns `{ok:true, command_id, stored:false}`; reusing the command ID with changed content returns a bounded `409 continuation_result_conflict`. Invalid bodies return `400`, wrong bindings `403`, undispatched commands `409`, and unavailable SQLite `503`. The startup task result is never updated.

Operators read an immutable newest-first cursor page at `GET /api/sessions/<session_id>/results?limit=20&before=<cursor>` (limit 1–50) and fetch a patch on demand at `GET /api/sessions/<session_id>/results/<command_id>`. The first request omits `before`; `before_cursor` is the last returned opaque decimal SQLite cursor and is passed to get older results. New rows have greater cursors and do not shift existing pages. Empty history is HTTP 200 with `results:[]`, `has_more:false`, `before_cursor:"0"`; repeated, noncanonical, zero, overflow or future cursors return `400 invalid_cursor`. List rows omit `diff_patch` and structured test summaries. Both endpoints require the operator/account session, while publication requires node runner authentication; either credential does not substitute for the other.

Detail accepts `?metadata=1` to omit `diff_patch` and structured test summaries
while polling a known command's completion. Duplicate/unknown query parameters
or any other metadata value are rejected. The existing repository read remains
bounded by the result size limit; this projection avoids repeatedly transferring
the full patch. A successful `appended` control receipt confirms dispatch only;
the per-command result determines whether that continuation finished.

Each DTO binds `command_id`, `session_id`, `task_id`, execution state, collection state/reason, exit status, duration, completion time, redacted bounded diff statistics/patch and an optional structured test summary. Execution can be known while collection is unavailable. Non-Git, unsafe, too-large or unverified workspaces are explicit `collection_state:"unavailable"`; malformed newly written test summaries can be partial. Patch bodies are UTF-8 bounded to 100 KiB, stat to 5 KiB, and full result JSON to 150 KiB. Only the deterministic configured task worktree is eligible; snapshots use a private Git index and safe source-file handles and never change the task index or startup result. Windows source reads reuse the pinned NT/reparse-safe artifact reader; macOS/POSIX reads use pinned no-follow directory descriptors.

Example operator read (the list deliberately omits patch/test-summary bodies):

```http
GET /api/sessions/runner_example/results?limit=20
```

```json
{"ok":true,"session_id":"runner_example","results":[{"cursor":"7","command_id":"cmd_example","session_id":"runner_example","task_id":"t-example","execution_state":"succeeded","collection_state":"complete","collection_reason":"","exit_code":0,"duration_s":1.2,"finished_at":"2026-11-24T00:00:00Z","diff_stat":" src/example.py | 2 +-\n","diff_truncated":false,"stat_truncated":false,"redacted":false}],"has_more":false,"before_cursor":"7"}
```

`GET /api/sessions/runner_example/results/cmd_example` returns
`{"ok":true,"session_id":"runner_example","result":{...}}` with the same row
plus `diff_patch` and nullable `test_summary`. The node's publication body is
that result without `cursor`; the server assigns the stable cursor. No file path
to the VM workspace, argv, native session ID or credential is accepted in this
public result shape.

Binary changes include only Git's `Binary files differ` notice, never reconstructable `GIT binary patch` hunks. The Hub also rejects encoded binary hunks. Structured test summaries come only from a report changed in this turn's immutable after-tree; an unchanged report from an earlier turn and a later workspace replacement cannot become this turn's test evidence.

SQLite migration uses the independent `continuation_results_schema=1` key in the session database and `BEGIN IMMEDIATE`; required columns and the actual unique-command/session-cursor index definitions are validated. Unknown, partial and corrupt schemas fail closed without changing the existing session schema. The supervisor database separately migrates `dispatch_schema=1`, adding `dispatched_s REAL NOT NULL DEFAULT 0`. First poll dispatch is immutable across lease expiry and superseding commands; an expired command can publish a delayed result only when dispatch was proven. Old delivered commands and confirmed execution receipts are backfilled, while old expired/queued commands without proof remain undispatched. Unknown metadata, invalid column/default definitions and nonfinite/negative dispatch values fail closed atomically.

The ordinary-message operation table uses its independent Supervisor `schema_version=2` migration. Version 2 makes the token digest explicitly `NOT NULL`, validates the operation/digest checks, unique command index and command foreign key, and atomically copies valid version-1 operations into the stricter table. Schema checks use rollback-only savepoints with fresh identities and a positive valid-row probe, so populated tables cannot mask absent checks through uniqueness collisions; no probe rows are retained. Pre-versioned nullable tables are upgraded and strict tables recognized without losing valid operations; malformed schemas or invalid legacy rows fail closed and preserve the prior database state.

Before execution, the node atomically replaces a private result draft and persists a direct session-to-command fence; the next turn resolves that exact session's pending draft before it can alter the workspace. Recovery validates original attempt, process group, configured project and retained cwd. A dispatched terminal draft can recover its bounded workspace delta, but reports `execution_state:"unknown"`, `exit_code:-1` because the manifest does not retain the exit code. Prepared, still-live or changed-incarnation drafts report unavailable collection and never cause another Agent invocation, wait or signal. A failed draft write prevents execution admission. Old retained records without a verifiable configured project cannot collect results.

Completed results are atomically retained on the node until the HTTP receipt is confirmed. Replay uploads saved result data only and never starts another Agent process. Each pass reads at most 32 spool entries and continues its iterator across passes, so transient failures cannot indefinitely hide later results. Confirmed uploads become content-free acknowledgement tombstones; deterministic HTTP 400/403/404/409/413/422 rejections and malformed entries are preserved in separate diagnostic directories. Draft completion also leaves a content-free tombstone. This release preserves rejected/damaged evidence and does not add a global spool quota or automatic retention pruning; operators must monitor cache disk capacity.


## Saved result review and explicit comment delivery

Checkpoints `fa74be4`/`9f905d3` and `b1ad2e6` add saved-result review behind
independent `result_review_enabled` and `result_review_migrations_enabled`
booleans, both false by default. The API gate requires an existing migrated
Supervisor command store, session/result stores and an explicit encryption key.
Migration-only mode makes a private original-store backup and checks integrity
before installing `review_comment_schema=1`; it exposes no review API. API-only
validation uses read-only inspection and does not create/repair that schema.
Native review keeps the existing active admin/operator/source boundary; a
personal platform account cannot read native review by knowing a session ID.

The base path is `/api/sessions/<session_id>/results/<command_id>`:

| Method and suffix | Exact input / result |
|---|---|
| `GET /files` | `{result_digest,files,read_only_reason,request_id}` from the immutable saved result |
| `GET /comments` | `{comments:[up to 50],has_more,request_id}`; latest current revisions |
| `POST /comments` | `{client_token,result_digest,file_key,hunk_digest,side,start_line,end_line,body}`; HTTP 201 `{comment,replayed,request_id}` |
| `POST /comments/<comment_id>` | `{client_token,expected_revision,body}`; HTTP 200 `{comment,replayed,request_id}` |
| `POST /comments/deliver` | `{client_token,comments:[{comment_id,revision}]}`; HTTP 202 `{delivery,queue,replayed,request_id}` |
| `POST /comments/operations/lookup` | `{client_token}`; metadata-only `{operation,queue?,replayed:true,request_id}` |

All routes reject query parameters, duplicate JSON keys, unknown fields and
native handles/paths; all success, authorization, error, feature-off 404 and
method responses on the reserved paths are `no-store`. Tokens appear only in
POST bodies. Revisions are canonical positive decimal strings below `2^53`;
line numbers are strict integers. Body is 1–2000 characters / 8000 UTF-8 bytes,
up to 50 unsent current revisions and 1–50 distinct selected comment IDs per
delivery. A selection is at most 50 consecutive lines from one trusted side
of one saved hunk. The complete normalized result, file identity, hunk and
quoted selection are digest-bound; current disk files and Git are never read.
Ambiguous paths, malformed/overlapping hunks, binary, partial, truncated and
redacted evidence are read-only.

A full comment contains `comment_id,owner_id,session_id,command_id,result_digest,
file_key,hunk_digest,side,start_line,end_line,quoted_text_digest,quoted_text,body,
revision,state,delivery_item_id,created_s,updated_s,reason_code`. State is `draft`,
`delivered` or `body_unavailable`; unavailable/expired ciphertext never falls
back to plaintext. Editing creates a new immutable revision; it cannot change
a sent revision. Without a verified original queue target, saving is allowed
with `review_target_unverified`, and later delivery cannot silently bind to a
new current target.

Delivery freezes the ordered revisions and creates one queue item plus member
associations in the same original Supervisor transaction. Each `(comment_id,
revision)` has a global unique association, preventing two fresh delivery
tokens from sending it twice. Combined feedback must still fit the ordinary
queue body limits; excess is rejected without truncation. Queue admission,
capacity, target fences and runtime-input lane remain authoritative. A saved
comment is not an append command or Workflow acceptance. Result data remains
in its original session database; the implementation does not claim a
transaction across the two SQLite stores.

Recovery checks current source access and reads only operation/queue metadata,
so it survives missing body keys and ciphertext. A lost response never causes
an automatic create/edit/deliver replay. The result-review frontend and browser
acceptance are still under implementation; HTTP fixture evidence is not a
production or real-model acceptance result.
