# Native Session API and Backend Evolution Contract

Status: backend adaptation merged in PR198/199; selected-directory forwarding merged in PR201 and deployed in Hub v6.6.3 from runtime source `ecd2a393`. Frontend receipt/cursor/history changes are merged and deployed through PR202. Documentation-only PR203 advanced `main` to `a6363864`; production remains on the same verified v6.6.3 runtime source, with no runtime code changes since deployment. Production browser/API acceptance passed; installed vendor ACP acceptance remains a separate user-driven gate. The original v6.4.2 review below is historical.

Implementation sequence and acceptance gates: [v6 backend adaptation plan](superpowers/plans/2026-12-10-v6-backend-adaptation.md). Current architecture and deployment baseline: [Architecture](ARCHITECTURE.md) and the operator-maintained deployment runbook.

## Boundary

The browser uses only authenticated Hub HTTP endpoints and Hub SSE. It does not execute a local CLI, read a node filesystem, use a node key, or call internal Hub/Node management RPC. The Hub authenticates the operator, performs the use case and persists the receipt. The owning node owns the Agent binary, native account state, working directory, native history, and provider protocol. Hub-to-node commands travel through the authenticated outbound WSS connection and are signed by the Hub. Every browser-facing session, transcript-event, and session-command HTTP/SSE payload uses an allowlist DTO; raw command args, command client tokens, node filesystem roots, native DB rows, raw ACP frames, and unredacted node output are never serialized to the browser.

The mediated `/api/v1/sessions/{id}/files` capability is the narrow exception for project-relative file matches: it returns only relative result names and a truncation flag. The Hub resolves the working directory from its stored session and sends it only over the authenticated Node RPC; neither the response nor errors include the absolute root.

```text
Browser -- operator cookie / HTTPS --> Hub API --> session application service --> SQLite
                                                   |
                                                   +--> signed command / outbound node WSS
                                                              |
                                                              v
                                                     node adapter --> native Agent
```

Node/runner/ingest credentials authenticate their machine-to-Hub role. They never substitute for the browser operator identity.

## Initial v6.4.2 public surface (historical review)

The current route family is `/api/v1/sessions`, not the historical Flask `/api/sessions` route. The web client currently uses:

| Method and route | Current request/response summary |
| --- | --- |
| `GET /api/v1/sessions` | Returns a recent session list and `archived_count`; the current store sorts by mutable `updated_at DESC`, without a continuation cursor or default SQL limit. |
| `GET /api/v1/sessions/{id}` | Returns an allowlisted session DTO. A deprecated `work_dir` compatibility field contains only the safe project display label when `file_search_available` is true; it never contains the Node path. |
| `GET /api/v1/sessions/{id}/events?limit=&before_seq=&after_seq=` | Returns `{events,has_more}` from the bounded hot cache and may ask the online node for cold history. Current event pagination uses native/legacy `seq`; parse errors are ignored and treated as an absent cursor. |
| `POST /api/v1/sessions/{id}/messages` | Current web client sends `{text,client_token}` and optional runtime fields. The Hub returns a dispatch/queue status and sometimes a `command_id` or `queued_item`. Current in-process token memoization is not a restart-safe receipt. |
| `POST /api/v1/sessions/{id}/approve` | Existing interaction-question/approval contract. Keep its `request_id` and current client-token behavior separate from ordinary user-turn append. |

The Go implementation is a new v6 system. Do not port Python v5 Flask routes, schemas, provider process ownership, or cursor formats as if they were current. Additive API changes should preserve current browser request fields until the frontend adopts new cursors.

Compatibility: PR200 now persists pending message tokens and adopts event/directory cursors in the web client. The backend guarantees exact replay only when the caller resubmits the original token. There is intentionally no endpoint that searches operations by body or returns another operator's token/receipt. Merged frontend code still requires its own deployed browser acceptance.

