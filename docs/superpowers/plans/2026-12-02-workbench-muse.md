# Workbench Muse W5 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `executing-plans` to implement this plan task by task. The parent dispatches work within the file boundaries below, owns shared-file integration, and reviews evidence before each checkpoint. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an independently gated, account/revision-bound Muse source to the four-pane Workbench, with bounded catalog/history reads, original Muse mutation authority and strict read-only recovery.

**Architecture:** W5 is an adapter over `MuseService` and `MuseRepository`, not a replacement Muse lifecycle. Existing `platform.db` holds only a bounded catalog and immutable server-only bindings; existing private `state/muse/muse.db` retains execution receipts and a small W5 proof index in the same claim transaction. The browser receives opaque account/session/approval references, and source writes remain protected by the existing account lease, original fingerprint/idempotency rules and current Fleet-owner authorization.

**Tech Stack:** Existing Python 3.10+/Flask, SQLite WAL, AES-SIV Workbench token codec, `MuseClient` encrypted gateway, static JavaScript/IndexedDB, pytest and installed Chrome/Playwright fixtures. No new database, external queue, model invocation, browser login or upstream source copy.

## Status, sources and constraints

**Status: M1–M6 W5 source, persistence, service, original-authority recovery, shared-pane frontend, composition, security and release wiring are integrated on the current feature branch. Current exact verification is 319 backend passes, 253 frontend/Chrome passes plus 2 subtests, and 92 compatibility passes with 1 skip; frontend/security/integration checkpoint is `c369ca6`.** The upstream catalog remains `partial` because no pagination contract has been verified. All W5 gates remain off. Tests use isolated databases, injected source fixtures and local Chrome; no real Muse account/model or production database was exercised. Production release remains blocked by insufficient verified space for the complete pre-change snapshot.

