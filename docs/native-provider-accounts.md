# Native AGY Google accounts

Authoritative backend contract for Google personal accounts, extending
[native tasks](native-task-api.md) and [AGY ACP](native-provider-runtime.md).
The browser calls Hub HTTP; the node owns the CLI and long-lived credentials.
The [web frontend](native-web-frontend.md) consumes this contract for account
management and an AGY task account picker.

## Personal interactive use boundary

Google Antigravity execution uses the official `agy acp` stdio channel and
native `agy acp --login`, following the pinned
[T3 implementation audit](research/t3code-architecture-reference.md#2026-12-01-personal-acp-boundary-review).
Each profile is an explicit personal account choice. Multiple profiles do not
form a shared account pool, quota rotation or a downstream model API. Login,
prompt and native permission answers require explicit operator interaction;
discovery, status, release and acceptance never start OAuth or model prompts.
The default native-account adapter and the actual ACP worker both discard
ambient Gemini/Google API keys, GCP authentication/project variables and Fleet
credentials. Normal execution suppresses browser launch and CLI self-update;
Google login remains the separate explicit operation. The default native home
and OS keyring selection are preserved; default execution does not create,
move or migrate credentials into a managed profile.

An AGY session's new messages and question answers must
resolve to its exact original Runner task: machine, attempt and derived session
ID, immutable task owner, agent family and original account. This applies to
the HTTP and assistant entrypoints, including tasks using the original default
CLI login. Another Fleet administrator receives bounded 403
`provider_account_forbidden`; administrative reads and stop controls do not
grant Google account use. Unverifiable/legacy task binding fails closed with
409 `native_session_unbound`; session metadata cannot supply authority.
AGY does not gain Fleet's external model/API-key configuration capability.

For an explicit profile, every new dispatch rechecks current owner/readiness:
disabled or non-ready profiles receive 409 `provider_account_not_ready`, an
unavailable task/account store receives bounded 503, and no command is queued.
Question admission occurs before its durable answer reservation. Native answer
replays retain the existing request/token protocol and require current account
admission. Already accepted ordinary messages can still recover the original
read-only receipt with the same actor/session/body/token after profile disable;
this never queues another command. Hub checks do not recall a previously
accepted/in-flight command: the node's existing profile generation and lease
checks remain the final execution fence. No schema migration is needed.

## 用户主动登录 SOP（网页 / Fleet CLI）

此流程由用户主动执行。安装、升级、启动客户端、发现本机已有 AGY 会话、打开账号页、
查看状态和创建 profile 都不会发起 Google 登录。只有点击网页「登录」或运行下面的
`provider-accounts ... login` 才发送登录操作。开发、发布、健康检查和自动验收不替用户
发起真实 OAuth。默认 Agy 登录与 Fleet 独立 profile 分开；已有本机登录不会自动导入，
无需退出、复制或覆盖默认账号。完整实现与验证范围见
[CLI 实施计划](superpowers/plans/2026-11-29-agy-login-sop.md)。

### 准备条件

1. 已有 Fleet 管理员账号；普通账号、节点 token、runner token 都不能管理 Google 账号。
2. 目标 Mac / Windows 在线，已安装 AGY 并上报 `provider_accounts.schema_version=1`。
   该节点的 control client 持续运行并能访问 Hub。Google 凭据保存在所选节点的私有 profile。
3. Hub 已配置本页下方规定的独立会话加密密钥。无需把 Google 密码提供给 Fleet。
4. 一次授权从 Hub 接收登录起最多 300 秒；准备好浏览器后再主动发起。授权码或回调 URL
   直接填网页或 CLI 的隐藏输入，不能放入聊天、shell 参数、环境变量或日志。

### 网页操作（Mac / Windows 共用）

1. 登录 Fleet，打开 **设置 → Google 账号**（`/settings/provider-accounts`）。
2. 在「电脑节点」选择目标 Mac 或 Windows，核对在线及 AGY 能力提示。
3. 首次添加该账号时，填写「账号名称」，点击「创建独立账号」。等待状态「未登录」。
   名称仅是你填写的标签，不是已验证的 Google 邮箱。已有 profile 直接复用，不重复创建。
4. 在该账号卡片点击「登录」，等待出现「打开 Google 授权页面」；此时才开始本次授权。
5. 手动打开链接，在 Google 页面选择本次要使用的账号并完成授权。添加第二账号时选择
   另一个 Google 账号；Fleet 不自动选账号、不自动授权、不轮换账号。
6. 将 Google 返回的授权码或完整回调 URL 填入同一卡片的「授权结果」，点击「提交授权结果」。
7. 点击「刷新账号状态」，直到显示「可用」（`ready`）。命令回执成功只表示原生异步登录已启动，
   不能用它代替 `ready`。本步骤只做原生认证验证，不发送模型 prompt。
8. 到电脑 Agent 新对话选择相同节点与 AGY，再在「Google 账号」中选择刚才的可用账号。
   发起模型任务是另一个显式操作。原会话续聊保留原账号，不能换到第二账号或默认账号。

需要放弃时点击该卡片「取消本次登录」。窗口过期后，先刷新确认原流程终态，再主动点击
「登录」开始新流程；旧码不能投到新流程。响应丢失时页面显示「原请求结果待确认」，
点击「恢复原账号操作」找回原 token 的操作，不能重建账号或另外启动一次登录。
刷新后若提示「原授权结果」，仅在该字段重新输入同一次提交的原码；网页不会持久化授权结果。

### 简单的 agf 命令

已安装新版客户端时，可直接执行 `agf agy login --profile second`、
`agf agy status --profile second`、`agf agy accounts`。这些命令复用本页同一套管理员身份、
独立账号、签名节点登录和幂等回执。profile 是账号标签；第二个账号应使用不同标签。
命令默认从本机 runner.yaml 仅读取 Hub/节点/项目路由，管理员身份独立提示，不使用节点凭据。
本机原生默认目录可在 `agf agy accounts` 中单独显示为 `[0]`，选择它或使用
`agf agy use --native-default -- "任务"` 复用节点默认登录，不导入令牌、不创建独立账号。
其邮箱只取固定原生日志中的历史认证记录，登录态仍未核验；其他节点不会借用本机身份。
用法、重试和 `agf agy use` 的任务边界见 [统一 CLI](native-cli-api.md#登录账号和使用)。
旧 `fleet-client.py provider-accounts` 入口继续兼容。

### CLI 操作

使用已包含 `provider-accounts` 命令的 Fleet 客户端（Python 3.10+）。源码入口是
`tools/fleet-client.py`；托管安装后的入口在客户端 `current/tools/fleet-client.py`。
`--hub` 是 Fleet 站点的 HTTPS origin，`--operator` 是 Fleet 管理员用户名/邮箱，
与本次 Google 邮箱是两个身份。每个命令私下提示 Fleet 密码，session cookie 仅在内存
使用并在退出时尝试注销，不读取 runner 配置或本机默认 Google 凭据，也不保存登录文件。

macOS / Linux，从仓库根目录运行（将示例节点名替换为目录中的真实值）：

```sh
# 帮助与只读目录不会发起 Google 登录
python3 tools/fleet-client.py provider-accounts --help
python3 tools/fleet-client.py provider-accounts --hub https://fleet.example.com --operator admin@example.com list --machine my-mac

# 第一次添加第二个独立账号；只创建 profile，不登录
python3 tools/fleet-client.py provider-accounts --hub https://fleet.example.com --operator admin@example.com create --machine my-mac --name "Google second" --client-token google-second-create-001

# 用 create 输出中的真实 account_id 替换下面的示例 ID
python3 tools/fleet-client.py provider-accounts --hub https://fleet.example.com --operator admin@example.com show --account pa_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa

# 准备好后由你显式执行这一条，才开始 Google 登录
python3 tools/fleet-client.py provider-accounts --hub https://fleet.example.com --operator admin@example.com login --account pa_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --client-token google-second-login-001
```

上例的 `pa_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa` 为示例 ID，请替换整个值后运行。
`login` 打印经校验的 Google 链接，由你手动打开浏览器。CLI 随后在当前终端等待隐藏输入，
粘贴本次授权码或完整回调 URL 后回车；CLI 提交原流程并持续读取状态，输出 `ready` 才完成。
CLI 不自动打开浏览器。密码和授权响应不会输出或写文件；没有可隐藏输入的终端时直接拒绝，
不会降级为回显输入。

Windows PowerShell 同样使用这个入口，仅 Python 命令不同：

```powershell
py -3 -X utf8 tools/fleet-client.py provider-accounts --help
py -3 -X utf8 tools/fleet-client.py provider-accounts --hub https://fleet.example.com --operator admin@example.com list --machine my-windows
py -3 -X utf8 tools/fleet-client.py provider-accounts --hub https://fleet.example.com --operator admin@example.com create --machine my-windows --name "Google second" --client-token windows-second-create-001
# 下一条 account_id 请用 create 返回的真实值替换
py -3 -X utf8 tools/fleet-client.py provider-accounts --hub https://fleet.example.com --operator admin@example.com login --account pa_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --client-token windows-second-login-001
```

在托管安装中，可把 `tools/fleet-client.py` 换为本机客户端的实际绝对路径；不用复制节点
凭据到 CLI。CLI 可以运行在另一台电脑上，Google profile 始终创建在 `--machine` 指定节点。

### CLI 中断、重试、取消与完成标准

- 写操作接受 `--client-token`；省略时生成并在发送前打印。保存这个非凭据 token、账号 ID
  和打印的 `login_command_id`。网络中断或响应丢失后，用**相同管理员、相同参数、相同 token**
  再运行原命令，恢复原操作，不会重复入队或刷新原 300 秒期限。错误只显示有界状态码。
- `login` 的提交 token 从原账号 ID 和登录 token 确定性派生。若 Google 响应提交的 HTTP
  回执丢失，再运行原 `login`：账号已 `ready` 时直接返回；仍在 `verifying` 时等待节点；
  仍 `waiting` 时只重新输入原授权响应。不要用另一份码覆盖同一提交 token。
- Ctrl-C / EOF 只结束 CLI 本地等待并尝试注销本次 Fleet session；它不隐式撤销远端登录，
  远端按原期限结束。要主动取消，使用原 ID（替换下面的完整占位值）：

```sh
python3 tools/fleet-client.py provider-accounts --hub https://fleet.example.com --operator admin@example.com cancel-login --account pa_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --login-command-id cmd_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb --client-token google-second-cancel-001
```

- `create` / `cancel-login` 输出的是受理回执；用 `show` 或网页刷新等待节点确认。
  `login` 则在账号 `ready` 后退出 0；本地输入中断退出 130；HTTP 拒绝、过期、失败、
  状态替换或有限等待超时退出 1。失败不会自动重新登录、改账号或调用模型。
- `http_401`：重新验证 Fleet 管理员登录；`http_403`：权限/Origin 拒绝；
  `http_409`：重放绑定冲突、账号忙或流程不可用等，按网页原回执/本页 API 契约核对；
  `http_503`：Hub/加密/存储不可用。`transport_unknown` 只表示未拿到确定 HTTP 结果，
  必须优先恢复原 token。节点离线不能靠本地默认登录绕过。
- CLI/网页采用同一管理员所有权和 HTTP API，两个入口可查看同一账号状态；授权响应仍需
  绑定开始该流程的原命令。浏览器未打开或出现登录页不代表账号已 `ready`。

添加第二账号后，分别 `show` 两个显式纳管账号并确认状态、节点和绑定。已有默认 Agy 登录
不会出现在独立账号目录中；本 SOP 不读取、迁移或验证默认凭据。真实双 Google 授权及模型
任务结果由用户实际执行后单列验收，不能用自动化 fixture 的通过替代。

## Authority and capability

For simultaneous local use, the [terminal chat contract](native-cli-api.md#两个账号同时对话)
binds one selected account to each sustained conversation. First and continued
turns share node capacity; different profiles may execute concurrently after
an explicit `execution.max_parallel_turns: 2` upgrade, while each profile has
one active turn. The native default profile has its own key. This does not
assert that two profiles represent different Google users, merge worktrees,
change the ordinary `agy` default login, or pool/rotate provider quotas.
Account disable/logout, generation fences, owner validation and no implicit
OAuth remain unchanged. Local directory `execution_state` is an optional,
read-only reservation snapshot (`busy`/`idle`), not authentication evidence.

Public routes require the existing operator identity or active administrator
account session. Anonymous requests receive 401, ordinary account users 403.
Node/runner/ingest credentials cannot authorize browser routes. Account-mode
writes require the configured Origin and JSON. Responses use `no-store`.
An account belongs to one actor and machine; other owners receive 404.
Machine resolution rechecks the owner's current administrator grant before
revealing a temporary OAuth response; revocation also prevents readiness and
new task admission.

New operations require `agents.agy.provider_accounts={"schema_version":1}` in
the node observation. Old nodes receive 409 `provider_accounts_unavailable`;
explicit account selection never falls back to the default login. Upgrade the
signed probe, runner and control client together. Hub deployment does not
upgrade nodes. Capability advertisement is not Google authorization.

At delivery, account-capable managed runners also send
`{"runner_id":"...","provider_accounts_schema":1}` to the existing private
`POST /api/commands/poll`. The SQLite lease transaction excludes bound tasks
unless this capability is declared in that request. Legacy/unmanaged runners
can still lease unbound work without consuming, blocking or changing bound
tasks. This second check protects stale observations and client rollback.
Unsupported capability values return bounded 400 `invalid_runner_capability`.

The capability does not grant account use. Every capable poll also rechecks
the current machine/account/owner binding, `enabled`, `ready` state and current
administrator grant. Disable/logout committed before a poll fences delivery
immediately, even before the node receives the control command. Account writer
admission is held through the task lease commit (lock order: account store,
then task store), so concurrent account mutations and leasing have a defined
order. Owner authorization is read once per owner on every poll; it is not
cached across requests. A revocation that commits after that authorization
read or a lease already committed cannot recall an execution.

An ineligible bound task retains its queued state, attempt and original token;
the poll may return another eligible task or `{"ok":true,"task":null}`. Restoring
account readiness/current authority makes the original work eligible again
before its existing TTL, without a new task or automatic retry. Operators may
cancel work they no longer want. No default-account fallback occurs. Missing
account service only permits unbound delivery; account/authorization read
failure returns bounded 503 `provider_accounts_unavailable` before creating a lease.
Existing node runtime generation checks still apply after delivery. This
delivery check does not terminate work already running on administrator
revocation, or change existing session control authorization.

## Directory and creation

`GET /api/machines/<machine>/provider-accounts` returns
`{"ok":true,"accounts":[...]}` for the caller, at most 64 accounts per
owner/machine. The fixed bound requires no pagination. No deletion or credential
import is provided. Names are display labels, not verified email addresses:
1–80 trimmed characters without controls.

`POST /api/machines/<machine>/provider-accounts`:

```json
{"name":"Google work","client_token":"create-work-001"}
```

New submission returns 201; an example response is:

```json
{
  "ok":true,"created":true,
  "account":{
    "account_id":"pa_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "machine":"my-mac","name":"Google work","provider":"agy",
    "revision":1,"state":"starting","enabled":true,
    "created_at":"2026-11-25T10:00:00Z","updated_at":"2026-11-25T10:00:00Z"
  },
  "operation":{
    "command_id":"cmd_11111111111111111111111111111111",
    "account_id":"pa_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "revision":1,"operation":"create","state":"starting","status":"queued",
    "created_at":"2026-11-25T10:00:00Z","expires_at":"2026-11-25T10:05:00Z"
  }
}
```

`GET /api/provider-accounts/<id>` returns `{"ok":true,"account":{...}}`.
IDs are `pa_` plus 32 lowercase hex characters. Creation initializes a node
profile; its confirmed state becomes `signed_out`, without signing into Google.

## Operations and login

`POST /api/provider-accounts/<id>/operations` accepts:

```json
{"operation":"login","client_token":"login-work-001"}
```

```json
{"operation":"submit_login","client_token":"answer-work-001","login_command_id":"cmd_22222222222222222222222222222222","response":"PASTED_NATIVE_CODE_OR_CALLBACK_URL"}
```

```json
{"operation":"cancel_login","client_token":"cancel-work-001","login_command_id":"cmd_22222222222222222222222222222222"}
```

`enable`, `disable`, `logout` use only `operation` and `client_token` like login.
Extra fields are rejected. New operations return 202 with `ok`, `created`,
`account` and `operation` as above. Read
`GET /api/provider-accounts/<id>/operations/<command_id>` for operation state,
or replay the identical POST after a lost response.

Read the account until `waiting` exposes `authorization_url`,
`login_command_id` and `expires_at` (Unix seconds). Open the URL in the operator's
browser, authorize Google and submit the code/callback with the original flow
ID. The window is at most 300 seconds from Hub acceptance; network/process
startup consumes it. Waiting reports may shorten it. Login never opens a node
browser. ACP initialize/authenticate/session-new then verifies access without
sending a model prompt.

Only `https://accounts.google.com/o/oauth2/auth`, `response_type=code` and
`redirect_uri=https://antigravity.google/oauth-callback` are accepted. Callback
origin/path and state must match the flow. Duplicate query fields, credentials,
ports, fragments, multiline and oversized input are rejected. Raw codes must
be one bounded line. Do not change flow IDs to retry old codes.

The existing explicit session encryption key is required before login (503
`provider_login_encryption_unavailable` otherwise). Temporary response storage
uses AEAD with command ID associated data, never signed payloads/public DTOs or
logs. Terminal reports, command completion and expiry clear the secret on the
next repository access. Long-lived Google credentials remain on the node.

For the production `hub/web.py` entrypoint, explicitly configure
`AGENT_FLEET_SESSION_ENCRYPTION_KEY_B64` as base64 of 32 independently generated
random bytes in the existing private runtime environment file. Keep this key
stable across restarts; do not reuse the supervisor signing key. Embedded callers
may pass `session_encryption_raw` or `session_encryption_key_src` to `make_app`;
either explicit argument takes precedence over the environment. Missing or
malformed key material keeps login unavailable without a plaintext fallback.

## States, receipts and retries

| State | Meaning |
| --- | --- |
| `starting` | Accepted operation awaiting node confirmation. |
| `waiting` | Validated URL available; response needed before deadline. |
| `verifying` | Response accepted for original flow; native verification pending. |
| `ready` | Current node operation confirmed login; admission enabled. |
| `signed_out` | Profile exists without confirmed usable login. |
| `disabled` | Admission fenced; credentials retained. |
| `failed` | Operation failed/expired; explicit new attempt required. |

`operation.status` is the existing signed-command receipt (`queued`,
`delivered`, `succeeded`, `failed`, etc.). A succeeded login receipt means the
asynchronous flow started; inspect account state for task readiness. New
operations increment revision; old reports cannot restore ready after a newer
disable/logout. Stale reports return `accepted:false` and stop retrying.

When a `submit_login` operation reports `ready`, its original login operation
also retains `state=ready` atomically. Its short handoff deadline no longer turns
that completed flow into a failed operation. Original command IDs, receipt status
and expiry fields are preserved; `status=succeeded` still describes command
delivery, while `state=ready` describes the completed authentication flow.
For older records, reading/replaying an original login repairs a falsely expired
state only if the current account and its exact matching submit revision prove
that same flow completed. Success in a later login never rewrites an older failed
flow. This correction uses existing indexed records and needs no schema migration,
new command, OAuth attempt or renewal of the original deadline.

Mutation tokens are 1–128 ASCII characters, starting alphanumeric and then
allowing alphanumerics, `.`, `_`, `:`, `-`. They bind actor, machine, account,
operation and normalized request, including flow/response. Concurrent equal
requests create one persistent operation/command. Replay returns 200
`created:false` with original command/current state; it never enqueues or
renews TTL. Changed bindings return bounded 409 `idempotency_conflict`, without
original request/token/receipt. Current authorization is still required.

Active login blocks unrelated login/enable with 409 `provider_account_busy`;
cancel/disable/logout can fence it. Wrong/expired/unknown flow returns 409
`login_unavailable`. Invalid ID/body/token/response returns 400; body over
16 KiB returns 413; SQLite failure returns bounded 503
`provider_accounts_unavailable`. Unsupported native logout/cleanup is a failure,
not a claim that credentials were cleared. A new token is an explicit attempt.

## Node lifecycle and task identity

Profiles use `SHA256(account_id)/profile` under the owned supervisor store,
with POSIX private permissions or Windows private inheritable DACLs.
`GEMINI_HOME` points there. Every selected-account launch also explicitly passes
`agy acp --gemini-dir <profile> --app-data-dir antigravity-acp`; login,
authentication verification, task workers, logout and exact-session continuation
therefore use the same native credential and ACP history directories. This
follows T3's instance-bound profile and app-data launch contract. Directory
selection flags in trusted node configuration are rejected for account-bound
tasks rather than allowed to override the account. `SSH_CONNECTION`,
`AGY_ACP_FORCE_FILE_STORAGE=1` and disabled CLI auto-update retain the remote
file-storage behavior. Child environments exclude ambient Google/Gemini and Hub
credentials, browser/display variables and Windows case aliases. Existing
default login is not imported.

Legacy `antigravity-cli` or `antigravity` namespaces containing account data
beside the new `antigravity-acp` directory fail closed with
`provider_account_store`. Fleet never switches the native session database,
copies credentials, or merges histories implicitly. Such a profile needs explicit
reconciliation before it can run under the pinned ACP directory contract. Empty
namespace directories and the known `antigravity-cli/skills` directory (including
a directory link) are allowed. Only namespace entries are checked, at most two;
skill trees and credential/history contents are never scanned.

Multiple workers may use a ready account. Cross-process admission/mutation
locks guard generation fences; every worker holds a separate lease for the
vendor lifetime. Login/disable/logout fence admission before stopping selected
managed sessions and waiting for leases. Other accounts remain active.
Disable retains credentials; enable restores ready only with retained confirmed
login. Logout uses native negotiated ACP logout, preserving history/workspaces
and the executable. Enable after logout stays signed-out until new login.

The control client persists bounded operation/report records, never the code.
Restart interrupts pending login, fences its owned process and reports failure;
it never restarts login or replays secrets. Reports survive transient Hub
failures. Signed nonce/durable receipt rules prevent duplicate effects. Unknown
execution requires reconciliation or explicit retry.

An AGY task may select an account:

```json
{"machine":"my-mac","agent_type":"agy","project":"agent-fleet","instruction":"Check the failing tests.","client_token":"work-task-001","provider_account_id":"pa_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
```

Only AGY accepts the field. Owner/machine/readiness must match. Original task
replay recovers accepted work after disable without a new attempt. New tasks,
retry, continue and confirmation recheck readiness/owner. Public tasks and new
`session_metadata` events expose only the account ID; private leases carry the
owner digest. Exact continuation retains account/root/owner and native ID;
it cannot switch to another/default account. Omission preserves legacy behavior.

## Internal transport, migrations and verification

Signed `manage_provider_account` targets the account ID with no attempt. Payload
contains only account ID, revision, operation and owner digest.
Machine-only `POST /api/supervisor/provider-accounts/resolve` accepts
`{"command_id":"cmd_..."}` after delivery and within revision/deadline; login
configuration includes original `expires_at`. Machine-only
`POST /api/supervisor/provider-accounts/report` accepts bound command/account/
revision/state and optional bounded URL/expiry/error. Both require supervisor
credentials, not cookies/runner/ingest credentials.

The existing supervisor database gains `provider_accounts`,
`provider_account_operations` and `supervisor_meta.provider_accounts_schema=1`.
Account/token/command commit in one SQLite writer transaction. Task storage gains
nullable `provider_account_id` and
`task_repository_meta.provider_account_schema=1`; old tasks remain unbound.
Malformed/future schemas fail closed; partial migrations roll back. No database
or deployment process is added.

Delivery filtering adds the covering index `idx_provider_accounts_delivery` in
the same atomic initialization transaction, without new persistent fields or
changing schema version 1. Task delivery bindings live only in a connection-local
temporary relation and vanish when the poll closes; they do not alter task
storage schema. The indexed account/owner relation avoids SQLite bind-variable
limits and lets eligible work pass blocked queue entries.

See [tests](testing/README.md) and the
[plan](superpowers/plans/2026-11-25-agy-multi-account.md). The E2E test uses real
HTTP/SQLite, signed queue, an independent login/ACP subprocess and two supervised
workers, covering response loss, isolation, task binding, disable/enable/logout,
preserved history and the other account remaining active. Other suites cover
concurrency, revocation, migration failure, restart, expiry and corruption.
Fixtures call no network, vendor CLI or model. The desktop/mobile account UI is
covered by `tests/test_provider_accounts_frontend.py` against real Hub/SQLite,
with scripted node settlement. Real AGY/Google/quotas remain separate acceptance.
No automatic rotation or other auth methods are included.

Upstream reference: T3 Code commit
[`b042e4ee757947ca1cd47bb217c94296f9c695cf`](https://github.com/pingdotgg/t3code/commit/b042e4ee757947ca1cd47bb217c94296f9c695cf),
especially the [Antigravity guide](https://github.com/pingdotgg/t3code/blob/b042e4ee757947ca1cd47bb217c94296f9c695cf/docs/user/providers-antigravity.md).
See the [source comparison](research/t3code-architecture-reference.md).