DTO compatibility: the current web client reads `work_dir` to enable `@file` lookup and display the project location. The backend keeps this legacy JSON key temporarily, but its value is an allowlisted display label derived from the project name (or the root basename) and is never a filesystem path or RPC argument. It is present only when `file_search_available` is true. The file-search API continues to resolve the root from the authorized session ID on the server. New clients should use `file_search_available` and `project`; remove the alias after the coordinated frontend migration. The DTO retains `native_id` as an opaque adapter session reference for current native-terminal behavior; it must not contain a path or credential. Keep actual node paths inside Hub/Node storage and signed commands.

## Creating a session in a selected directory

The existing authenticated endpoint accepts the directory selected through the mediated Node directory browser:

```http
POST /api/v1/sessions
Content-Type: application/json

{"node_id":"node-id","engine":"codex","project":"app","work_dir":"C:\\Projects\\app\\src","prompt":"Review this module"}
```

The Hub preserves `work_dir` in private session storage and the signed `session.start` command. Without a prompt, it creates an idle session and preserves the same directory for its first later `session.send`. Omitted or space-only input preserves the existing project-default behavior. No database migration is required.

The wire value must be an absolute POSIX, Windows drive, or UNC path, at most 4096 UTF-8 bytes, without control characters. Surrounding spaces are trimmed. The Hub never resolves it against the Hub host filesystem; the owning Node performs the existing project allowlist and filesystem checks before invoking an Agent. HTTP acceptance is not proof that a Node has accepted or executed the directory. A rejected Node command follows the existing failed-command receipt flow.

An explicit `work_dir` cannot be combined with `use_worktree:true`: this returns `400 {"error":"invalid_request","message":"work_dir and use_worktree cannot be combined"}` before creating a session or command. Supporting a selected subdirectory inside a newly isolated worktree is a separate contract. Invalid/oversized/relative directory values likewise return a bounded `400 invalid_request` without echoing the supplied path. Authentication behavior is unchanged.

Successful responses retain the public DTO, for example:

```json
{"session":{"id":"session-id","project":"app","work_dir":"app","file_search_available":true,"status":"running"},"command_id":"command-id"}
```

This abbreviated example shows the relevant fields. The response `work_dir` remains a safe display alias and cannot be used as a filesystem argument. HTTP/SSE never echo the private selected path. The current web create payload is compatible; selecting a directory together with worktree isolation now produces an explicit error instead of silently ignoring one choice. Repair evidence and scope: [selected-directory plan](superpowers/plans/2026-12-10-session-create-workdir.md).

## Session directory pagination

Request:

```http
GET /api/v1/sessions?pagination=cursor&limit=50
GET /api/v1/sessions?pagination=cursor&limit=50&cursor=<opaque-cursor>
```

Response:

```json
{
  "sessions": [
    {
      "id": "session-id",
      "node_id": "node-id",
      "source": "native_agent",
      "engine": "claude_code",
      "title": "Fix the parser",
      "status": "idle",
      "model": "observed-model",
      "mode": "plan",
      "account_slot": 2,
      "client_version": null,
      "started_at": null,
      "ended_at": null,
      "duration_seconds": null,
      "capture_quality": "bounded_recent",
      "updated_at": "2026-12-10T10:20:30Z",
      "evidence": {
        "model": "native_metadata",
        "client_version": "unknown",
        "started_at": "unsupported",
        "duration": "unknown"
      }
    }
  ],
  "archived_count": 0,
  "has_more": true,
  "next_cursor": "opaque-cursor"
}
```

The initial response snapshots SQLite's retained `AUTOINCREMENT` directory high-water mark. Pages order by that sequence descending and filter to the captured snapshot; the sequence and snapshot ceiling stay inside the opaque cursor and are not serialized as database internals. Existing sessions receive deterministic sequence values during migration, and a trigger assigns later sessions. Equal `created_at` timestamps and any session ID order therefore cannot admit a session created after the snapshot. Updating title/status/model does not change a session's sequence. A new session created while paging appears after the user refreshes page one, not in the in-progress snapshot. Deleting the newest session does not lower SQLite's allocation high-water mark. The cursor also binds a directory generation; after a restore that can rewind directory sequences, the store's explicit cursor invalidation operation must run before serving requests so old cursors return `410 cursor_expired`. Ordinary process restart preserves the generation.

