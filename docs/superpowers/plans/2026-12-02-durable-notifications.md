# Durable Notifications Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans task by task. Checkboxes record verified implementation, not deployment.

**Goal:** 在原 Workbench inbox 之上增加显式订阅的持久 Web Push，重启后可继续核对，失权、已读、已解决和撤销设备不会继续推送。

**Architecture:** 四种源的 W3 occurrence/resolution 已各自在原权威事务中写入持久证据。通知复用这些证据，经原 observers 验权后投影到平台库；投影 cursor、稳定事件身份与 per-device outbox 在同一个 platform.db 事务内提交，不声称与 Session/Command DB 跨库原子。通知存储只拥有偏好、设备 binding、投影进度与传输尝试，不能批准、重试或接受任何业务对象。

**Tech Stack:** Python 3.10+、Flask、SQLite、现有 cryptography/AEAD、原静态前端、已安装 Chrome/Playwright；不安装浏览器或调用真实推送设备。

## Status / 2026-12-03

O1 纯合同已在 `3e99ab3` checkpoint；O2 平台账本、备份／迁移、设备与偏好 CAS、加密订阅、原子投影和有界发送 lease 已实现并完成本地 L1 验证。O3 原来源复验与 worker 已完成本地 L1/L2 验证；O4a RFC transport 与 O4b HTTP／配置／原生命周期接线已完成本地 fixture 验证。O5a 严格浏览器合同、无秘密 intent journal、只读恢复与纯 service worker 为 `3bf1c47`；O5b 显式订阅 UI、原账号前置条件、Workbench 接线及静态发布验证已完成本地集成，总控 **660 passed、2 subtests、零跳过**，见 [O5b 计划及证据](2026-12-03-workbench-notification-ui.md#root-integrated-acceptance--2026-12-03)。全部新 gate 默认关闭；真实手机后台送达和生产发布尚未验收。

## Constraints and evidence

- 依据 [O 产品合同](../../development/agent-workbench/subsystems.md#o持久通知与移动恢复)，每批最多32项、最多8次尝试、源事件最多24小时。外部传输不能承诺 exactly-once，稳定通知 ID 供 service worker 去重。
- 只订阅原 inbox 已定义的权限问题、失败、unknown 与等待接受 notice classes；不能从模型正文提取通知或发送可执行审批答案。
- 订阅必须由用户点击后调用浏览器权限与 PushManager。默认通用摘要；开启预览也只能展示原 notice class 的固定摘要，不能包含提示词、结果、日志或设备 endpoint。
- 设备 endpoint、auth 与 p256dh 在库中 AEAD 加密；AAD 绑定 owner/device/binding revision。公开列表仅设备 ID、binding revision、状态和时间，不返回 endpoint、密钥或订阅正文。
- 发送前复验当前账户、source observer、read/resolution、device binding revision、偏好、mute 与 quiet hours。源不可用 fail closed 重试，不以缺失为解决。
- provider gone 只撤销发送时的 binding revision，不能覆盖更新后的订阅。任何失败日志仅固定 reason code；网络请求在 SQLite writer 事务外执行。
- Web Push 加密、VAPID、TTL 和响应处理依据 RFC 8291、8292、8030；使用 cryptography 原语，不自行实现曲线或 AES。RFC 官方入口分别为 `https://www.rfc-editor.org/info/rfc8291/`、`https://www.rfc-editor.org/info/rfc8292/`、`https://www.rfc-editor.org/info/rfc8030/`。
- 仅允许显式配置的 HTTPS push origin；拒绝 userinfo、fragment、非443端口、IP literal、非公开解析地址、重定向和代理环境继承。真实 provider 凭据由运维配置，不自动生成生产密钥。
- 主工作树不变，所有修改在当前 codex 分支；UTF-8 无 BOM；不复制 tarobird 实现；不迁移生产数据库。

## File map

| File | Responsibility |
|---|---|
| `hub/domain/notifications.py` | 严格 DTO、notice identity、quiet/mute/TTL 决策、确定重试、通用 payload |
| `hub/infrastructure/notification_schema.py` | 独立 schema marker、严格只读 inspector 与事务安装 |
| `hub/infrastructure/notification_repository.py` | 原 platform.db 设备与偏好 CAS、加密订阅、cursor+outbox 原子投影、claim/finalize、revision fence |
| `hub/application/notification_service.py` | 当前账户、原 inbox observers 与设备／偏好用例；不调用源 mutation |
| `hub/application/notification_worker.py` | bounded tick、原 source 复验、发送前最后复验、退避与 gone 处理 |
| `hub/infrastructure/web_push.py` | RFC 向量覆盖的加密/VAPID 与有界 TLS transport；不读账户或业务库 |
| `hub/http/notification_routes.py` | operator auth、严格 JSON/query、no-store；GET 不创建 subscription |
| `hub/composition/notifications.py` | 独立 default-off 装配、显式 migration 与 lifecycle |
| `frontend/assets/views/workbench/notifications.js` | 可发现订阅／撤销／偏好入口，账号切换隔离 |
| `frontend/notification-worker.js` | schema1 通用 push 显示、稳定 tag 去重、点击只导航原 inbox |
| `tests/test_notifications.py` | 纯合同与决策、边界和不泄密 |
| `tests/test_notification_repository.py` | 故障、迁移、并发、cursor 和设备 revision |
| `tests/test_notification_worker.py` | authority/read/quiet/mute、gone/rebind、重启与限额 |
| `tests/test_notification_http.py` | auth、gate、默认关闭、严格 route 与装配 |
| `tests/test_notification_frontend.py` | 权限手势、重复 push 无业务操作、390/1440、换号和恢复 |

## O1: Contracts and explicit policy

Interfaces: `NotificationPreferences`, `NotificationFacts`, `assess_notification(facts, preferences, *, now) -> NotificationDecision`, `next_attempt_s(notification_id, attempt, *, now, expires_s) -> float | None`, `notification_payload(notification_id, item_id, notice_class, *, preview) -> dict`。

- [x] Write pure tests for exact fields/types, unknown classes, 24h boundary, expired events, read/resolved/revoked/foreign actor, quiet-hours crossing midnight, stable deterministic bounded retry, generic payload and preview whitelist. All clock/authorization/device facts are supplied explicitly.
- [x] Observe missing module RED: `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_notifications.py -q -p no:cacheprovider --tb=short`.
- [x] Implement immutable dataclasses, strict booleans/safe integers, stable notice identity and fixed reason codes. Decision order: current authority → device/preference enabled → class/mute → unresolved/unread → source freshness → expiry → quiet hours → send. Quiet hours defer within TTL; permanent suppression never mutates source state.
- [x] Run pure tests and original inbox domain tests; inspect UTF-8/BOM and Ruff CI rules. Checkpoint only the files under this task.

## O2: Platform ledger, migration and atomic projection

Interfaces: `NotificationRepository(db_path, key, clock)`, `migrate(enabled=False, artifact_root=None, backup_root=None)`, `bind_device(owner, device_id, expected_revision, subscription)`, `revoke_device(owner, device_id, expected_revision)`, `project(owner, limit=32)`, `claim(limit=32)`, `finish(claim, outcome)`。

- [x] Repository tests first: constructor/off no writes, explicit full platform+artifact backup, interrupted DDL rollback, missing/future/partial/nullable-PK schema rejection, restore without new tables, AEAD corruption and absent-key fail closed, cross-owner no metadata.
- [x] Add device binding revisions, preference revisions, projection cursor and outbox tables under `notification_schema=1`; preserve platform meta/version and W3 tables. Unique `(owner_id,device_id,source_event_id,notice_class)` is independent of current binding revision, so refreshing subscription never replays old events.
- [x] Test projection crash after item insert and before cursor update: both roll back. Same cursor twice does not duplicate events. Disabled/new devices begin at explicit current inbox watermark, rather than replaying years of history. Subscription rotation keeps original delivery identity.
- [x] Claims have generation+deadline, attempts are durable before network; stale completion cannot finalize a new lease. Each projection/claim/expiry batch is strict1..32. Keep transport attempts and failures bounded and metadata-only.
- [x] Run `tests/test_notification_repository.py tests/test_workbench_inbox_repository.py tests/test_workbench_inbox_migration.py tests/test_platform_backup.py tests/test_platform_backup_encrypted.py`; independent review before checkpoint.

## O3: Authority adapter and delivery worker

- [x] RED tests with literal provider: read, resolution, revoked actor/device/class, mute, quiet hours and expired TTL each prevent `send`; partial/unavailable inspection defers. Account/permission/binding change during source inspection is rechecked before provider invocation.
- [x] Reuse `WorkbenchInboxService` exact occurrence authorization/inspection, not a second native/Workflow permission implementation. Persist projection from the inbox, then verify the original source for every send. Source 404/forbidden suppress, unavailable retains bounded retry; no source mutation methods are accessible to worker.
- [x] Every candidate consumes scan budget, including corrupt records. A bad device or ciphertext cannot starve healthy rows. Retry at most8, backoff bounded within24h. After provider timeout keep stable notification ID; repeated transport may duplicate a display but never a business operation.
- [x] Force interleavings: old provider gone after rebind, claim expiry/new claimant, read mark during source inspection, policy revocation after claim. Old gone only affects exact binding; provider response body never enters DB/log.
- [x] Run repository/worker/inbox service/authority tests, checkpoint and record actual command/results.

## O4: RFC transport and default-off HTTP/composition

- [x] Implement Web Push encryption/VAPID with RFC test vectors and independently decrypt ciphertext; verify signature and origin audience, bounded JWT expiry, fresh salt/server key, RFC8188 record framing and generic payload size. Fake socket proves TLS hostname and fixed validated peer; no production request.
- [x] HTTP exact routes: `GET /api/workbench/notification-capabilities`, `GET/POST /api/workbench/notification-preferences`, `GET /api/workbench/notification-devices`, `POST /api/workbench/notification-devices/<id>/bind`, `POST .../<id>/revoke`. Writes use original client token + expected revision, and metadata-only `GET /api/workbench/notification-operations?client_token=...` lookup for lost responses. Reject duplicate JSON keys/query extras, machine auth and cross-owner access; no endpoint/key in responses.
- [x] Independent config gates `workbench_notifications_enabled`, `workbench_notifications_migrations_enabled`, `workbench_notifications_dispatch_enabled` all strict false. Dispatch requires API+inbox+valid provider config; API-only creates no worker and migration-only exposes no notification routes. Notification state directories and schema stay untouched when all off.
- [x] Register lifecycle and routes through original composition. Reuse the existing lease reconciler callback and configured interval; no additional lifecycle thread. Run leases first, then `tick(limit=1)`: one callback can add at most 10 seconds of notification network time plus bounded local reads/writes before the daemon starts its next interval wait. Run worker/HTTP/composition/old inbox+release regressions and inspect no implicit network at import/startup.
- [x] Register O5 browser module and service worker through original static/release whitelists once those assets exist; O5b includes exact original worker URL release verification.

## O5: Explicit subscription and mobile recovery

- [x] Read awesome-ui-kit and choose the existing notification/settings patterns before writing UI. Reuse Workbench account lifetime and original API client. Permission/subscribe only on user click; denial/unavailable gives useful fixed status and leaves inbox usable.
- [x] Journal before bind/revoke/preferences POST, timeout/reload only read original token. No automatic business POST on page load, push event or notification click. Identity change erases old plaintext and fences late responses.
- [x] Service worker accepts exact schema1 bounded generic payload and stable notification tag. Notification click opens only same-origin `/workbench?inbox=<wbi id>`; current login/source authorization happens there. No approval/retry/accept links, token or raw source IDs in notification URLs.
- [x] Chrome fixture at1440/390: subscribe/denied/revoke, switch account during pending subscribe, old gone/new bind, duplicate push display, click+reload POST count unchanged, offline draft retained, no horizontal overflow. Use existing browser/runtime, never download or call a real push provider. Native module-worker activation and original Hub/cookie/client shell integration are also verified; subscription and delivery cases use fake ports.
- [ ] Update README/subsystems/delivery/references/API, release assets and Obsidian canonical navigation. Local fixture completion is L1/L2; separately record real phone OS/browser/background limitations when that environment is available. Keep production gates closed until backup/release/rollback conditions are met.

## O2 checkpoint evidence / 2026-12-02

- 原平台／inbox 库保持同一数据文件。显式迁移持 artifact barrier 和 platform writer，完整 pre-DDL 备份失败或中断时不留半 schema；gate-off 老库不要求新增表，但备份检查已存在的 optional schema，不忽略漂移。
- 设备公开 DTO 不含 endpoint/auth/p256dh；AEAD AAD 绑定 owner/device/revision；原 token 回执不可变，绑定轮换保留原投影水位与事件身份。`read_claim` 仅只读返回当前 lease 的原 metadata，不信传入 claim 的 owner、item 或 source 字段。
- 边界 RED：坏密文 prepare 失败不耗 attempt、MAX generation 阻塞整批、MAX device revision 无法 gone、snapshot 未核对 occurrence/reason code，4 项真实失败后修复。另 `partial` 原分页 occurrence 被游标越过的真实 RED 已修：已知未读／未解决事件先入 outbox，发送仍要求 exact observer freshness 与原本地状态；partial 不消耗 send attempt，恢复后不重复投影。
- Fresh 命令：`PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_notifications.py tests/test_notification_repository.py tests/test_workbench_inbox_repository.py tests/test_workbench_inbox_migration.py tests/test_platform_backup.py tests/test_platform_backup_encrypted.py -q -p no:cacheprovider --tb=short`，结果 **154 passed in 3.56s**。日志 `/tmp/agent-fleet-o2-checkpoint-fresh.log`，partial RED 为 `/tmp/agent-fleet-o2-partial-red.log`；这些临时日志不替代仓库测试。
- 无真实 transport、provider、HTTP 开关或后台线程。O3 将复用正式 `prepare_send` / `read_claim` port，不能仅凭 O2 的 caller-supplied authority 布尔值声称完成通知权限链。外部发送不具备 exactly-once 或跨数据库原子性。

## O3 checkpoint evidence / 2026-12-02

正式 `NotificationService(repository,inbox)` 复用原 operator 与精确 source observer，`NotificationWorker(service,transport,actors=trusted_callable)` 每tick投影总额／claim各<=32。claim owner/item/source全部取原read_claim metadata；prepare后再exactinspect、原本地inbox／设备／偏好、source revision、lease和当前actor复验，不从模型正文或transport结果取得源授权。临界区不能跨原业务DB与外部provider原子覆盖，公开文档不承诺这种能力。

48例O3测试覆盖read/resolution/revoke/quiet/mute/class/TTL在两次inspect内变化、actor撤权、latelease、坏密文8次耗尽、gone与rebind；真实35run partial分页保留O2修复场景。额外RED验证了超过32operator饥饿与第二次source之后本地读取窗口的readrace，再分别用有界registry iterator与最终原inbox重读修复。

总控独立 fresh：`PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_notification_service.py tests/test_notification_repository.py tests/test_notifications.py tests/test_workbench_inbox.py tests/test_workbench_inbox_service.py tests/test_workbench_inbox_repository.py tests/test_workbench_inbox_migration.py tests/test_platform_run_inbox.py tests/test_platform_backup.py tests/test_platform_backup_encrypted.py -q -p no:cacheprovider --tb=short`，**289 passed in10.20s**，日志 `/tmp/agent-fleet-o3-root-fresh.log`。3文件SHA与冻结逐一核对、Ruff CI、AST3.10、UTF8/noBOM与diff检查通过。全部网络fake，无线程；RFC transport仍在O4a实现。

## O4a transport checkpoint evidence / 2026-12-02

- RFC8291/8188 fixed ciphertext and intermediate values plus independent recipient decryption; RFC8292 published JWT and independently verified production ES256 claims. RFC8291 Section 5 body is 144 bytes; the published 145-byte header discrepancy is recorded against official erratum 5230 in the fixture.
- Transport validates every bounded DNS candidate as public, pins one peer, retains original-host TLS verification, ignores proxy environment, refuses redirects and performs one request under a total deadline of at most 10 seconds. It consumes no provider response body and does not retry internally.
- Constructor/import perform no DNS, TLS, model call or production-key generation. Stable payload only contains the original allowlisted notification summary and inbox URL. Provider acceptance is not user-agent delivery proof.
- Root independently compared all four frozen SHA256 values. Fresh root notification/transport/inbox/backup command returned **368 passed in 10.46s**; the earlier joint C/D/G/O command returned **592 passed in 22.11s**. Ruff CI plus UP, AST Python 3.10, UTF-8/no-BOM and diff checks passed. All network tests use fixtures.
- O4b must install one long-lived transport through explicit configuration and existing lifecycle, without silently generating provider credentials or starting network on assembly. O5 and real phone background delivery remain unverified.

## O4b HTTP and composition evidence / 2026-12-02

新增 `notification_routes.py` 与 `composition/notifications.py`，接入原 `FleetConfig`、环境／CLI 门控、账户精确 endpoint allowlist 与 `bootstrap`。三 gate 全部 strict boolean、默认 false；直接 dataclass 绕过仍在任何平台建库之前校验。migration-only 只显式备份／迁移原平台库，API-only 无 worker／transport。启用 API 必须显式提供 HTTPS push origin allowlist；开启 dispatch 还必须提供独立 VAPID key source 与 subject。

配置字段为 `workbench_notifications_vapid_key_src={'raw': bytes32}` 或 `{'b64': base64_32bytes}`、`workbench_notifications_subject`、`workbench_notifications_allowed_origins`。原 session encryption key 仅用作订阅 at-rest AEAD，VAPID 与该 key 相同会拒绝启动；不会生成生产 key。进程入口对应环境变量 `AGENT_FLEET_WORKBENCH_NOTIFICATIONS_{ENABLED,MIGRATIONS_ENABLED,DISPATCH_ENABLED,VAPID_KEY_B64,SUBJECT,ALLOWED_ORIGINS}`，origin 为逗号分隔。三个 gate 也接受 CLI 的 `--workbench-notifications-*`／`--no-workbench-notifications-*` 显式覆盖。dispatch 关闭不从环境加载 VAPID key。

写入 shape 固定：bind 为 `{client_token,expected_revision,subscription}`（首次 revision 为 null 或 `"0"`），revoke 为 `{client_token,expected_revision}`，偏好为 `{client_token,expected_revision,preferences}`；偏好内部字段与纯合同一致，owner 始终取原 operator。lookup 使用 query 中完整 opaque token，允许原 token 中的 Unicode 和 `/`，只读返回原 immutable receipt。JSON 最大32768字节，query 最大4096字节；拒绝重复 key、未知字段、非有限 JSON 数值、深层嵌套和多值 query。普通账户只开放7个精确端点，经原 inbox 当前权限确认；machine 凭据即使与 CF 头混用也不会进入 operator。disabled404、method405和认证错误均 no-store。

长寿命 transport 与 worker 只在显式 dispatch 时构建，`create_app` 不做 DNS／TCP／TLS／起线程。后台复用原 lease reconciler：先原 lease 工作，再 `tick(limit=1)`；不新增线程，保留原配置 interval、lease 返回值与异常语义。每轮最多增加一次 transport 的10秒网络 deadline，以及有界本地读写。原 daemon 在 callback 返回后才开始下一次 interval 等待，因此相邻 lease sweep 的实际间隔可增加这段工作时间，不能声称 cadence 不变。通知异常仅固定日志，不把 provider 文本交给原诊断。可信名册只遍历原 `accounts.users(after)` 分页；每个 candidate（包括 inactive）都消耗本次 tick 的扫描预算（原 worker 接口上限32，正式 callback 为1），再由原当前账户授权复验。无账户模式只接受显式 `config.dev_operator` 且与当前 `app.config['DEV_OPERATOR']` 完全一致的发送 actor；无持久名册的 CF operator 不获得后台发送资格。

Worker 新增可选 `trusted_actor` port（原 O3 调用默认不变，正式 composition 必须注入）。owner 始终读当前原 lease 的 `read_claim`，prepare 前与原 source／policy 检查后各复验当前可信身份，最后再检查 lease；伪造 claim owner 无效。运行时／重启清除或更换 dev operator、账户撤权均终止该通知为 `suppressed/notification_forbidden`；身份查询异常走原 bounded attempt/backoff，最多8次。此 suppress 只修改通知账本，不调用原来源 mutation；外部网络与账户／业务库之间仍无跨库原子承诺。

首轮 missing composition module 为真实 RED；边界 review 的 capabilities 未复验与 inactive 名册饥饿也各先出现真实失败后修复。最终 fresh：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_notification_http.py tests/test_notification_composition.py tests/test_notification_service.py tests/test_notification_repository.py tests/test_notifications.py tests/test_web_push.py tests/test_workbench_inbox_http.py tests/test_workbench_inbox_integration.py tests/test_workbench_inbox.py tests/test_workbench_inbox_service.py tests/test_workbench_inbox_repository.py tests/test_workbench_inbox_migration.py tests/test_config.py tests/test_review_hubapp_lifecycle.py tests/test_account_http.py tests/test_accounts.py tests/test_package_frontend_release.py tests/test_verify_frontend_release.py tests/test_release_layout.py tests/test_round7_client_release.py tests/test_platform_backup.py tests/test_platform_backup_encrypted.py -q -rs -p no:cacheprovider --tb=short
```

结果 **585 passed, 3 skipped, 2 subtests passed in33.86s**，日志 `/tmp/agent-fleet-o4b-fresh-final.log`。3个 skip 是原 inbox Chrome shell 与 frontend release Chromium acceptance 需要 `FLEET_PLAYWRIGHT_MODULE`，不属于通知手机验收。独立 HTTP／composition **79 passed in3.53s**。13个 owned Python 文件的 Ruff CI、AST Python3.10、UTF-8/no-BOM 与 diff 检查通过；通知新增模块及 worker/service tests 的 Ruff UP 也通过。全部 provider 为 fake，真实 key／设备／公网请求、O5 UI／service worker 和移动 OS 后台行为仍未验证。

O4b lifecycle P1 复验：原 `tick(limit=32)` 在32条真实 pending 通知、假 transport 每次推进10秒时，一轮先发出3条、累计30秒，随后其余预 claim 的 lease 到期。新增积压与时序测试先出现2项真实 RED（`/tmp/agent-fleet-o4b-lifecycle-red.log`），再将正式 callback 限制为 `tick(limit=1)`。相同测试验证连续两轮各发送1条、每轮先执行原 leases、返回原结果，最终2条 accepted、30条 pending、0条 leased；假 clock 的相邻 sweep 间隔为原60秒加单次10秒网络时间。实际本地读取、writer 等待与其他原 callback 工作另计，不将这个70秒 fixture 数值当作全流程硬 deadline。原 lease 异常仍直接传播并跳过通知；通知异常仅固定日志且保留 lease 结果。

P1 fresh 使用上方同一完整矩阵，结果 **586 passed, 3 skipped, 2 subtests passed in36.11s**，日志 `/tmp/agent-fleet-o4b-lifecycle-fresh.log`；4项 lifecycle 专项通过。此次仅修改 `hub/bootstrap.py`、`tests/test_notification_composition.py` 与本文；CI Ruff、Python3.10 AST、UTF-8/no-BOM 与 diff 检查通过。原 worker 的手动／注入批次上限32不变；新限制仅用于原 lease daemon 的正式接线。上述3个 browser skip 与真实移动验收限制仍适用。

总控针对生命周期修正后的冻结文件再次独立执行上方完整矩阵：**586 passed, 3 skipped, 2 subtests passed in35.30s**，日志 `/tmp/agent-fleet-o4b-root-final-after-lifecycle.log`。三项修正 SHA 与 agent 冻结一致，14个 owned 文件的 CI Ruff、Python3.10 AST、UTF-8/no-BOM 与 diff 检查通过；原 browser skips 仍如上，不作为 O5 验收。

## O5a browser contracts, durable recovery and pure worker / 2026-12-03

The additive original API client uses exact DTOs for capabilities, preferences, device metadata, bind/revoke/save receipts and token lookup. The journal reuses the original four v1 Workbench stores and account purge. It stores only kind/device/token/revision/digest/time and metadata receipts, never subscription endpoint/keys or preference editing bodies. An unresolved intent blocks a second dispatch across tabs; a lost response resumes with the original token GET only. Confirmed preference receipts are digest-verified outside the IndexedDB transaction and compared again against the complete row in a second transaction before the barrier can release. Corrupt proof and concurrent replacement have explicit negative tests.

The module worker accepts an exact bounded schema1 payload with stable tag, always displays generic text, and navigates only to the original same-origin inbox URL on click. It makes no business request. It is not registered or served through Hub/Nginx by O5a; those are O5b tasks. Browser permission, registration and PushManager remain explicit later user gestures. O5b must add expected-operator server preconditions and preserve `pending/not_found/unavailable` as unresolved; no local discard can prove the original POST will not commit later.

Root reviewed the frozen helper modules and independently verified SHA-256 (worker `23e2cb983453be961844e7a695a1a2c7e4a2e18ae6e62ae16788d98e4c85b14b`). Fresh command:

```sh
FLEET_PLAYWRIGHT_MODULE=<playwright-runtime> \
FLEET_BROWSER_CHANNEL=chrome PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workbench_notifications_frontend.py tests/test_workbench_journal.py \
  tests/test_workbench_inbox_frontend.py tests/test_frontend_contracts.py \
  tests/test_frontend_separation.py tests/test_release_layout.py \
  tests/test_package_frontend_release.py tests/test_verify_frontend_release.py \
  -q -rs -p no:cacheprovider --tb=short
```

Result: **208 passed, 2 subtests passed in 48.73s**, using installed Chrome and no new browser download. The previous root run was 208 passed/2 subtests in47.24s. Real IndexedDB acceptance covers one cross-tab reservation winner, account purge, corrupt preference proof and lost-response lookup without business POST. Exact-file CI Ruff+UP, Python 3.10 AST, UTF-8/no-BOM, Node syntax and diff checks pass. This is local fixture evidence, not real Push provider or phone delivery acceptance.