Read [W1–W5 plan](2026-12-02-agent-workbench.md#task-w5-muse-typed-binding-and-bounded-catalog), [subsystem W](../../development/agent-workbench/subsystems.md#w通用会话工作台草稿与收件箱), [delivery register](../../development/agent-workbench/delivery.md#交付登记表), [Muse workspace](../../platform/muse-workspace.md) and [research/licensing](../../development/agent-workbench/references.md) first. W5 changes neither the existing Muse browser-bridge Workflow adapter nor its journal/registration protocol.

- Check branch, status and worktrees before editing; use the current feature branch and preserve unrelated changes. UTF-8 without BOM. No production mutation, real model, account import, cookie access or source upload is authorized by this plan's test steps.
- Preserve the old `/api/platform/v1/muse/*` bodies, account/default selection, receipt IDs, settings, six-pane Muse page, auto-approval worker and Workflow registrations. New W5 writes use explicit account/revision only; no default or alternate account fallback.
- Normal owner access to Muse already exists through `platform_muse`. W5 uses an **exact endpoint allowlist**, current active actor and owned account checks; do not add the whole Workbench blueprint to `USER_BLUEPRINTS` or grant native/workflow authority.
- `confirmed` is an upstream acknowledgement, never task completion. Cancellation ack does not prove stop. `unknown`/`dispatching` never trigger automatic replay, fallback, new session creation or account switch. An explicit retry of a definitely-not-dispatched receipt may reuse the original operation only through original Muse authority.
- Catalog refresh is explicit and bounded. A missing upstream paging contract means `partial` even for a short/empty successful response. Never pass invented `limit`, `cursor`, offset or session-detail parameters to Muse, never claim completeness by slicing an unbounded list.
- W5 receipt GET opens **all local SQLite connections `mode=ro`, `PRAGMA query_only=ON`**, does no network call, account lease, key creation, schema initialization, audit, prune, stale-claim update or business write. It may conservatively project stale dispatching as unknown without changing the stored row.
- Live remote history/approval reads use the existing lease, which writes lease metadata. This is explicitly different from strict local recovery GET. Do not describe the existing lease-based live read as a zero-write SQLite path.
- No cross-database atomicity claim. Platform catalog/binding transaction, Muse receipt/proof transaction and Fleet-account operation lease are separate authorities, migration transactions and restore points.

## Local implementation closure

| Task | Implementation/evidence | Remaining boundary |
|---|---|---|
| M1–M2 | `3c0ddf1`, strict contracts and catalog/binding storage; repository/composition migration | Historical RED output is not reconstructed |
| M3–M4 | `7aef681`, bounded original source authority and strict RO receipts | Upstream pagination remains unverified/partial |
| M5 | `c369ca6`, shared four-pane integration and production-composition Chrome recovery/isolation | No real Muse account/model |
| M6 | `c369ca6`, gates/security/release tests; core 319 passes and frontend union 253 passes + 2 subtests | Production backup/release gate remains blocked |

The task checklists below preserve the original procedure. This table records verified implementation scope without inventing missing historical RED evidence.

## Audited source facts

| Existing source | Actual behavior | Required W5 consequence |
|---|---|---|
| `hub/application/muse_service.py:sessions` | One `client.request('GET','/api/session/list', {'include_peer_sidechats':True})` under `_lease`; no limit/cursor/complete marker is requested or established. | Explicit bounded refresh; source remains partial under current protocol. Local catalog pagination is not upstream pagination. |
| `hub/integrations/muse/client.py:request/_response` | Fixed gateway, no automatic write replay, timeout default 20s; accumulated response bounded by protocol `MAX_BODY=8 MiB`. Credential acquisition can perform additional bounded auth calls. | Add an optional smaller response budget without changing old defaults; W5 session list uses one gateway request at most, 256 KiB body cap. No recursive scan. |
| `MuseService.history` | `/chat/history` has `limit=60`/`before_seq`; `after` may pull up to ten extra pages, returning continuation. | W5 dedicated single-page history path; never call old `after` drain loop for each pane. Preserve old method. |
| `hub/domain/workbench.py:WorkbenchTokenCodec` | Source ref binds actor/kind/source ID only; `DirectoryKind` is platform/native. Generic type mentions Muse but does not bind its account/revision. | Bind opaque ref to an immutable server row containing all Muse dimensions; distinct encrypted account/cursor/approval purposes. Do not cast an upstream ID to an existing ref. |
| `hub/infrastructure/muse_repository.py:_connect` | Lazy private directory/key/database creation, schema migration and read/write SQLite connection; even `account`/`list_accounts` use it. | Add a separately validated read-only connection/metadata/receipt API; missing store returns unavailable and creates nothing. |
| `MuseService.status → repository.audit` | `audit` marks old dispatching unknown and prunes/moves receipts/tombstones before selecting 50 rows. | Never recover through status/audit or use an audit list absence as not-found evidence. |
| `MuseRepository.account_lease/account_change` | Cross-process private SQLite lease fences account import/disconnect; changes wait for active leases, revisions monotonically advance across reconnect. | Reuse original exact account/revision lease for remote operations and fail on stale bindings. |
| `MuseRepository.claim/finish` | Receipt fingerprint is SHA-256 of `json.dumps([action,data],sort_keys=True,ensure_ascii=False)` with default separators; primary key `(owner,account_id,request_id)`; connection revision checked. `retryable` may be claimed again; unknown is not resent. | Preserve exact serializer/namespace; W5 proof metadata participates in that same claim transaction, rather than reconstructing/duplicating execution state. |
| `MuseRepository._prune_receipts` | Terminal receipts move to tombstones, which are capped and can eventually disappear. | A retained W5 token/proof binding prevents an old operation from being treated as new after source receipt compaction; missing retained source evidence is 410/unavailable. |
| `MuseService.decide` | `allow_once`/`deny`; native revision is strict nonnegative int; original request key `approval:<upstream-id>:<revision>` gives one decision per native revision. | Keep that source request ID; resolve opaque approval ref and recheck current exact session/revision before original decide. Do not invent independent approval idempotency. |
| `hub/accounts/store.py:background_operation` | Renewable account operation lease is fenced against Fleet-account deactivation. | Wrap W5 remote mutations in the injected owner operation context; no new authorization store. |
| `frontend/assets/views/muse/{model,cards}.js` | Pure event projection/card rendering already exists; old Muse page owns separate polling/layout. | Reuse sanitized rendering primitives only, not `mountMuse` or its six-pane scheduler. |
| `deploy/auto_release.py` | Full release database inventory already includes `state/muse/muse.db`; schema fingerprint explicitly selects optional domain markers. | Add W5 marker fingerprints and full-file restore tests; do not claim platform backup includes Muse credentials or DB. |

## Locked identities and DTOs

All new public objects require exact `schema_version:1`; unknown fields fail with fixed secret-free errors. Integers use `type(value) is int` and JavaScript safe bounds. Revisions are canonical decimal strings `1..2**53-1`; no bool/float/leading zero. All strings reject C0/DEL, surrogate and excess UTF-8 length. Request tokens use current URL-safe profile-token grammar `[A-Za-z0-9][A-Za-z0-9._~-]{0,127}`; only SHA-256 digests enter recovery URLs.

### Server-only binding

```python
@dataclass(frozen=True)
class MuseWorkbenchBinding:
    binding_id: str                 # wmb_ + 32 lower hex; never reused
    owner_id: str
    account_id: str                 # native account identifier, not public
    connection_revision: str
    upstream_session_id: str        # existing Muse identifier grammar, <=180
    catalog_generation: int
    created_at: str
```

Unique immutable tuple `(owner_id,account_id,connection_revision,upstream_session_id)`. One native ID under two accounts/revisions gives distinct binding IDs/refs. A binding ref uses existing `encode_ref(actor,'muse',binding_id)`; `decode_ref` returns only this private binding ID, after which every operation checks the entire row and current account revision. Do not expose `sourceId`, native account ID, upstream session ID, credential, provider URL or private table key to the pane/client/IndexedDB. Profile/native/queue code cannot decode or mutate Muse bindings.

Dedicated AES-SIV token purposes are `muse-account-v1`, `muse-catalog-cursor-v1`, `muse-history-cursor-v1`, `muse-approval-v1`. Define `MuseWorkbenchTokenCodec(WorkbenchTokenCodec)` in the new `hub/domain/workbench_muse.py`; inherit the existing binding-ref codec and add named public Muse token methods there. Do not modify the shared W1 codec or call its private `_encode/_decode` from unrelated modules. Account token contains actor scope, exact internal account/revision, version. Cursor includes actor, account-token digest, local insertion high-water, before key, schema and filter digest; history cursor includes binding ID, direction and exact `before_seq`. Approval token includes binding ID, exact upstream approval ID and `message_revision`. All remain authenticated ciphertext; authority is always rechecked.

### Public envelopes

```json
{"schema_version":1,"enabled":true}
```

Account-list response is exactly `{schema_version:1,accounts,source_status,warning_codes}`; each account is exactly `{account_ref,label}`. Only currently owned connected accounts; max 100. If inventory exceeds 100 return first 100 and `source_status:"partial", warning_codes:["account_inventory_bounded"]`; never enumerate credentials. Capability discovery does not call upstream or `status`.

Catalog item exactly reuses `WorkbenchSessionSummary.to_dict()` fields and adds **no** raw identity. `ref.kind="muse"`, `agent_family="muse"`, node/project fields null unless separately authorized true facts exist; `activity_state` is `unknown` unless the bounded source explicitly proves running/idle. `capabilities` is exactly `{read:bool,message:bool,control:bool}`; presence in catalog alone never grants writes. Display title is bounded public text (120 codepoints/512 UTF-8 bytes), not HTML; unknown title is a fixed label.

```json
{"schema_version":1,"items":[],"next_cursor":null,"source_status":"partial","warning_codes":["upstream_pagination_unverified"],"refreshed_at":"2026-12-02T00:00:00Z"}
```

`next_cursor` only pages the bounded **local** insertion snapshot, at most 50 items/query; HTTP default is 50, the repository default is 16, and the UI explicitly requests 16. `refreshed_at` is nullable. Snapshot freezes insertion scope only, not remote state or mutable summaries. Cache older than 60s is partial with `catalog_stale`; current account revision mismatch is 409 and no items. No complete marker exists under the audited upstream protocol, so successful refresh remains partial.

History response: `{schema_version:1,ref,events,older_cursor,source_status,warning_codes}`. At most 60 public events, 512 KiB decoded page and one upstream `/chat/history` call; `older_cursor` reflects a decreasing validated sequence only. Each event is exactly `{event_ref,sequence,role,text,status,cards}`: event_ref is `opaque_reference(actor,'muse-event-v1',binding_id+':'+sequence)`, sequence a canonical nonnegative safe decimal string, role `user|assistant|system`, text public string, status `unknown|running|completed` for this event only. Cards are exactly `{type:'browser_activity',title,site_host,status,step_count}` with title<=160 codepoints, site_host a validated hostname or null, status `unknown|running|completed|failed`, step_count strict int 0–100000 or null; max 8 cards/event. No screenshot/resource path or arbitrary nested payload. Normalize only allowlisted public text/cards; native session/approval/request IDs, raw payloads, hidden events, credentials and arbitrary resource paths never pass through. An oversized/invalid event is omitted with `partial`, never split into invented events. Per-event retained public payload max 16 KiB; one pane cap is existing 500 events/1 MiB and four panes total.

Approval response: `{schema_version:1,ref,items,source_status,warning_codes}` with max 100 entries/256 KiB and one `/approvals` call. Item exactly `{approval_ref,summary_code,message_revision,allowed_decisions}`; summary code fixed `muse_permission_request`, decisions exactly `['allow_once','deny']`. Include only upstream approvals with explicit trustworthy session/thread scope equal to the bound source, pending status and strict revision; ambiguous/taskless/cross-session entries are omitted with partial. W5 does not surface auto-approve settings or enable any background approval.

Mutation response: `{schema_version:1,ref,protocol,token_digest,state,proof}`. `protocol` is `muse_send_v1|muse_cancel_v1|muse_decision_v1`; source state is `confirmed|rejected|unknown|dispatching|retryable`. Proof exactly `{algorithm:'sha256-workbench-muse-operation-v1',digest:<64lowerhex>}`. Unknown upstream result bodies/error details are not public. Receipt GET response adds `recovery_state:'confirmed|rejected|unknown|unavailable'`; `retryable`/`dispatching` never become accepted or automatically repeated.

## HTTP, storage and limits

New separate blueprint `workbench_muse`, prefix `/api/workbench/muse`; every response/error no-store, existing Origin check on mutations, query multivalue/unknown-field rejection. Bodies max 40 KiB. Limits are parser constants and SQL/transport limits, never CSS/client-only limits.

| Method/path under prefix | Strict input | Effect |
|---|---|---|
| `GET /capabilities` | no query/body | Actual composed W5 service only; gate off 404, old Hub missing capability means disabled. |
| `GET /accounts` | no query | RO metadata only; no status/audit or upstream. |
| `GET /catalog` | one account_ref; limit 1–50 default 50; optional cursor | RO local page only; no refresh, binding creation or eviction. |
| `POST /catalog/refresh` | `{schema_version:1,account_ref,request_id}` | Explicit refresh with one upstream bounded list; rate one/account/30s, max one in flight; response exactly `{schema_version:1,request_id_digest,generation,state,catalog}`. Replay returns original generation/state and a separately current-authorized local catalog; it never reruns upstream. |
| `GET /sessions/<ref>/open` | no query | RO binding/account validation and typed `{schema_version:1,ref,capabilities}`; no raw upstream target or auto-created session. |
| `GET /sessions/<ref>/history` | optional opaque cursor only | Live bounded single-page upstream read under original account lease. |
| `GET /sessions/<ref>/approvals` | no query | Live bounded explicit-scope approval read under original lease. |
| `POST /sessions/<ref>/messages` | `{schema_version:1,request_id,text}` | Existing Muse send with exact frozen binding; no new side-chat path or reply override in W5 v1. Text 1–30000 codepoints, UTF-8 <=32 KiB. |
| `POST /sessions/<ref>/cancel` | `{schema_version:1,request_id}` | Existing Muse cancel only; close pane never invokes this. |
| `POST /sessions/<ref>/decisions` | `{schema_version:1,request_id,approval_ref,decision}` | Recheck exact current approval scope/revision, then original `decide`; no arbitrary native approval ID. |
| `GET /sessions/<ref>/receipt` | exact protocol, token_digest, payload_digest | Strict all-local RO recovery; no POST retry or upstream proof guessing. Missing known operation 404; retained proof without source evidence 410; store/schema unavailable 503. |

The browser constructs `/workbench?kind=muse&ref=<canonical opaque ref>` only through strict internal routing. Reject extra/duplicate arguments, fragments and noncanonical encoding. Existing `/muse` links/page remain valid. W5 discovery is independent of W1/W3; disabled W5 cannot be inferred from a generic `SourceKind` enum.

### Platform schema and backup

Explicit `platform_workbench_muse_catalog_v1`, marker `workbench_muse_schema_meta(singleton,schema_version,minimum_reader_version)=(1,1,1)`. Preserve global platform schema and W1/W3 markers.

```sql
CREATE TABLE workbench_muse_bindings (
 binding_id TEXT PRIMARY KEY NOT NULL, owner_id TEXT NOT NULL,
 account_id TEXT NOT NULL, connection_revision TEXT NOT NULL,
 upstream_session_id TEXT NOT NULL, catalog_generation INTEGER NOT NULL,
 created_at TEXT NOT NULL,
 UNIQUE(owner_id,account_id,connection_revision,upstream_session_id));
CREATE TABLE workbench_muse_catalog (
 catalog_cursor INTEGER PRIMARY KEY AUTOINCREMENT,
 binding_id TEXT NOT NULL UNIQUE REFERENCES workbench_muse_bindings(binding_id),
 owner_id TEXT NOT NULL, account_id TEXT NOT NULL, connection_revision TEXT NOT NULL,
 display_name TEXT NOT NULL, activity_at TEXT, activity_state TEXT NOT NULL,
 refreshed_at TEXT NOT NULL, source_status TEXT NOT NULL);
CREATE INDEX idx_workbench_muse_catalog_owner_account_cursor
 ON workbench_muse_catalog(owner_id,account_id,connection_revision,catalog_cursor);
CREATE TABLE workbench_muse_refresh_state (
 owner_id TEXT NOT NULL, account_id TEXT NOT NULL, connection_revision TEXT NOT NULL,
 generation INTEGER NOT NULL, state TEXT NOT NULL, warning_code TEXT,
 refreshed_at TEXT, request_id_digest TEXT, request_digest TEXT,
 PRIMARY KEY(owner_id,account_id,connection_revision));
CREATE TABLE workbench_muse_refresh_receipts (
 owner_id TEXT NOT NULL, account_id TEXT NOT NULL, connection_revision TEXT NOT NULL,
 request_id_digest TEXT NOT NULL, request_digest TEXT NOT NULL,
 generation INTEGER NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL,
 PRIMARY KEY(owner_id,account_id,connection_revision,request_id_digest));
```

Add immutable-binding UPDATE/DELETE triggers. Cap 100 accounts/owner, 200 catalog/binding rows per account revision, 10000 retained bindings/owner across revisions and 10000 refresh receipts/owner; reject new creation at cap, never repoint/reuse an old binding or silently evict a receipt. Refresh state values are `refreshing|partial|unavailable`; receipt terminal values are `partial|unavailable`. The initial explicit POST atomically claims state+receipt before releasing its platform writer for network. Success/error atomically records result and catalog generation; crash leaves `refreshing`, which GET never mutates. A subsequent **explicit new** refresh may mark a >90s stale claim unavailable before claiming a new generation; original-token replay returns its metadata state without network. Version-one hard caps avoid an unbounded cleanup job; explicit future compaction requires its own reviewed contract. Refresh does not delete missing rows as proof of upstream deletion; stale rows are partial and every remote operation still checks its source/account.

Migration uses existing `PlatformBackupService` pre-change platform DB+artifacts unit, writer freeze, inspect again after `BEGIN IMMEDIATE`, then DDL/index/marker verification and rollback on error. Backup failure means zero schema writes. Add ordinary startup validation before base DDL even when W5 gate off; wholly absent optional domain allowed, partial/future/malformed index rejected. Add independent marker to deployment schema fingerprints and platform backup/restore validation.

### Muse receipt proof schema and backup

Existing private `muse.db` receives independent `muse_workbench_receipt_meta(1,1,1)` and:

```sql
CREATE TABLE workbench_muse_receipt_bindings (
 owner TEXT NOT NULL, account_id TEXT NOT NULL, connection_revision INTEGER NOT NULL,
 binding_id TEXT NOT NULL, protocol TEXT NOT NULL, token_digest TEXT NOT NULL,
 payload_digest TEXT NOT NULL, source_request_id TEXT NOT NULL,
 source_action TEXT NOT NULL, source_fingerprint TEXT NOT NULL, created REAL NOT NULL,
 PRIMARY KEY(owner,account_id,connection_revision,protocol,token_digest));
CREATE INDEX idx_muse_workbench_proof_source
 ON workbench_muse_receipt_bindings(owner,account_id,source_request_id);
```

Immutable proof rows; 10000/owner/account cap, reject new proofs rather than evict unresolved or token evidence. Do not store message/decision body, cookies, native result bodies or source execution state in this table. It links to the original authority receipt only. Approval requests with the same upstream approval revision share the original source request ID: allow distinct client token proof rows to point to that same source operation. The source lookup index is nonunique, and original `receipts` PK enforces one dispatch. Test this exact fan-in behavior before migration checkpoint.

Explicit migration only; existing Muse lazy `_init_schema` must validate an installed optional marker before any old DDL, not create W5 state. Prebackup is a private 0700 directory with SQLite online copy of `muse.db`, the existing credential key as a 0600 same-unit restore file and integrity/hash manifest; no credential material appears in output. Verify source regular files, no symlink, existing key permissions, DB integrity and unique absent destination. Do not initialize a missing Muse DB/key merely to migrate W5. Platform and Muse backups are separate restore points; one migration failure cannot roll back or authorize restore of the other database. Never copy Muse credentials into platform artifacts.

### Receipt proof and lock order

Public operation proof is SHA-256 of canonical UTF-8 JSON with sorted keys, compact separators, no NaN: `{schema_version:1,ref,protocol,request_id,payload}`. Send payload exactly `{text:<original untrimmed text>}`, cancel `{}`, decision `{approval_ref,decision}`. Client computes this independently before awaiting network and persists the frozen operation in its scoped journal.

For send/cancel derive source request ID `w5_ + SHA256(canonical([owner,binding_id,protocol,token_digest]))`, fitting existing Muse identifier grammar. It intentionally excludes payload digest so token reuse with changed text/action cannot create a second source ID. Decision keeps original `approval:<native-approval-id>:<native-revision>` source key. W5 proof row includes exact original source fingerprint from the **same** data builder used by old send/cancel/decide; do not copy a second serializer into the Workbench layer.

Extend existing mutation methods with keyword-only optional immutable `workbench_receipt_binding=None`; old callers and outputs unchanged. Pass it through `_mutate` into `MuseRepository.claim` as a keyword. In the existing claim `BEGIN IMMEDIATE`: validate exact account revision, resolve/compare existing proof token, detect conflicting binding/proof/source fingerprint, then either return original source receipt/tombstone or insert source claim plus proof atomically. If a retained proof exists but its source receipt/tombstone is gone, return 410 and never insert/redispatch. An exception after either insert rolls back both. `finish` remains source authority; no W5 state mirror is updated.

Lock order is Fleet owner operation lease → original Muse account lease → short Muse DB claim transaction. Platform binding read transaction closes **before** remote operation; never hold a platform writer while waiting for network, lease, credentials or another DB. Recheck current binding owner/account/revision after entering original lease; account change waits for that lease, and new operations after change fail. Exact approval is re-read with one bounded `/approvals` response under the same lease immediately before original `decide`; expose a leased private helper so existing `decide` and W5 reuse the same builder/claim rather than acquiring nested leases. Deactivation/import cannot be declared atomic with an already accepted upstream command; original receipts remain immutable evidence.

## Ownership and task sequence

| Owner | Task/files | Reviewable boundary |
|---|---|---|
| Core worker | M1/M2: `hub/domain/workbench_muse.py` has the strict domain contracts and 23 focused tests; create `hub/infrastructure/platform_db_workbench_muse.py`, tests | Strict identities, platform storage, bounded refresh envelopes, migrations; no shared frontend/network writes. |
| Muse authority worker | M3/M4: `hub/infrastructure/muse_repository.py`, `hub/application/muse_service.py`, `hub/integrations/muse/client.py`, new RO/proof tests | Small upstream response budget, source transaction proof, original lease and strict RO recovery; parent owns shared merge. |
| UI worker | M5 after DTO freeze: new `frontend/assets/api/workbench-muse-contracts.js`, `frontend/assets/views/workbench/muse-pane.js`, browser fixture | Pure parser and independent source adapter; parent owns shared client/router/panes integration. |
| Parent | M6: config/composition/routes/accounts, Workbench shared parser/reader/panes/journal, release fingerprints/whitelist/docs | Gate closure, owner security, full regression and release/rollback evidence. |

### Task M1: Pure identity, versioned contracts and failure cases

**Files:** create `hub/domain/workbench_muse.py`, `tests/test_workbench_muse_domain.py`; leave shared `hub/domain/workbench.py` unchanged.

**Interfaces:** `MuseWorkbenchError(code,status)`, immutable `MuseWorkbenchBinding`; `validate_muse_request(protocol,raw)`, `operation_digest(ref,protocol,request_id,payload)`, `serialize_catalog_page(page)`. New `MuseWorkbenchTokenCodec` adds `encode/decode_muse_account`, `encode/decode_muse_catalog_cursor`, `encode/decode_muse_history_cursor`, `encode/decode_muse_approval`; inherited source refs continue pointing only to `wmb_` binding IDs. DTOs and signatures use the locked section above.

- [ ] Add tests for exact envelope/version, strict revision/token, account/ref/cursor actor tamper, two account/revision same upstream ID, cross-kind confusion, huge text/surrogates, hidden fields and no source identity in public serialization.
- [ ] Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workbench_muse_domain.py -q -p no:cacheprovider`; capture missing-module/symbol failure before writing domain code.
- [ ] Implement immutable types and canonical proof using the exact serializer; use AES-SIV purpose separation through named codec methods. Add executable proof test:

```python
def test_proof_keeps_whitespace_and_account_bound_ref(ref_a, ref_b):
    from hub.domain.workbench_muse import operation_digest
    first = operation_digest(ref_a, 'muse_send_v1', 'request-1', {'text': '  继续🌲\n'})
    assert first != operation_digest(ref_a, 'muse_send_v1', 'request-1', {'text': '继续🌲'})
    assert first != operation_digest(ref_b, 'muse_send_v1', 'request-1', {'text': '  继续🌲\n'})
```

- [ ] Run the contract file plus `tests/test_workbench_service.py`; parent reviews exact DTOs before other workers consume them. Checkpoint exact files as `feat(workbench): define revision-bound Muse contracts`.

### Task M2: Platform catalog/binding repository and explicit migration

**Files:** create `hub/infrastructure/platform_db_workbench_muse.py`, `tests/test_workbench_muse_repository.py`; the repository suite covers platform catalog migration and backup/fingerprint seams.

**Interfaces:** `WorkbenchMuseRepository.inspect()`, `.migrate(enabled,backup_root)`, `.get_binding(owner,binding_id)`, and `.page(owner,account_id,revision,limit=16,snapshot,before)` use strict limit 1–50. Explicit refresh uses separate `.claim_refresh(...)` and `.complete_refresh(...)` transactions around the bounded network request; there is no combined `.apply_refresh` call holding a writer during source access. Construction and absent/disabled migration do no I/O. The private page contains public summary metadata plus server-only `binding_id`, never upstream/account IDs; the service alone issues public refs. Observation is `{items,source_status,warning_codes,observed_at,complete:false}` and at most 200 source metadata rows; no raw remote object is persisted.

- [ ] Test no I/O disabled/missing store, nullable/missing/future marker and broken index, two-connection schema race after preflight, interrupted DDL, absent/failed backup, immutable binding, one-account cap, total-owner cap, indexed 50-row seek and stable local insertion ordering.
- [ ] Capture red run with `python3 -m pytest tests/test_workbench_muse_repository.py -q -p no:cacheprovider` before implementation.
- [ ] Implement the exact tables/indices/triggers/marker and guarded transaction. Repository local reads use `mode=ro`; refresh transaction does not call any source service. Stale account rev is rejected before catalog rows are returned. Missing source rows remain partial, not resolved/deleted.
- [ ] Add crash test that commits refresh metadata and bindings/catalog as one platform transaction; injected error leaves original fingerprint and request receipt unchanged. Repeated request with changed account/payload conflicts; replay is metadata-only and performs no upstream request.
- [ ] Run the two new files plus `tests/test_platform_backup.py tests/test_platform_backup_encrypted.py tests/test_platform_schema_concurrency.py tests/test_workbench_repository.py`; require fresh green and parent review before `feat(workbench): persist bounded Muse catalog bindings`.

### Task M3: Bounded upstream adapter and authorized single-page readers

**Files:** modify `hub/integrations/muse/client.py`, `hub/application/muse_service.py`; create `hub/application/workbench_muse_service.py`, `tests/test_workbench_muse_upstream.py`, `tests/test_workbench_muse_service.py`. Preserve old `sessions/history` defaults and old `MAX_BODY` behavior.

**Interfaces:** `MuseClient.request(...,max_response_bytes=MAX_BODY)` with strict positive int <=MAX_BODY; `_response` receives that budget and rejects before content growth exceeds it. `MuseService.workbench_catalog_page(owner,account_id,expected_revision)` makes one existing list request with 256 KiB budget; `.workbench_history_page(owner,session_id,before,account_id,expected_revision)` makes one limit=60 request/512 KiB budget. `WorkbenchMuseService.accounts/catalog/refresh/open/history/approvals` implements locked routes and returns only strict DTOs; it cannot read credentials outside original Muse service.

- [ ] Add literal upstream fixtures whose list has no paging fields, is empty, has >200 entries, repeats IDs, carries malicious fields, or streams >256 KiB. Assert gateway call count=1, no invented upstream query parameters, bounded accumulator and no complete source status.
- [ ] Capture red run of `tests/test_workbench_muse_upstream.py tests/test_workbench_muse_service.py`.
- [ ] Implement source normalization with <=200 iteration budget and metadata-only rows. If response exceeds budget, report unavailable with `upstream_response_bounded`; do not parse a truncated JSON prefix. A valid no-pagination response always reports partial with `upstream_pagination_unverified`; excess item count reports partial and only first 200 normalized rows. Refresh rate/inflight state is durable and request-scoped; no startup thread or GET-triggered refresh.
- [ ] Implement single-page history and approvals with strict sequence/scope checks and reusable public projections; no old after-cursor ten-page drain, raw history fallthrough or fabricated token stream. Empty pending list is not proof that a previous approval was decided. Unsupported cards render generic bounded text; W5 v1 omits resource downloads and reply-to overrides.
- [ ] Add two real Muse-repository instance/barrier tests: account reimport waits while list/history lease active; changed revision makes subsequent open/history/mutation fail with no fallback. Add owner revoked between catalog and open/refresh cases.
- [ ] Run new files and `tests/test_muse_native.py tests/test_muse_workspace.py tests/test_muse_startup.py`; parent reviews old output compatibility and byte budgets before `feat(workbench): add bounded Muse source reads`.

### Task M4: Source-transaction proof and strict RO receipt recovery

**Files:** modify `hub/infrastructure/muse_repository.py`, `hub/application/muse_service.py`, `hub/application/workbench_muse_service.py`; create `tests/test_workbench_muse_receipts.py`, `tests/test_workbench_muse_receipt_migration.py`. Parent integrates the explicit migration gate and release fingerprint.

**Interfaces:** `MuseRepository.inspect_workbench_receipts()`, `.migrate_workbench_receipts(enabled,backup_root)`, `.account_metadata_readonly(owner,account_id)`, `.list_account_metadata_readonly(owner,limit)`, `.workbench_receipt_readonly(owner,account_id,revision,binding_id,protocol,token_digest,payload_digest)`. Add optional source `workbench_receipt_binding` argument as specified above; no old call changes behavior. W5 service adds `send/cancel/decide/receipt`; send/decision use exact leased private helper shared with original methods.

- [ ] Add absent-store GET test with before/after file inventory; monkeypatch `_connect`, `_init_schema`, `status`, `audit`, `claim`, `finish`, `_prune_receipts`, `account_lease` and client request to fail on invocation. Spy **every** SQLite open to require URI `mode=ro`, query_only and SELECT/PRAGMA-only statements. Populate a stale dispatching receipt and old tombstone to prove GET changes no row/hash/WAL facts.
- [ ] Add loss/crash tests around source claim/proof insertion/finish, duplicate same token, changed payload/ref/actor, two concurrent workers, permanent proof plus pruned source receipt, account reimport and decision same native revision with two external client tokens. Expected: one upstream business operation, original request ID and immutable proof; absent retained evidence never restarts the operation.
- [ ] Capture red tests, then implement dedicated RO opener that validates regular existing file/schema without loading/decrypting key or executing original lazy init. Missing/partial/future/private path problems fail closed and create nothing. Receipt query uses original receipt/tombstone PK, not audit pagination; stale dispatching conservatively maps unknown without update.
- [ ] Implement private Muse receipt extension migration with own marker/backup and same-claim-transaction proof linkage. Use **nonunique** source lookup index for approval fan-in. Existing `_prune_receipts` may retain its legacy policy; retained W5 proof makes lost source rows 410. No new compactor erases unknown/proof tokens.
- [ ] Wrap new remote writes in owner operation + original account lease, reuse actual original values/fingerprint builder and native decision ID. Approval re-read must match binding scope, pending status and exact revision before `decide`; unknown/ambiguous approval never defaults allow. POST metadata persists before remote send; client remount recovers via GET only.
- [ ] Run new files plus `tests/test_muse_workspace.py tests/test_muse_native.py tests/test_workbench_receipts.py tests/test_workbench_receipts_http.py tests/test_accounts.py`; require fresh green and parent transaction/read-only review before `feat(workbench): recover original Muse operations without replay`.

### Task M5: Separate typed Muse pane and browser journal recovery

**Files:** create `frontend/assets/api/workbench-muse-contracts.js`, `frontend/assets/views/workbench/muse-pane.js`, `tests/test_workbench_muse_frontend.py`, `tests/fixtures/frontend/workbench_muse_browser.cjs`; parent edits shared `api/client.js`, `workbench-contracts.js`, `refs.js`, `panes.js`, `reader.js`, `workbench.js` and routing only after DTO freeze. Reuse pure Muse model/card projection after sanitization; do not mount `views/muse.js`.

**Interfaces:** `parseMuseCapabilities/Accounts/Catalog/History/Approvals/Receipt`; `createWorkbenchMuseSource({api,ref,identitySignal})` returns `{open,read,send,cancel,approvals,decide,lookup,dispose}` with opaque public identity only. Register protocol adapters `muse_send_v1`, `muse_cancel_v1`, `muse_decision_v1` in explicit recovery allowlist. API wrappers alone perform HTTP, strict response parse and abort fencing. Muse parser acceptance is explicit, not a catch-all third branch in the platform/native reader.

- [ ] Read awesome-ui-kit lookup before view changes; record selected existing input/pane/timeline primitives. Add parser negative cases for every public DTO field, unknown schema/role, raw IDs, wrong actor/ref/account token, oversized event/cursor and account change during pending hashing/response.
- [ ] Capture red run of `tests/test_workbench_muse_frontend.py`. Implement isolated Muse source adapter, then integrate through the shared pane registry; cap remains four total platform/native/Muse panes. One active reader and background summary schedule; no separate six-pane poller, full-catalog refresh loop or direct upstream/browser connection.
- [ ] Persist drafts/read-position/layout by existing account/API-base/opaque Muse ref. Freeze original operation/proof before POST; source token changes never transfer another account's draft/history. Stable authenticated account missing means memory-only. Route resume/online/focus/refresh performs only original receipt GET, never business POST or catalog-refresh POST.
- [ ] Add real Chrome IndexedDB fixture: two accounts with same upstream ID, one reimport invalidating refs, four mixed panes, active/history buffer bounds, late response switch, close without cancel, draft quota, keyboard and 1440/390px no overflow. Simulate committed POST + dropped response using production app; remount must preserve business POST count=1 and check source-owned proof independently.
- [ ] Run `tests/test_workbench_muse_frontend.py tests/test_workbench_frontend.py tests/test_workbench_panes.py tests/test_workbench_journal.py tests/test_workbench_receipts_frontend.py tests/test_muse_workspace.py tests/test_frontend_contracts.py tests/test_release_layout.py` with installed Chrome/Playwright. Parent reviews screenshots/network counts before `feat(workbench): add account-bound Muse pane recovery`.

### Task M6: Composition, endpoint authorization, release closure and rollout

**Files:** create `hub/http/workbench_muse_routes.py`, `hub/composition/workbench_muse.py`, `tests/test_workbench_muse_http.py`, `tests/test_workbench_muse_composition.py`; parent modifies `hub/config.py`, `hub/composition/app_config.py`, `hub/composition/routes.py`, `hub/accounts/http.py`, platform/Muse startup optional-schema validation, `deploy/auto_release.py`, release static resource whitelist and the development README/delivery/subsystems/references.

**Interfaces/gates:** independent `workbench_muse_enabled=False`, `workbench_muse_migrations_enabled=False`; env `AGENT_FLEET_WORKBENCH_MUSE_ENABLED` and `AGENT_FLEET_WORKBENCH_MUSE_MIGRATIONS_ENABLED`. W5 requires platform persistence, original Muse service and explicit Workbench token key. Migration-only mode runs the reviewed platform and Muse extensions but registers no W5 route or worker. Missing optional schema is acceptable while disabled; enabled-but-unmigrated fails W5 initialization, never auto-migrates or breaks old `/muse`. No W5 background job.

- [ ] Add composition/gate tests that disabled mode instantiates/opens/migrates nothing; migration-only creates no routes; W1/W2/W3 on cannot enable W5; only W5 enabled without required schemas fails closed; ordinary Muse owner still cannot access native/profile/workflow; owner revoke/Origin/role changes checked per request.
- [ ] Implement exact W5 endpoint account-mode allowlist and strict thin routes. Use currently active owner callbacks; source authorization still runs inside service. Wrap all errors in no-store; query/body multiplicity and malformed JSON/limit/cursor fail before source query. Add negative proof that raw IDs, remote URLs and credentials never enter response/log/DOM/IndexedDB.
- [ ] Add platform/Muse optional marker fingerprint and rollback tests: reader-only bump detected; business/proof/catalog refresh rows do not trigger restore; failed release preserves failed DB/WAL and restores only affected private/platform unit. Verify key-restored Muse backup can decrypt fixture login while no real credential is printed.
- [ ] Run complete focused command below, then original platform/account/Muse/workbench suites and release packaging validation. Record exact commands/counts/skips, browser paths, upstream call/byte/query bounds, changed files and parent-reviewed deviations. Any fake-clock evidence is labelled simulated time; no fixture is real account acceptance.

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workbench_muse_domain.py tests/test_workbench_muse_repository.py \
  tests/test_workbench_muse_upstream.py \
  tests/test_workbench_muse_service.py tests/test_workbench_muse_receipts.py \
  tests/test_workbench_muse_receipt_migration.py tests/test_workbench_muse_http.py \
  tests/test_workbench_muse_composition.py tests/test_workbench_muse_frontend.py \
  tests/test_muse_native.py tests/test_muse_workspace.py tests/test_muse_startup.py \
  tests/test_muse_external_identity.py tests/test_muse_fleet_integration.py \
  tests/test_workbench_service.py tests/test_workbench_panes.py \
  tests/test_workbench_receipts.py tests/test_workbench_receipts_http.py \
  tests/test_platform_backup.py tests/test_platform_backup_encrypted.py \
  tests/test_auto_deploy.py tests/test_accounts.py tests/test_release_layout.py \
  -q -p no:cacheprovider --tb=short
```

- [ ] Update canonical documentation with exact implementation SHA, gates, partial upstream inventory limitation, receipt retention cap and true-account/version boundary. Register this plan bidirectionally through existing development index/W1–W5 entry; parent handles vault master-only navigation. Check UTF-8/BOM, links and `git diff --check`, then checkpoint exact integration files as `feat(workbench): integrate gated Muse source with release evidence`.

## Acceptance and remaining boundaries

| ID | Owner | Blocking observable outcome |
|---|---|---|
| WM-01 | M1/M2 | Same upstream ID in two account/revision scopes never resolves to same binding; wrong actor/ref kind/cursor rejected before source access. |
| WM-02 | M3 | Exactly one bounded list request, <=256 KiB accumulator, <=200 normalized candidates, absent upstream paging always partial; local 50-row index seek cannot imply full upstream inventory. |
| WM-03 | M2/M6 | Independent markers, backup-before-DDL, writer recheck, each DB rollback and reader-only release fingerprint proven; no global version reuse/cross-DB atomicity. |
| WM-04 | M4 | All recovery connections URI mode=ro/query_only; missing store creates nothing; no status/audit/claim/prune/lease/upstream call; stale dispatch row unchanged. |
| WM-05 | M4/M5 | Source claim+proof crash rollback; committed POST response lost then GET recovery yields one upstream write; client independently rejects wrong ref/proof/token. |
| WM-06 | M4 | Retained proof plus missing source receipt yields 410 and cannot redispatch; same token changed body conflicts; retryable requires explicit action; unknown never replayed. |
| WM-07 | M3/M4 | Exact account lease fences reimport/disconnect, owner deactivation blocks new claim; no default-account fallback; approval must match current exact session/revision. |
| WM-08 | M5 | Four mixed panes, one source scheduler, 500 events/1 MiB each; account switch/reimport clears sensitive memory and rejects late proof; close sends no cancel. |
| WM-09 | M6 | W5 gate off leaves old Muse/native/platform routes, settings, approval worker, receipt keys, page layout and Workflow bridges unchanged. |
| WM-10 | Parent | Real owner/account acceptance only after explicit authorization and full snapshot/release closure; no model, login, permission grant or production enablement inferred from fixtures. |

W5 v1 deliberately does not create new side chats, expose arbitrary files/resources, add reply-to, merge Muse into native queue/steer, change automatic approval policy, or promise cross-device drafts. The original Muse page continues providing its existing features. Missing verified upstream paging is a permanent visible partial warning until a later evidence-backed protocol change; it is not repaired with invented endpoint parameters.

## Rollout and rollback

Keep routes off → resolve production snapshot space → verify independent platform/artifacts and Muse/key backup units → explicit migrations with writer freeze → optional-reader startup probes → deploy source/UI gate off → owner-scoped read discovery → isolated account catalog/history/receipt acceptance → explicitly authorized writes and same-source receipt evidence → expand. Initial true-account read test cannot claim send/approval acceptance. Fixture green alone does not authorize real permissions/model work.

Rollback freezes new W5 mutation/refresh intake first, retains original in-flight receipts/unknowns and lets original authority reconcile. Disable W5 source/UI only; old `/muse` remains active. No auto-replay from persisted drafts/proofs, no schema deletion, no account ref rebound after revision change. Schema downgrade uses only that store's verified pre-change backup after retaining/reconciling all post-backup original mutation evidence; if that evidence cannot be preserved, keep newer inert schema rather than erase already dispatched facts. A platform restore never restores Muse keys/receipts, and a private Muse restore never resets platform source bindings as proof of completion.

## Current verification deviations

- M2 migration logic is implemented through the existing repository/composition seam; there is no standalone `workbench_muse_migration.py` module. Marker, backup, schema-race and rollback behavior is covered by repository/composition/release suites.
- M5 production Chrome now also covers two accounts with the same upstream ID, original import-service account revision change, stale catalog/open/history rejection, hidden late responses and independent drafts at both 1440px and 390px. The catalog cooldown clock advances by 31 simulated seconds; no wall-clock duration or real-account acceptance is claimed.
- Migration file placement is an accepted implementation adjustment. Browser evidence closes the listed local isolation scenario; none enables a gate or raises evidence beyond local L1/L2. Historical RED commands without recoverable output remain unverified and are not retroactively checked off.