Cursor pagination is opt-in via `pagination=cursor`; this keeps the current no-cursor `listSessions()` behavior unchanged while the frontend adopts the new contract. The current web client does not send cursor requests, so pagination is not end-to-end available until a follow-up UI change consumes `next_cursor`. The cursor endpoint initially accepts no filters; any supplied filter, including `node_id`, `source`, `engine`, `status`, or `include_archived`, returns `400 unsupported_cursor_filter`. This avoids mutable membership and lets the first adopting UI filter loaded pages locally. Adding server-side filters requires a separate snapshot-membership design. The legacy unpaged request keeps its current filter behavior during frontend migration. The cursor is opaque, versioned, URL-safe, carries the snapshot and last-seen sequence, and contains no host path or credential. It is a page position, never an authorization grant. Default limit is 50; maximum is 200. Invalid cursor/version returns `400 invalid_cursor`; an empty page returns `200` with an empty array, `has_more:false` and `next_cursor:""`. Cursor-mode `archived_count` counts archived sessions in the returned page; it is not a global count. Legacy filtered list responses keep their existing global count. Unobserved string/slot DTO fields with `omitempty` are absent rather than `null`; nullable client/lifecycle/duration fields are explicitly `null`, and per-field provenance uses `evidence.duration`.

The cursor is a stable view boundary, not a claim that mutable session metadata is frozen. Concurrent metadata changes can update a row's displayed fields while its list position stays fixed. The client may refresh session details by ID after receiving `session.updated`.

## Event history and live updates

Initial tail page:

```http
GET /api/v1/sessions/{id}/events?limit=100
```

Older history (the cursor is `before_cursor` from the previous tail/history page):

```http
GET /api/v1/sessions/{id}/events?before_cursor=<before_cursor-from-previous-page>&limit=100
```

Live increment (the first request uses the tail response's `live_cursor`; following pages use `next_after_cursor`):

```http
GET /api/v1/sessions/{id}/events?after_cursor=<last-applied-hub-cursor>&limit=100
```

Response:

```json
{
  "events": [
    {
      "event_id": "node-source-correlation-id",
      "cursor": "opaque-hub-ingestion-cursor",
      "seq": 81,
      "kind": "assistant_delta",
      "payload": {"text": "The fix is"},
      "emitted_at": "2026-12-10T10:20:31Z"
    }
  ],
  "has_more": true,
  "before_cursor": "signed-history-page-cursor-or-empty-string",
  "next_after_cursor": "signed-live-page-cursor",
  "live_cursor": "opaque-snapshot-high-water-cursor",
  "history_gap": false,
  "cold_source": "cache"
}
```

The event `cursor` is the opaque representation of a Hub-owned monotonic ingestion identity and the only public deduplication identity. It identifies an ingested cache row; it is not a claim that all providers share one transcript order. Do not deduplicate by source vendor sequence, text, timestamp, role, or tool name. Existing `event_id` remains a source correlation value; it can be repeated and is not the row identity. `seq` remains display/legacy compatibility metadata and may repeat across distinct Hub events. Internal retry-safe ingestion may use a separate stable `ingest_key` only when the source guarantees it (for example a command ID plus event ordinal, a stable native event ID, or the durable ordinary-message operation ID). This key is not exposed as event identity. If a source has no stable key, the Hub assigns a fresh cursor and does not guess from content. Cursor identity is stable while the row is retained in the current cache generation; eviction or cache-generation replacement expires the relevant position rather than pretending that an event can be recovered from the Hub indefinitely. Cache generations persist over ordinary process restarts; migrations, cache replacement/reset, and explicit post-restore invalidation rotate the generation before traffic resumes.

Cold-history continuation uses optional node fields `before_event_id`, `source_before_cursor`, and response field `next_source_cursor`. These adapter-owned values are only bounded fetch positions; they are never event identity, public Hub cursor, deduplication key, or authorization token. The source cursor is limited to 512 bytes and may not contain a local path or credential-shaped value. The Hub carries it only inside the next opaque history-page token, so pagination does not create unbounded persistent anchor rows or grow the hot cache. Page tokens are at most 2 KiB and use versioned HMAC-SHA256 integrity with a domain-separated key derived from the persistent Hub signing key. This protects cursor contents from tampering but grants no authorization; each request still authenticates the operator and rechecks access to the session. A node that supports only legacy `before_seq` cannot establish an exact cold-page boundary: cursor-mode requests stop with `history_gap:true` rather than scanning the full transcript or guessing from duplicate sequence values. The deprecated sequence API also returns a partial gap when its client cannot follow a provider continuation.

Node history quality has five bounded values: `complete` means the source proves that the returned page reaches the beginning; `exact` means the page is bounded and `next_source_cursor` continues at a precise older boundary; `partial` means ordering/completeness cannot be proven; `unavailable` means the exact native source could not be read; `unsupported` means that source has no compatible read contract. Cursor mode accepts `complete` or `exact` only. `partial`, unknown quality values, and `has_more` without an exact continuation become `history_gap:true`; they never trigger an automatic retry loop.

JSONL adapters (Claude Code, Codex CLI, Hermes, AGY JSONL, and local ZCode rollout files) read at most 4 MiB and the latest 100 source lines per node history call. The opaque `j1` continuation carries only a short source-prefix fingerprint, byte boundary, and event ordinal within that line; it contains no path or vendor sequence. Each new cursor page continues strictly before the prior boundary, including multiple projected events from one native line. The append-only file assumption is checked at the prefix and boundary; a changed or malformed continuation is a bounded source error. AGY's native SQLite reader pages by its validated immutable `steps.idx` and projected-event ordinal, with at most 100 source rows and a 4 MiB payload budget per call. Source discovery is capped at 20,000 directory entries and 512 candidate files. ZCode desktop bridge currently exposes only forward message pagination and has no stable reverse continuation; it reports `partial` until that protocol adds a bounded exact history contract. These limits are per-call source bounds; the Hub cache remains independently capped.

Each event's `cursor` encodes its Hub ingestion identity plus session/cache-generation binding. The cache records a bounded capture class for each row: `live` for newly observed stream events and user-message projections, `tail_seed` for the one bounded provider page used to seed a missing recent tail, and `history` for older cold pages. These classes are storage/read-path metadata, not provider identity. A tail request reads at most `limit + 1` eligible `live`/`tail_seed` rows in descending Hub-cursor order inside one SQLite read snapshot and returns those rows in ascending Hub-cursor order. The response's `before_cursor` anchors that returned tail; its opaque token can carry an exact bounded adapter continuation and the original live anchor. The same snapshot returns `live_cursor` at the greatest committed `live` Hub cursor visible in that snapshot, not the greatest cursor across cold history. This lets the client start live polling without replaying older cached rows. When the cache is empty, the Hub stores one bounded `tail_seed`, returns those assigned event identities directly, and avoids a second hot-page query. Migration, replacement, reset, or explicit post-restore invalidation rotates the cache generation, so old tokens cannot alias newly allocated Hub cursors.

`before_cursor` is a page-position token. For rows still in the hot cache it identifies the prior page boundary; once the boundary reaches provider history, it carries the exact provider continuation returned by the preceding bounded read. A token with a provider continuation goes directly to that source on the next request; Hub cursors assigned while storing cold pages must never be compared to tail-seed cursors to decide which history is older. A cold page preserves the exact order returned by the owning node adapter and is prepended to the displayed transcript. The adapter contract returns each page oldest-to-newest in the provider's reliable native order; if the provider returns a page in reverse order, the adapter may reverse that page while it owns the source semantics. Do not globally sort cold pages by Hub cursor, `seq`, or timestamp: Hub cursors identify ingestions, while source continuation defines order between pages. A provider that cannot prove a tie boundary reports a partial gap instead of claiming exact continuation. Cold rows are tagged `history` and never enter a later tail or live `after_cursor` response merely because fetching them assigned newer Hub cursors. Keep storage bounded by retaining at most 100 eligible recent `live`/`tail_seed` events and one 100-event `history` page per session, subject to the existing 72-hour age and 256 MiB global cache limits. A newer history-page fetch may replace the prior cached history page; its signed provider continuation remains the source of truth. Eviction may expire an anchor and must produce the documented recovery response. No per-session cursor-floor table is retained; cursor validity comes from the retained event row and any exact continuation in its signed page token.

Live `after_cursor` reads only rows tagged `live`, in ascending Hub-cursor order, with cursor greater than the supplied live position. It returns at most `limit + 1` rows; if `has_more` is true, `next_after_cursor` is the last returned live position, so following the next page cannot skip an unreturned live cursor. A new live event arriving after the tail snapshot is above `live_cursor` and appears in the next live request. Loading older pages does not move the live anchor. The client deduplicates by the Hub event cursor and preserves the order within each returned page, prepending `before_cursor` pages and appending live pages.

Event payloads preserve the provider-observed user/assistant text and structured tool lifecycle (`tool_name`, sanitized input/output fields, status, and timing/usage only when observed). `reasoning_delta` is included only when the native provider explicitly exposes that event; the Hub never reconstructs hidden reasoning from logs or command output. Before cache insertion and before every REST/SSE publication, normalize through an event-kind allowlist, redact credential-shaped values, and replace node absolute paths with project-relative names where the owning project root is known or `[local path redacted]` otherwise. Never publish process argv/environment, raw stderr, ACP frames, credentials, or unbounded provider payloads. Bound each serialized event payload to 64 KiB; oversized text/tool results are explicitly truncated with a `truncated:true` marker and a bounded omitted-byte count. FTS previews are derived from this same sanitized projection. `event_id`, `seq`, and timestamps remain source metadata only and cannot override the Hub cursor identity.

If the tail has no eligible cached events and the native source is available, the Hub requests at most one bounded latest page from the exact owning node/native session and stores it as `tail_seed`. It returns those rows with their assigned Hub cursors without making a second `limit+1` cache scan. A later older-history fetch is stored as `history` and cannot reorder the tail or leak into live increments. Backfilled events receive Hub cursors, while source order and continuation remain adapter-owned. The first cold boundary can use `before_event_id` and `before_seq` only as adapter paging hints, never as event identity. The server never scans the full native transcript or grows storage with every page. If the node cannot provide an exact boundary, the response identifies a partial history gap rather than promising no omissions. If the required exact owning node is unavailable or a required cache anchor was evicted, the API returns `410 cursor_expired` with the earliest retained cursor when one remains and `history_gap:true`. An expired `after_cursor` does not invoke a cold read: the client restarts from the earliest retained live event or reloads the tail.

Default `limit=100`; maximum `200`. Invalid, negative, zero, non-integer, unsupported-version, wrong-kind, cross-session, beyond-the-request-kind high-water, oversized (>2 KiB), bad-HMAC, duplicate cursor, mixed legacy/opaque cursor, or simultaneously supplied `before_cursor` and `after_cursor` returns `400` with `invalid_cursor` or `invalid_limit`. A malformed limit is an error; it is never silently replaced with a default or clamped. A cold source RPC returns at most 100 events per request even when HTTP `limit=200`; the API can return fewer events with `has_more:true`. For tail/before requests, `has_more` is true when another exact page is known; unknown or partial completeness is exposed through `history_gap:true` and is not turned into an unsafe retry loop. For after requests, it means more `live` ingestion cursors remain after the supplied live position; fetching old history does not change that result. A truly empty complete source returns `200` with `events:[]`, `has_more:false`, `history_gap:false`, and an empty-position live cursor. If no eligible events are cached and the node is offline while source completeness is unknown, return `200` with the bounded cache page (possibly empty), `history_gap:true`, and `cold_source:"unavailable"`; `has_more` is false unless an exact source continuation is available. Do not claim empty history. A cursor from an older cache generation, an after anchor evicted from the cache, or a before-page anchor without an exact source continuation returns `410 cursor_expired`, includes the earliest retained cursor when one remains, and sets `history_gap:true`. A malformed, cross-session/kind, or future cursor returns `400 invalid_cursor`. The server never scans the entire native transcript to satisfy one API request.

During migration, `before_seq` and `after_seq` may remain accepted for the current v6 UI. They are deprecated, cannot be combined with the opaque cursor parameters, and must reject malformed values rather than silently starting at the tail. A follow-up frontend change can switch to cursor fields without changing the endpoint.

## Target ordinary message operation receipt

Request:

```http
POST /api/v1/sessions/{id}/messages
Content-Type: application/json

{"text":"continue the task","client_token":"ui-send-6b7f-message","model":"optional-explicit-override"}
```

Accepted/queued response:

```json
{
  "status": "queued",
  "operation_id": "opaque-operation-id",
  "command_id": "durable-command-id",
  "receipt_state": "queued"
}
```

An exact retry returns the same `operation_id`, `command_id` or queue item and its current status. If the original response was lost after transaction commit, retrying the same request with the original token recovers the receipt. A different body, runtime option, operation, session, or authorized operator with the same token receives `409 idempotency_conflict` with a fixed generic message; the response does not reveal the original body, token, command, or queue item. If the caller is not currently authorized for that session, existing `401`/`404` authorization behavior takes precedence and no receipt is disclosed. A terminal failure is returned as terminal and is never silently re-executed.

`client_token` is required, 1–128 ASCII characters from `[A-Za-z0-9._:-]`. The whole JSON request is limited to 320 KiB; text must be nonblank valid UTF-8 and is limited to 256 KiB. Missing/invalid tokens return `400 invalid_client_token`; oversized JSON or text returns `413 payload_too_large`. The versioned request digest uses the exact decoded text bytes (no trimming, case folding, or Unicode normalization) and the effective execution options captured inside the acceptance transaction. Omitted options resolve from the session's current runtime settings; exact replay may omit an option that was explicitly supplied originally when both resolve to the same captured effective value. Changed text or effective execution options conflict. The durable uniqueness binding includes authenticated operator, session, and operation kind. The raw token is not persisted in the operation table or command row; command rows use an operation-derived internal client token. Current operator/session permission is rechecked before receipt disclosure and before new command admission.

The operation row and either command row or prompt-queue row are committed atomically in `fleet.db`. The browser token digest is stored in the operation index; the existing `commands.client_token` receives an internal operation-derived token, never the browser's raw token. Transcript cache projection uses an operation-derived stable ingestion key and can be repaired after cache failure without repeating the command. Recovery reads the already-persisted command arguments or queue prompt, so the operation row does not duplicate the full text. Compact token/binding tombstones remain sufficient to reject a stale token after terminal command details are pruned. Retain these compact bindings for the lifetime of the token namespace; otherwise a late retry after cleanup could execute again. The event cache remains bounded and disposable; accepted command/receipt authority lives in the core database.

Responses remain HTTP 200 for an accepted operation and exact replay, with `operation_id`, the original `command_id` or `queue_item_id`, a current `receipt_state`, and the legacy `status` field. Running-session messages are admitted as one `prompt_queue` row and one operation receipt; they do not create a placeholder `session.queue` command. Queue claim, frozen-options `session.send` command creation, operation linkage, and transition to running commit in one core-database transaction. A disconnect before a command has been claimed leaves the direct command `queued`; the owning Node's next WSS connection attempts only never-sent session-message commands. `dispatched` records a Hub send attempt; `running` follows a valid Node acknowledgement; `dispatch_unknown` means the WSS handoff outcome cannot be proven and must not be retried automatically. A conditional durable claim ensures concurrent sends or a late ACK cannot cause a second send or regress the receipt. `succeeded`, `failed`, `cancelled`, `rejected`, and `timed_out` are terminal receipt states. A terminal replay returns the same IDs/state and performs no side effect. A disabled/revoked operator or unauthorized session gets the existing bounded `401 unauthorized`/`404 not_found` response before any receipt details are disclosed.

Accepted queue message bodies and execution-affecting fields are immutable. Before a durable queue item is claimed, the user may cancel it; the receipt becomes `cancelled`. Editing, reordering, requeueing, or deleting a claimed operation returns `409 queue_item_conflict`. A cancellation while transcript projection is pending retains the queue row as the bounded recovery source until projection completes; the client may then delete the cancelled queue row.

Implementation state: core migration 007 adds `session_message_operations`, token/request digests, captured effective options, receipt state and stable command/queue references, nullable unique `prompt_queue.operation_id`, and filtered recovery/link indexes. The receipt contains no prompt/token text. Exact retries restore the original IDs and status after Hub restart or lost HTTP response. Cache projection is inserted once by the stable operation key: replay returns the original event identity and does not advance sequence or broadcast twice. A cache projection failure stays marked and is repaired by exact replay or a bounded indexed maintenance pass using the already-persisted command/queue body; command pruning preserves a command while it is the only source for a pending projection. Recent legacy `session.send` commands with raw browser tokens are adopted only when operator, session, action, exact body and explicit execution options can be proven; a legacy `session.queue` token is not adopted because its queue row and execution settings cannot be reliably linked. This is backend implementation progress on the active development branch, not a release claim.

Interaction questions and approval answers are a different action, still bound to their native `request_id` and current offer/options. They must not be represented as ordinary appended user text.

## Session metadata and evidence

The public session DTO may include:

- Native session title, engine/client family, model, mode, effort, account slot, and timestamps only when the node/native source actually provides them. `duration_seconds` is computed only from observed native start/end times, or from observed start time to the current time for a live session; it is unknown when no native start time is available.
- Per-field provenance such as `native_metadata`, `native_transcript`, `protocol_negotiation`, `hub_observed`, `computed_from_observed_timestamps`, `unsupported`, or `unknown`.
- Capture quality is `bounded_recent`, `bounded_summary`, `partial`, `unsupported`, `unavailable`, `exact`, or `unknown`. Discovery stays `bounded_recent`; it never claims a complete inventory.
- Capabilities that are factual and observed. Capability evidence never grants authorization; every mutation still checks operator identity, session ownership, node state, and action policy.

Do not expose local filesystem paths, native SQLite rows, raw ACP frames, process arguments, account credential files, OAuth URLs, tokens, or unredacted command output. The legacy `work_dir` DTO key is a path-free project display label only. Missing model, client version, duration, reasoning, or tool evidence is `unknown`/`unsupported`, never a value inferred from the Agent family.

## AGY ACP runtime and acceptance gates

On current `main`, AGY interactive sessions use the official `agy acp` protocol through a persistent runtime owned by the Node. The runtime is keyed by the Hub session and selected profile, reuses its ACP child across turns, and expires it after 20 minutes idle unless AGY still reports pending replies or active child work. Neither the browser nor Hub starts the process or reads the profile files. PR205 replaced the preview flag with this default node-side route; the code has not yet received installed-binary acceptance or production node rollout.

Login is user initiated through the authenticated Node AGY login endpoints. New sessions may resolve an explicitly supplied account slot, or resolve a selected `rotation_group` once to a slot for compatibility with the current session-creation UI. The resolved slot is returned with the session and remains pinned. A quota failure marks that slot's quota state and terminates the turn; it never retries or reconstructs the prompt on another account. A native ID with no persisted slot cannot be resumed by selecting a group member: the Node fails with `agy_acp_account_binding_required`. Once an AGY session has a native ID, browser message options and `PATCH /api/v1/sessions/{id}/runtime` cannot rebind its account slot or rotation group; both return `409 session_account_pinned` without changing settings or creating an operation. Same-token receipt recovery is unaffected.

ACP execution uses the selected profile's existing credentials. For isolated slots, missing detectable authentication fails before session startup; the execution path does not launch the user login flow. It may call the protocol's advertised `authenticate` method to bind that profile's credential source. A session stores and resumes the exact ACP native session ID only when resume is negotiated. Resume failure, missing capability, closed process, or uncertain prompt delivery returns a bounded failure/unknown result and does not create a sibling session, select the newest session, switch account, or fall back to print mode. Slot 0 keyring-only and installed-binary inherited-auth compatibility remain unverified.

ACP protocol details stay in `internal/node/agents`; signed command and permission answer DTOs stay in `internal/protocol`; Hub authorization and durable receipts stay in `internal/hub/session` and `internal/hub/store`. Native permission requests use the existing question/answer HTTP surface with additive `delivery:"native_permission"`. The Hub takes the originating `command_id` from its owned pending question, never from browser input, and includes it in signed `session.answer` args. Node binds the answer to the exact session, native request, command, process incarnation, deadline and offered option. Reuse, stale process IDs, mismatched commands or unoffered options cannot reach the peer. An exact offered display label alongside the selected ID is accepted for current UI compatibility; arbitrary freeform text is cancelled. This operation never becomes ordinary prompt text. Optional model/mode changes require negotiated support.

Old AGY print/native sessions remain readable. They gain writable ACP continuation only after exact-ID resume has been verified. If not, they are explicitly read-only for continuation, and the operator starts a new ACP session by choice.

## Error and privacy contract

All API errors use the existing JSON error envelope. Stable errors include `unauthorized`, `not_found`, `invalid_cursor`, `cursor_expired`, `invalid_limit`, `unsupported_cursor_filter`, `invalid_client_token`, `idempotency_conflict`, `payload_too_large`, `session_not_controllable`, `session_account_pinned`, `node_offline`, and `internal_error`. Internal SQLite errors, native paths, SQL, credentials, raw subprocess stderr, raw ACP frames, original conflicting request content, and stack traces never appear in the public body.

## Implementation status and validation

PR205 (`cdf5b5fa`, CI run `48620655559`) merged the T3-style node-owned AGY ACP runtime and authenticated login operations to `main`; Linux race/cross-build, Windows Go, frontend build/E2E, and GitGuardian checks passed. The production Hub/node baseline remains the previously verified v6.6.3 source `ecd2a393`; PR205 has not been deployed to production nodes. Installed AGY behavior on macOS and Windows, user-driven login, legacy-session exact resume, permissions, cancellation, and process cleanup remain acceptance gates. Fixtures do not prove vendor compatibility. Generic ACP questions, active steer, usage/cost and subagent extensions are supported only where explicitly negotiated/observed; reasoning is exposed only from native thought updates, and the current UI-compatible kind is `thinking`.

Core schema is v9: retain published 006 Turn timeline unchanged, then apply 007 message receipts, 008 directory sequence and 009 observation evidence. Cache schema is v2. New observation columns are nullable `client_version`, `native_started_at`, `native_ended_at`, bounded `evidence_json` and bounded `capture_quality`. Old nodes that omit fields preserve earlier observations. No native start/duration is inferred from Hub first observation. Each migration is transactional; recovery tests inject failures at every DDL/data-copy boundary and verify schema/version/FTS rollback and successful retry. Unsupported/corrupt schemas fail closed without resetting source data.

This backend contract preserves the current message route/request and event fields, but full client recovery and directory pagination require the follow-up UI token/cursor adoption described above. The additive event cursor fields are safe for current TypeScript callers that ignore them; current UI behavior for `410 cursor_expired` still needs an explicit recovery-state update before claiming complete history navigation.
