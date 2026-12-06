# Native Control Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or **superpowers:executing-plans** to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 Agent Fleet 中增加经过证据绑定的原生运行中输入、停止与恢复能力，让 Hub、节点和四类原生引擎共同区分“已接受”“已完成”和“结果未知”，并与现有 queue/writer fence 共用一条可审计的 session lane。

**Architecture:** Hub 只保存 actor-scoped opaque session reference、runtime generation、request/command receipt 与能力投影；原生 session、thread、turn、进程句柄、账号和工作区身份只留在节点。节点为每个 family 提供独立 adapter，并在发送前验证 session identity、worker boot/runtime generation、exact active turn 和 writer ownership；adapter 把原生 ack 映射为 `accepted`、明确协议拒绝映射为 `rejected`、写入后断线或无法判定映射为 `unknown`。queue、steer、interrupt 共享一个 session lane，unknown 永远走只读 reconcile，不能自动重放或降级为普通 user message。

**Tech Stack:** Python 3.10+、Flask、现有 Ed25519 supervisor command outbox、SQLite WAL、JSONL/JSON-RPC 原生协议、pytest、独立协议进程 fixtures、现有 agent-chat 静态 JavaScript、Codex app-server generated schema。研究 tarobird 的 prompt queue、cache/cursor/draft/outbox、adapter factory 和 directed grant 只提炼行为不变量；不复制 AGPL-3.0-only 实现或代码。

## Implementation status / 2026-12-02

| 范围 | checkpoint | 已有证据和未完成边界 |
|---|---|---|
| N1 | `7f889b5` | bounded 纯合同和 reserved syntax；无 active action、handler 或能力投影 |
| N2 | `00f2eb1` + `aa72757` | crash-safe mailbox/generation/lane 与 default-off Supervisor shared-writer seam；13 个 seam 用例包含 staged 后完成、实际 continuation 锁竞争；无生产 consumer |
| N3 codec / owned attachment | `5ebafde` + `fbbab82` | bounded codec、同进程 owner host/adapter、exact staged/generation/native turn CAS、原 first receipt 与 opaque completion/child proof；不含 thread/turn bootstrap、真实 account probe、capture integration 或公开 gate |
| N3 后续 | `c7b7ca9` / `3b94423` / `a44ed8d` | bounded bootstrap helper、sanitized capture mapper、原 owned RPC process pipe lease；无 account provenance/production launcher |
| N4/N5/N6 | `fc94379` / `525e33f` / `15f0bfa` | Claude/ACP unsupported facade 与 Pi codec/probe；无 live-input eligibility |
| N7/N8 核心 | `31eba45` | 同库 ledger/queue lane、source authority、2 秒 permit、HTTP、原 owner node handler；主控联合403、HTTP兼容223/5 skips、节点438/2 skips/6 subtests |
| N8 发布链 / N9 | `fa39f58` / `eec27ba` / `79a2f74` / `06b41a2` | 有界公平 publisher、显式原子 fallback、四窗格/账号隔离/lookup-only恢复已本地 checkpoint；node648/1skip、fallback backend673、frontend focused46/完整295；具体命令见来源记录 |
| N10 | 未真实验收 | production binding reader/launcher不存在，所有 family live input仍unsupported；L3/L4与生产snapshot阻塞保持 |

所有新 gate 默认关闭。N3 固定协议证据见 [来源记录](../../development/agent-workbench/references.md#n3-codex-app-server-协议证据2026-12-02)，整体状态和生产 snapshot 空间阻塞见 [交付登记](../../development/agent-workbench/delivery.md#交付登记表)。下面的勾选仅登记对应证据，原语或 codec 的 checkpoint 不勾选完整 runtime 集成。

## Global Constraints

- 计划实施前重新核对当前主分支和相关 agent 的最新接点；本计划只允许在 `codex/` 功能分支或独立 worktree 执行。
- 所有新文件和修改均为 UTF-8 无 BOM；所有节点动作必须有 bounded payload、固定 action、签名、过期时间、nonce 和 immutable receipt。
- `turn_handle`、`threadId`、原生 session id、transcript path、PID、argv、环境变量、provider token、账号邮箱和工作区路径永远不进入 Hub API、公开 DTO、浏览器存储或日志。
- 对外使用 `session_id` 的既有 URL 仍由现有 operator/native authorization 保护；steering 新入口必须复用 `SessionService.get_session()`、`project_session_access()`、账号 admission 和 adoption revocation，不由 workbench owner 字段授予权限。
- 任何能力只在对应 runtime 通过版本协商和 identity fixture 后投影；profile/family 名称、CLI `--resume` 存在、进程名、最近 transcript、PID 或历史成功不能单独证明 live steering。
- 默认 `native_input_enabled=false`；各 family gate 和真实版本 allowlist 默认关闭。关闭时不注册 route、adapter、poll handler 或新表，也不允许签发或执行新 action（纯合同 allowlist 可包含已知 action）；旧 `/api/sessions/<id>/messages`、queue 和 control API 的行为保持不变。
- steer 的 `accepted` 只代表原生引擎接受输入；`turn/completed`、Pi `agent_end` 或等价终态事件以及 writer release 才能证明完成。interrupt 的 RPC 响应不是停止证明。
- 发生 `unknown` 时只允许查询原 request 的 receipt、runtime generation、原生事件和 writer fence；禁止自动重发、自动 queue fallback、把 steer 改写成普通用户消息或以新 worker 替代原 worker。
- stop/interrupt 及原生子任务必须使用 node-scoped opaque handle 和 fence。没有 adapter 的明确 child completion / writer release 证据，lane 保持 blocked。
- 迁移与上线采用 shadow/backup/rollback：先部署节点并保持 Hub gates off，再开启能力投影和 route；回滚前先关闭新 action/route，保留 unknown ledger 与原 command receipt，不删除证据。
- 研究依据：Fleet 现有 `fleet_core/control.py` 的固定 action/payload 校验、`tools/supervisor/control_client.py` 的签名轮询、`tools/supervisor/continuation_capture.py` 的 writer fence、`tools/providers/acp_transport.py`/`agy_runtime.py` 的 ACP identity；Codex app-server 官方协议为 [developers.openai.com/codex/app-server](https://developers.openai.com/codex/app-server)。tarobird 仅作为行为对照，许可边界见 `docs/development/agent-workbench/references.md`。

---

## 能力与 family 支持矩阵

| Family | 当前 Fleet 已有能力 | N 计划接入 | 在证据完成前的对外状态 |
|---|---|---|---|
| Codex app-server | 只有 CLI `exec resume` 的新进程续接；当前 interactive session 没有 app-server exact ID handshake | 第一批：独立 JSONL/app-server adapter；`initialize` → `thread/start|resume` → `turn/start`；active turn 用 `turn/steer`，停止用 `turn/interrupt`；保存 `threadId + expectedTurnId + runtime_generation` | `steer`/`interrupt` 为 `unsupported`；CLI resume 不能伪装 live steer |
| Claude Code | `--print`/`--resume`/`--output-format stream-json` 的 one-shot continuation；没有已证明的双向 active-turn protocol | 第二批：独立 stream-json adapter；先通过 stdin envelope、ack、turn marker、interrupt/cancel、disconnect fixture 和真实版本 probe | 仅 `read`/queue；存在 `--resume` 不代表 steer 支持 |
| Pi | 可绑定 exact transcript/session path；无现成 Fleet live runtime | 第三批：独立 Pi RPC adapter；长生命周期 stdin JSON command；`steer` 或 `prompt` + `streamingBehavior:"steer"`；`id` response correlation | `success:true` 只表示 accepted/queued；没有 exact runtime marker 时 unsupported |
| Agy | 现有 ACP `initialize/authenticate/session/new|resume|prompt|cancel`、permission mailbox、session identity 和 settle barrier | 第四批：复用 `AcpTransport`、`AgyRuntime`、ACP mailbox 和 worker identity；只有真实 ACP 扩展提供 steer/interrupt receipt 时才增加输入 adapter | permission answer 与 steer 分离；当前 `session/prompt`/`session/cancel` 不自动宣称 live steer/stop |

真实验收每个 family 单独记录版本、OS、启动参数摘要、同一 native session、唯一可见 steering 文本、原始 ack、最终 completion/interrupt 证据和 writer release；fixture 不能替代真实 family/OS 验收。

## 文件地图

### 新增文件

- `fleet_core/runtime_input.py`：纯合同；`RuntimeInputCapability`、`SteeringOutcome`、`InterruptOutcome`、有界 payload 和 reason/state 枚举。
- `tools/providers/runtime_input.py`：节点内部 `LiveInputAdapter`、runtime binding、lane/fence 与 generation registry 抽象；不包含任何 family protocol。
- `tools/providers/codex_app_server.py`：Codex app-server framing、schema allowlist、thread/turn identity、steer/interrupt adapter。
- `tools/providers/claude_stream.py`：Claude 双向 stream-json framing、ack/turn marker、cancel/interrupt adapter；只有 fixture 证明后才启用。
- `tools/providers/pi_rpc.py`：Pi RPC command id correlation、steer/follow-up/interrupt adapter。
- `tests/test_runtime_input_contract.py`：纯合同和 payload 状态机。
- `tests/test_codex_app_server_runtime.py`、`tests/test_claude_stream_runtime.py`、`tests/test_pi_rpc_runtime.py`、`tests/test_agy_runtime_input.py`：family adapter 和协议 fixture。
- `tests/fixtures/providers/codex_app_server_peer.py`、`claude_stream_peer.py`、`pi_rpc_peer.py`：独立 literal protocol peers。
- `tests/test_native_control_http.py`、`tests/test_native_control_frontend.py`、`tests/fixtures/frontend/native_control_browser.cjs`：Hub/UI 合同。
- `docs/development/agent-workbench/native-control-acceptance.md`：逐 family/OS 的真实验收记录模板和发布矩阵。

### 修改文件

- `fleet_core/control.py`：先保留 `steer_native_turn`、`interrupt_native_turn` 的固定 syntax 合同和严格 payload；N7/N8 的 Hub/node gates 齐备后才加入活动 action 集合。
- `tools/supervisor/control_client.py`：注册 action handler、校验 gate、提交 adapter outcome，保持 unknown fence。
- `tools/supervisor/native_resume.py`：只保留旧 continuation；补充 runtime adapter 选择和 identity rejection，不把 resume argv 当 steer。
- `tools/supervisor/supervisor.py`、`tools/supervisor/model.py`：维护 control epoch、runtime generation、exact active turn 和 lane writer ownership。
- `tools/supervisor/native_requests.py`：复用 mailbox owner/request-id fencing 的只读 reconcile pattern，不接收任意 RPC。
- `hub/application/session_service.py`、`hub/domain/session_access.py`：能力投影、actor/账号/adoption/active-turn 复验和 steering/interrupt admission。
- `hub/application/supervisor_service.py`、`hub/infrastructure/supervisor_command_repository.py`：固定 command action、幂等键、receipt 状态和 unknown ledger；不创建第二 outbox。
- 新增 `hub/http/native_control_routes.py`、`hub/composition/routes.py`、`hub/composition/extensions.py`：注册 typed route 和 gate。
- `frontend/assets/api/client.js`、`frontend/assets/api/contracts.js`、`frontend/assets/views/agent-chat/service.js`、`state.js`、`live.js`、`messages.js`：能力、steer/queue/interrupt UI 和 unknown 只读恢复。
- `tools/providers/agy_runtime.py`：只在 ACP fixture/版本 allowlist 后增加可证明的 input hook；当前 permission/settle 语义必须保持。
- `tools/adapters/codex.py`、`tools/agent-runner.py`、`tools/session/runner_capture.py`、`tools/session/capture/structured_stream.py`：Codex worker 启动和 sanitized stream 接点；默认 CLI 流程不变。

## 端到端状态模型

### Hub 请求

`POST /api/sessions/<id>/steering` 的 JSON 严格为：

```json
{
  "client_token": "client-scoped idempotency token",
  "text": "bounded UTF-8 text",
  "expected_runtime_generation": "opaque generation returned by session detail"
}
```

请求不允许 `method`、`params`、`native_turn_id`、`thread_id`、`turn_handle`、`pid` 或任意 `action`。服务端检查 actor、session、current capability、expected generation、writer/lane availability 和 token binding，然后创建固定 `steer_native_turn` signed command。返回 `{session_id, command_id, status:"pending", request_id}`；不返回 native identifiers。

`POST /api/sessions/<id>/interrupt` 严格为：

```json
{
  "client_token": "client-scoped idempotency token",
  "expected_runtime_generation": "opaque generation returned by session detail"
}
```

它创建 `interrupt_native_turn` signed command。`POST /api/sessions/<id>/messages` 仍是 queue/continuation 语义；UI 的“改为排队”必须发起新的 message `client_token`，并记录 `replaces_request_id` 作为普通 Hub-side audit metadata，不能复用 unknown steer token。

### Node outcome

```python
@dataclass(frozen=True)
class RuntimeInputCapability:
    steer: bool
    interrupt: bool
    runtime_protocol: str
    protocol_version: str
    runtime_generation: str

@dataclass(frozen=True)
class SteeringOutcome:
    request_id: str
    state: Literal['accepted', 'rejected', 'unknown']
    reason_code: str

@dataclass(frozen=True)
class InterruptOutcome:
    request_id: str
    state: Literal['accepted', 'rejected', 'unknown']
    reason_code: str
    completion_observed: bool

class LiveInputAdapter(Protocol):
    def capabilities(self, session_id: str) -> frozenset[str]: ...
    def steer(self, session_id: str, turn_handle: str,
              request_id: str, text: str) -> SteeringOutcome: ...
    def interrupt(self, session_id: str, turn_handle: str,
                  request_id: str) -> InterruptOutcome: ...
    def reconcile(self, session_id: str, request_id: str) -> Mapping[str, object]: ...
```

`turn_handle` 只在 node-private registry 中解析。`runtime_generation` 在 worker boot、native thread/session replacement、identity/account/workspace change、adapter protocol version change 时生成新 opaque value；旧 command 一律 `rejected:stale_runtime_generation`。`turn_handle` 是 node-scoped opaque value；公开 `request_id` 是 Hub 签发的 operation identity，不等于原生 RPC request ID。两者均不能从进程名/PID 推断。

### 状态转换

| 操作 | 原生 ack | 后续证据 | Hub 对外状态 | 可否继续写入 |
|---|---|---|---|---|
| steer | 明确 accepted | 匹配原生 turn completion、所有已登记 child 完成和 writer release | `accepted` → `completed`/`failed`（事件投影） | 可继续同 lane 的 steer，但必须使用最新 expected turn/generation |
| steer | 明确 rejected | 无需 completion | `rejected`，`reason_code` | UI 可让用户显式 queue；未点击前不发 queue |
| steer | 写入后断线、response 丢失、native error 无法判定 | reconcile 不能证明原 request | `unknown` | lane blocked；只读 reconcile |
| interrupt | interrupt ack | 对应 turn completion status=interrupted + writer release | `accepted` → `interrupted` | completion/release 之前禁止 queue/steer |
| interrupt | 明确 rejected（无 active turn/stale turn） | 无 | `rejected` | 可按当前 capability 重新读取；不自动重试 |
| interrupt | ack 或写入后断线但无 completion | reconcile 未确认 | `unknown` | lane blocked；不能以进程退出猜测成功 |

## 持久化、进程所有权和恢复边界

节点 native runtime 往往在 worker 进程中，而 control client 可以是另一个进程。禁止靠 Supervisor 内存字典跨进程“找到”同一个 adapter，也禁止恢复时重新附着其他进程的 stdin。新增 `tools/providers/runtime_input_mailbox.py`：runtime owner 创建 node-private mailbox，绑定 `session_id + process_start_identity + worker_incarnation + native identity digest + account/workspace digest`；control client 只在证明 owner 仍存活且 generation 相同后写入固定 action。

同 session 首版最多一个未确认 runtime input command。mailbox owner 在原生 write **之前**以原 `command_id/request_id` 原子写 `dispatching`；write/ack 后追加 `accepted/rejected/unknown` receipt。恢复遇到 `dispatching` 一律 unknown，不重新调用 adapter。owner record/receipt 上限 16 KiB、0700 目录/0600 文件、fsync + atomic replace；无权限、symlink、owner incarnation 不匹配均 fail closed。复用 `runner_source.atomic_private_json/private_read`、`AcpMailbox` 的 liveness 纪律和 `OwnedLock`，不改变 ACP 原 mailbox 格式。

Hub 新增 `hub/infrastructure/runtime_input_schema.py`、`runtime_input_repository.py`、`hub/application/runtime_input_service.py`、`hub/domain/runtime_input.py` 和 `hub/composition/runtime_input.py`，存储使用 **现有 Supervisor command DB**，metadata key 为 `runtime_input_schema=1`，不修改现有 `schema_version=2`、`dispatch_schema=1` 或 `prompt_queue_schema=1`。同库 transaction 冻结 token binding、加密 operation body、runtime target digest 并插入原 signed command。first native outcome immutable；后续 reconcile 和 turn completion 是追加证据，不改写原 receipt。

现有 Supervisor receipt enum 保持：native accepted → `succeeded/native_input_accepted`（仅控制动作已经完成）；native rejected → `rejected/<bounded reason>`；native unknown → `failed/native_input_unknown`。rich runtime outcome 和 completion evidence 由 runtime-input ledger 查询，UI 必须显示“当前轮已接受”或“中断已请求”，不能把 legacy `succeeded` 显示为模型任务成功。未知 ledger 与 session lane barrier 同事务更新；原 receipt 先保存本地，再可重试上传，上传重试不重发 native action。

### 固定接点补充

| 文件 | 唯一责任 |
|---|---|
| `tools/providers/runtime_input_mailbox.py` | worker/control-client 跨进程的 exact owner、dispatching ledger 与固定 command mailbox |
| `tools/providers/codex_app_server_worker.py` | 用原 Runner process ops 启动 app-server、绑定原账号/工作区、写 capture event、持有 writer 并处理 mailbox；不暴露网络端口 |
| `fleet_core/runtime_input.py` | syntax-only validators，既不访问 DB 也不 import `tools` |
| `hub/domain/runtime_input.py` | `RuntimeInputScope` 和能力/授权纯投影 |
| `hub/infrastructure/runtime_input_schema.py` | 显式 schema=1 additive migration + schema inspector |
| `hub/infrastructure/runtime_input_repository.py` | 与 Supervisor outbox 同库的 token/CAS/receipt/observation/lane transaction |
| `hub/application/runtime_input_service.py` | current actor/native capability/account admission/dispatch reauthorization |
| `hub/http/native_control_routes.py` | `/steering`、`/interrupt`、原操作 lookup、node observation/outcome/authorization 路由；严格 JSON parsing |
| `hub/composition/runtime_input.py` | gate-off 无 store/worker/route；gate-on dependency checks |
| `tests/test_runtime_input_mailbox.py`、`tests/test_runtime_input_repository.py`、`tests/test_native_input_lane.py` | 崩溃恢复、同库事务、queue/interrupt races |

公开 runtime generation 使用 `rig_` + 64 小写 hex，worker incarnation 使用 node-private 32 hex；**active turn 变化时也必须产生新 generation**。这使浏览器持有的 expected generation 精确代表它看到的 active turn，Hub 不需要也不能保存 native turn ID。节点在发送前锁内再次比较 generation/active turn/epoch；如果原生引擎支持 `expectedTurnId`，还必须让原生协议执行同样 CAS。

## Native child handles 和原始 receipt 的补充约束

N2 增加 `NativeChildRegistry.register(session_id, native_child, runtime_generation) -> str`、`list_children(session_id, limit=32) -> tuple[dict,...]`、`stop_child(session_id, opaque_handle, expected_runtime_generation) -> InterruptOutcome`。返回 handle 为 `nch_` + 32 hex，绑定 node boot、runtime generation、parent session 和协议给出的原生 child identity；只允许对原 owner 登记的 child 操作。未知/过期 handle、另一节点的 handle、没有原生 stop 语义均拒绝，不执行进程名搜索或 PID 猜测。首版仅在节点 adapter 内部使用；Hub/UI 不提供 child-control 按钮，直到对应 family 完成公开合同与真实验收。N3/N5/N6 fixture 必须用 child registry 证明 parent foreground 结束后仍会保留 writer。

表中的 `unknown` 指未确定的交付或 completion evidence。若原生 ack 已持久化为 accepted，后来连接断开只能追加 `completion_unknown`，不能把原 outcome 改为 unknown/rejected；UI 同时显示“当前轮已接受”和“结束状态未确认”，lane 继续 blocked。只有原 ack 也无法确认时 first outcome 才为 unknown。

N9 的显式 fallback 使用新 route `POST /api/sessions/<id>/runtime-input/<request_id>/queue-fallback`，body 严格 `{client_token}`（新 queue token）。N7/N8 的 service 必须复验原 request 属于当前 actor/session 且 first outcome 明确 rejected、当前 queue capability 可用，再用原冻结文本调用现有 PromptQueueService 原协议创建一条 queue item，并保存原拒绝到新 item 的 audit association。相同 fallback token 返回原 queue item；不同 actor/session、accepted/unknown 原请求拒绝。wrapper 不扩展旧 messages/queue JSON schema；audit association 保存失败时只 lookup 原新 queue token，不再次创建 item。

## 实施任务

### Task N1: 纯合同、边界和固定 action

**Files:** Create `fleet_core/runtime_input.py`, `tests/test_runtime_input_contract.py`; modify `fleet_core/control.py`.

**Interfaces:**
- Consumes: `fleet_core.control.canonical_json_bytes`、`validated_control_payload`。
- Produces: 上文三个 dataclass；`validate_steering_payload(raw) -> dict`、`validate_interrupt_payload(raw) -> dict`；`RuntimeInputError(code,status)`；固定 action 和 reason allowlist。

**N1 接点校正（2026-12-02）：** 当前 `SupervisorService.available_actions()` 直接从 `CONTROL_ACTIONS` 派生公开动作，`enqueue()` 对新动作没有专用 gate；节点 `control_client._PAYLOAD_ACTIONS` 也镜像共享集合，旧 `_execute_payload()` 对未知 payload action 会误走 `apply_local_profile` 分支。因此 N1 只新增 `control.RUNTIME_INPUT_ACTIONS`（两项 known/reserved action）与 `validated_control_payload()` 的纯 syntax 分派，**不扩大**活动 `CONTROL_ACTIONS`/`PAYLOAD_ACTIONS`，不修改旧 receipt enum。`command_from_dict()` 和 `validate_command()` 对两项仍拒绝 `unsupported_action`；没有新增能力投影、签发、handler、route 或运行时。N7/N8 必须先实现独立 default-off Hub/node gates、服务签发与 dispatch reauthorization、exact generation/writer fence、专用 handler，再在同一受审集成中提升活动集合；同时同步 `SupervisorService.available_actions/enqueue`、node local action/state/precedence 集合和旧 exact-set tests。不能先提升集合再补 gate。

发布闭包只读核查：`fleet_core.client_release.CLIENT_PATHS` 递归包含整个 `fleet_core/`，`deploy/package-release.sh` 同样打包已跟踪的 `fleet_core/`，因此新增纯合同文件无需修改 manifest/schema。N1 未修改发布配置、未生成或发布制品；上线前仍须按 N10 验收。

- [x] **Step 1: Write failing boundary tests.**

```python
import pytest
from fleet_core.control import validated_control_payload
from fleet_core.runtime_input import SteeringOutcome, validate_steering_payload

GEN = 'rig_' + 'a' * 64

def test_exact_payload_and_no_arbitrary_rpc():
    valid = {'request_id': 'ri_1', 'text': '继续', 'expected_runtime_generation': GEN}
    assert validated_control_payload('steer_native_turn', valid) == valid
    for extra in ('method', 'params', 'native_turn_id', 'thread_id', 'pid', 'cwd'):
        with pytest.raises(ValueError, match='invalid_payload'):
            validate_steering_payload({**valid, extra: 'forged'})

def test_utf8_boundaries_and_outcome_does_not_claim_completion():
    valid = {'request_id': 'ri_1', 'text': '🌲' * 2000, 'expected_runtime_generation': GEN}
    assert len(validate_steering_payload(valid)['text'].encode('utf-8')) == 8000
    for text in ('', 'x' * 2001, '\ud800'):
        with pytest.raises(ValueError, match='invalid_payload'):
            validate_steering_payload({**valid, 'text': text})
    assert vars(SteeringOutcome('ri_1', 'accepted', 'native_ack')) == {
        'request_id': 'ri_1', 'state': 'accepted', 'reason_code': 'native_ack'}
```

- [x] **Step 2: Red.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_runtime_input_contract.py -q -p no:cacheprovider`; observed `ModuleNotFoundError: No module named 'fleet_core.runtime_input'` before implementation (2026-12-02).
- [x] **Step 3: Add the exact validators and immutable outcomes.** Core validation is:

```python
import re
from collections.abc import Mapping
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z')
_GEN = re.compile(r'rig_[a-f0-9]{64}\Z')

def _input_payload(raw, *, with_text):
    fields = {'request_id', 'expected_runtime_generation'} | ({'text'} if with_text else set())
    if not isinstance(raw, Mapping) or set(raw) != fields:
        raise ValueError('invalid_payload')
    if (not isinstance(raw['request_id'], str) or not _ID.fullmatch(raw['request_id'])
            or not isinstance(raw['expected_runtime_generation'], str)
            or not _GEN.fullmatch(raw['expected_runtime_generation'])):
        raise ValueError('invalid_payload')
    if with_text:
        text = raw['text']
        try:
            valid = isinstance(text, str) and 1 <= len(text) <= 2000 and len(text.encode('utf-8')) <= 8000
        except UnicodeError:
            valid = False
        if not valid:
            raise ValueError('invalid_payload')
    return dict(raw)

def validate_steering_payload(raw):
    return _input_payload(raw, with_text=True)

def validate_interrupt_payload(raw):
    return _input_payload(raw, with_text=False)
```

`SteeringOutcome.__post_init__` 检查 request id、state 和固定 reason codes；`InterruptOutcome` 同样检查，`completion_observed` 为严格 bool。reason codes 为 `native_ack, stale_runtime_generation, stale_turn, no_active_turn, writer_busy, authorization_revoked, account_binding_unverified, unsupported_version, source_unavailable, native_error, native_input_unknown, interrupted`；新增理由必须同步 contract tests。

- [x] **Step 4: Green.** 2026-12-02 fresh：纯合同 `153 passed`；再运行 `tests/test_runtime_input_contract.py tests/test_supervisor_control.py tests/test_node_command_control.py tests/test_provider_account_control.py tests/test_round7_client_release.py`，结果 `308 passed, 5 skipped`，原活动 action 与 receipt 合同不变。新测试覆盖 exact fields、request/generation syntax、2000 codepoints/8000 UTF-8 bytes、surrogate、不可变 outcome、严格 bool、独立 capability syntax、canonical signature/tamper，以及新 action 在旧 command gate 中保持拒绝。
- [x] **Step 5: Checkpoint.** 总控已审阅并以 `7f889b5 feat: define bounded native runtime input contract` 提交纯合同。N2 原语与 N3 独立 codec 已分别授权；共享 Supervisor/runtime 接点仍需单独集成，不随纯合同启用。

### Task N2: Cross-process mailbox、generation 和 shared writer fence

**Files:** Create `tools/providers/runtime_input.py`, `tools/providers/runtime_input_mailbox.py`, `tests/test_runtime_input_mailbox.py`, `tests/test_native_input_lane.py`; modify `tools/supervisor/model.py`, `tools/supervisor/supervisor.py`, `tools/supervisor/continuation_capture.py` at the existing writer seam.

**Interfaces:**
- Consumes: N1; `entry.control_lock/control_epoch`、`queue_evidence.writer_lock`、`OwnedLock`、`process_start_identity`、atomic private read/write。
- Produces: `RuntimeBindingRegistry.bind(session_id, *, native_identity, account_digest, workspace_digest, epoch) -> RuntimeBinding`；`replace_turn(session_id, native_turn) -> RuntimeBinding`；`RuntimeInputMailbox.submit(command) -> SteeringOutcome|InterruptOutcome`；`lookup(command_id) -> dict`；`SessionInputLane.check(binding) -> str|None`。RuntimeBinding 只有 registry/worker 可读取 native fields。

**2026-12-02 实施边界：** 原语 checkpoint `00f2eb1`；shared seam checkpoint `aa72757` 新增 `tools/supervisor/runtime_input.py`、`tests/test_runtime_input_supervisor.py`，并只在 `supervisor.py` 加显式 default-off 委托、provider lane 加 `check_staged`。复用真实 `queue_evidence.writer_lock` 和 `entry.control_lock/control_epoch`，执行 `entry → lane → registry → mailbox` 顺序；adapter 的 RPC waiter 不持这些锁。stage 后 disk completed 不能再 dispatch，exact release verifier 仍可核对 completed 状态。原 `model.py`/`continuation_capture.py` 无需改动。没有 family/owner release verifier 一律保留 writer，没有生产 consumer。总控 fresh N2/N3/queue/continuation union `775 passed in 26.06s`，准确命令见 [实现证据](../../development/agent-workbench/references.md#n2n3-当前进程所有权约束)。

- [x] **Step 1: Add independent-process and race evidence（原语 fixture）.** `00f2eb1` 的 mailbox test 使用独立 owner worker；wrong start identity、wrong incarnation、symlink、extra field、duplicate command with changed text、receipt write exception均拒绝。worker killed after dispatching 时恢复只 lookup，不重新 write。lane tests用 fake adapter记录实际 write 次数；这不证明真实 supervisor consumer 已接通。

```python
def test_turn_replacement_rotates_generation(registry):
    first = registry.bind('s1', native_identity='native-1', account_digest='a' * 64,
                          workspace_digest='b' * 64, epoch=4)
    second = registry.replace_turn('s1', 'private-turn-2')
    assert first.runtime_generation != second.runtime_generation
    assert registry.check('s1', first.runtime_generation) == 'stale_runtime_generation'

def test_interrupt_ack_does_not_release_writer(lane, binding):
    lane.record_interrupt(binding, accepted=True, completion_observed=False)
    assert lane.check_queue(binding.session_id) == 'native_interrupt_pending'
    assert lane.writer_held is True
```

- [ ] **Step 2: Red.** `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_runtime_input_mailbox.py tests/test_native_input_lane.py -q -p no:cacheprovider`; missing components must fail.
- [x] **Step 3: Implement generation and liveness checks（原语范围）.** Bind one owner to exact original session/account/workspace. Rotate generation on every active turn transition, owner incarnation/boot or binding change. 原语检验精确 binding、owner start identity/incarnation 和 epoch，并在 private lane staging／write 边界复验；不持短锁等待 RPC。目标 shared-seam 锁顺序仍为 `entry.control_lock → lane lock → mailbox lock`，真正 entry 集成留在 Step 4。

```python
from secrets import token_hex

def new_runtime_generation():
    return 'rig_' + token_hex(32)

def recovered_dispatch_state(record):
    if record['state'] == 'dispatching':
        return {'request_id': record['request_id'], 'state': 'unknown',
                'reason_code': 'native_input_unknown'}
    return {key: record[key] for key in ('request_id', 'state', 'reason_code')}
```

写入 `dispatching` 失败时不触碰 native pipe；native write 后 receipt persistence失败仍保留 unknown fence。跨 supervisor instances 使用同一个 native writer key，不能为每种输入动作生成不同 lock。

- [x] **Step 4: Integrate queue/interrupt race（显式私有 seam）.** `aa72757` 的 owner 持有既有 writer；真实 `ContinuationCapture.send(require_queue=True)` 在持锁期间返回 `session_busy`，exact release 后该锁可再次获得。unknown steer、interrupt ack、epoch/disk 变化不释放 writer；staged 后 disk completed 由 `check_staged` 拒绝 native write。N3/N8 的正式 launcher/handler 仍需独立装配，不能从 seam 的 fixture 推导生产 runtime 支持。
- [x] **Step 5: Green + P0 regressions（仅原语范围）.** 总控于 2026-12-02 fresh 运行 `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_runtime_input_contract.py tests/test_runtime_input_mailbox.py tests/test_native_input_lane.py tests/test_prompt_queue_node.py tests/test_continuation_results.py tests/test_native_continuation.py tests/test_prompt_queue_lane.py -q -p no:cacheprovider`，结果 `375 passed in 16.24s`。persist-failure、unverified escape、cleanup exception 和 unknown termination 原回归通过；共享运行时接通后仍须重新执行 Step 4 的集成验收。
- [x] **Step 6: Checkpoint（仅原语）.** 总控已以 `00f2eb1 feat: add crash-safe native input mailbox and lane primitives` 提交四个新增文件及原语计划登记，未修改共享 Supervisor/runtime seam；Step 4 仍未完成。

### Task N3: Codex app-server lifecycle、独立 codec 和 exact turn CAS

**Files:** Create `tools/providers/codex_app_server.py`, `tools/providers/codex_app_server_worker.py`, `tests/fixtures/providers/codex_app_server_peer.py`, `tests/test_codex_app_server_runtime.py`; modify `tools/providers/runtime_input.py`、`tools/adapters/codex.py`, `tools/agent-runner.py`, `tools/session/runner_capture.py`, `tools/session/capture/structured_stream.py`, `tools/supervisor/supervisor.py` 的现有 worker launch/capture 接点。

**Interfaces:**
- Consumes: N1/N2；generated schema；原 Runner process ops/capture、original-account recipe、registered workspace。
- Produces: `CodexAppServerAdapter.capabilities/steer/interrupt/reconcile`，`CodexAppServerWorker.run()`，native identity和turn events留在节点；sanitized capture events使用已有session event parser。

**N3a codec 实施边界：** `5ebafde` 只新增 `tools/providers/codex_app_server_codec.py`、`tests/fixtures/providers/codex_app_server_peer.py`、`tests/test_codex_app_server_codec.py`。固定 client request allowlist 和 server request/notification 方向分开验证；literal peer 不 import codec/N1。codec 提供 bounded JSONL framing、初始化顺序、唯一 request correlation、1 MiB frame／128 inflight、未知／反向 method 拒绝、明确取消而非批准 server approval，以及 write timeout/disconnect 的不重试语义。`turn/steer` ack、`turn/interrupt` 空对象 ack 均不证明 completed／writer release。下列 runtime/account/shared-file 步骤保持未完成。

**N3b owned attachment（`fbbab82`）：** 新增 default-off adapter、同 Supervisor 进程 owner-host 对象和独立 literal runtime peer；codec 增加 bounded `begin_steer/begin_interrupt` 与通知 observer，write 后返回只读 waiter。adapter 校验当前 binding、exact staged slot 和 caller 提供的独立 identity proof，通知只保留 bounded native identity/status；`turn/completed` 精确匹配 thread/turn、full item view、opaque ledger proof 与 child completion 后才可释放。unknown/迟到 ack 保留原 mailbox first receipt。该 host 自身不 fork Python worker，只有 native app-server 是 stdio child。此提交不提供 `thread/start|resume`/`turn/start`、原生 account probe、launcher/capture、公开 handler 或 gate；完整 N3 runtime 保持未完成。

- [x] N3a: 独立 codec、literal peer、方向／framing／correlation／timeout／ack 边界测试已 checkpoint 于 `5ebafde`。
- [ ] N3 runtime: exact original account proof、Fleet worker/capture、N2 shared seam、公开 gate 和真实 family 验收完成。

- [x] **Step 1: Freeze protocol evidence.** 本机 installed CLI `0.160.0` 已生成 440 个 schema（约 4.29 MB），未安装／下载新 CLI；schema 目录、steer/interrupt SHA-256 与官方协议结论已记入 [来源记录](../../development/agent-workbench/references.md#n3-codex-app-server-协议证据2026-12-02)。该证据只支持 codec 合同。
- [ ] **Step 2: Write literal fixture and red tests.** peer只import Python stdlib，不能import adapter或N1 serializer；stdin/stdout独立UTF-8 pipe。至少这些断言：

```python
def test_codex_steer_uses_expected_turn_and_does_not_start_new_turn(peer):
    adapter = peer('accepted')
    result = adapter.steer('public-s1', adapter.active_handle, 'ri_1', '补充')
    assert result.state == 'accepted'
    writes = peer.read_writes()
    steer = next(row for row in writes if row.get('method') == 'turn/steer')
    assert steer['params']['expectedTurnId'] == 'native-turn-1'
    assert steer['params']['threadId'] == 'native-thread-1'
    assert not any(row.get('method') == 'turn/start' for row in writes[peer.after_start:])

def test_codex_interrupt_empty_ack_is_not_completion(peer):
    adapter = peer('interrupt_ack_without_completion')
    outcome = adapter.interrupt('public-s1', adapter.active_handle, 'ri_2')
    assert outcome.state == 'accepted'
    assert outcome.completion_observed is False
    assert adapter.writer_released() is False
```

Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_codex_app_server_runtime.py -q -p no:cacheprovider`; expect missing adapter/worker.

- [x] **Step 3a: Implement app-server codec without changing ACP（N3a checkpoint）.** `5ebafde` 已实现省略 `jsonrpc` 的独立 codec、严格 UTF-8 object/frame、unique ID、1 MiB frame、128 inflight 和固定 method/方向 allowlist，ACP validator 不变。控制参数 builder 只发送：

```python
def steer_params(thread_id, turn_id, text):
    return {'threadId': thread_id, 'expectedTurnId': turn_id,
            'input': [{'type': 'text', 'text': text}]}

def interrupt_params(thread_id, turn_id):
    return {'threadId': thread_id, 'turnId': turn_id}
```

- [ ] **Step 3b: Integrate runtime thread/turn binding.** 在 codec 初始化后由 worker 绑定 `thread/start|resume` 原始 thread 和 `turn/start` response/notification。`turn/steer` response 须携带相同 `turnId` 才 accepted；`turn/interrupt` response 为 `{}`，只有匹配 `turn/completed`、status interrupted 和 writer/child proof 才证明停止。codec ack 本身不提供这些 runtime 证明。

- [ ] **Step 4: Bind the original account before publishing capability.** 当前 `queue_evidence.prove_binding()` 仅证明 Agy ACP 的 registered account，不可直接用于 Codex。Codex worker 必须冻结原 provider mode、原 `CODEX_HOME`/账号配置的 node-private身份、workspace registration 和启动 recipe digest；使用引擎提供的只读 account identity 证明当前 principal 未换，敏感值只存节点并以 digest 上报。若当前模式不能可靠证明原账号，投影 `account_binding_unverified` 并拒绝 live input，不借用终端默认账号或换新的 provider profile。版本/账号 probe 不能偷偷登录、发起 OAuth 或创建模型回合。加入 wrong-home、账号切换、配置 generation 改变和 proof 不存在的拒绝测试。
- [ ] **Step 5: Add worker identity/capture integration.** 使用`--listen stdio://`，不开放ws/network listener。先保留本runtime的exact thread marker，再发布capability；version/schema、账号/workspace或thread marker任意缺失均unsupported。worker保持原权限策略和注册工具边界；未知server-initiated request返回协议错误，不能默认批准。CLI `exec resume` 仅用于旧流程。
- [ ] **Step 6: Add complete scenario matrix and green.** response reorder、duplicate response、turn replacement、disconnect before write（明确rejected）、partial write/after ack disconnect（unknown/accepted原receipt）、native error、writer held、stop unconfirmed、process-tree child late、wrong account、revocation、unsupported version都必须有fixture。运行本文件及N2测试通过。
- [ ] **Step 7: Checkpoint.** stage exact N3 files；commit `feat: add gated Codex app-server runtime input`；Codex真实gate仍off直到N10验收。

### Task N4: Claude双向流的证据调查与独立adapter

**Files:** Create `tools/providers/claude_stream.py`, `tests/fixtures/providers/claude_stream_peer.py`, `tests/test_claude_stream_runtime.py`; modify `tools/providers/runtime_input.py` only at registration seam。

**Interfaces:**
- Consumes: N1/N2、Claude实际`--input-format stream-json --output-format stream-json`协议。
- Produces: `ClaudeStreamProbe(version, schema_digest, supports_ack_identity, supports_exact_turn, supports_interrupt)`；`ClaudeStreamAdapter`遵守`LiveInputAdapter`；未证明字段任何一个为false即unsupported。

**当前最小实现边界：** 先新增 `tools/providers/claude_stream.py` 与 `tests/test_claude_stream_runtime.py`，提供严格 probe/空 version+schema enable allowlist、只引用既有 binding 的 unsupported facade；无合格 ACK/exact-turn 协议前不创建 transport、fake receipt 或 active turn，不调用任何原生写。`replay-user-messages` 只证明 echo 选项，不能证明唯一原生接受或 exact-turn CAS。真实账号协议采集与原生控制启用仍是独立后续证据。

- [ ] **Step 1: Freeze version/protocol facts.** 当前已观察CLI `2.1.318` help暴露stream input/output、session-id、resume；它只证明选项存在。用独立测试账号/注册sandbox采集stdin envelope、ack、active turn marker和interrupt receipt；记录准确官方/随包来源，不从tarobird代码推导native wire。
- [ ] **Step 2: Add red probe and ambiguity tests.**

```python
def test_resume_flag_alone_cannot_enable_live_steer():
    from tools.providers.claude_stream import ClaudeStreamProbe
    probe = ClaudeStreamProbe('2.1.318', '', False, False, False)
    assert probe.capabilities() == frozenset()

def test_claude_write_without_unique_ack_remains_unknown(peer):
    adapter = peer('disconnect_after_write')
    result = adapter.steer('public-s1', adapter.active_handle, 'ri_1', '补充')
    assert (result.state, result.reason_code) == ('unknown', 'native_input_unknown')
    adapter.reconcile('public-s1', 'ri_1')
    assert peer.native_write_count == 1
```

Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_claude_stream_runtime.py -q -p no:cacheprovider`; missing probe/adapter fail。

- [ ] **Step 3: Implement bounded protocol eligibility.**

```python
from dataclasses import dataclass

@dataclass(frozen=True)
class ClaudeStreamProbe:
    version: str
    schema_digest: str
    supports_ack_identity: bool
    supports_exact_turn: bool
    supports_interrupt: bool
    def capabilities(self):
        if not self.schema_digest or not self.supports_ack_identity or not self.supports_exact_turn:
            return frozenset()
        return frozenset({'steer'} | ({'interrupt'} if self.supports_interrupt else set()))
```

family gate还必须校验allowlisted version/schema_digest。stream parsing 1MiB帧、UTF-8 strict、partial event bounded、request correlation独立。协议若只能接受后续用户消息、不能CAS exact active turn，则本工作包成功交付**明确 unsupported**和采集证据，不发明steer ack。没有合格native wire不发送user-message来模拟steer。

- [ ] **Step 4: Test session/account isolation and green.** fixture覆盖wrong session/turn、ack reorder、malformed JSON、native error、disconnect、late partial、interrupt unconfirmed和版本拒绝；原`--print --resume` continuation suite继续通过。
- [ ] **Step 5: Checkpoint.** exact N4 files commit `feat: gate Claude live input on exact protocol evidence`。

### Task N5: Pi RPC的response correlation与turn边界

**Files:** Create `tools/providers/pi_rpc.py`, `tests/fixtures/providers/pi_rpc_peer.py`, `tests/test_pi_rpc_runtime.py`; modify `tools/providers/runtime_input.py` only at registration seam。

**Interfaces:**
- Consumes: N1/N2；Pi RPC官方[command documentation](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/rpc-commands.md)和installed package；node-private exact session path。
- Produces: `PiRpcAdapter`、`PiRuntimeProbe`；long-livedRPC和request ledger，不能共用Claude/Codex的native identity parser。

**2026-12-02 实际版本校正：** 本机 Pi 为 `1.1.0`，不能以旧 probe 注释中的 `0.84.4` 作为 wire 依据。安装包 `rpc-mode` 对每个输入行异步调用 `handleInputLine`，`steer` 无 `expectedTurn`，且 session `_queueUserInput` 会 await input handlers；仅串行 Fleet owner 的读 event/write pipe 不能消除 native child 内跨 turn 竞态，因此本轮 Pi enable allowlist 为空、exact-turn eligibility 固定 false、adapter 零 native write。独立 codec/probe 可验证 framing/correlation/timeout，但不等于 active input。`agent_end` 仅是 low-level run，自动工作 settled 需 `agent_settled`；`abort` 虽等待 idle，却不清 queued steer，后续可能继续。不得偷偷增加破坏性的 `clear_queue` 来模拟停止。版本与安装包 hash 见 [来源记录](../../development/agent-workbench/references.md)。

- [ ] **Step 1: Freeze version and literal protocol scenarios.** 使用`pi --version`/`pi --help`及安装包`docs/rpc-commands.md`；采集`prompt`, `steer`, `abort`, `get_state`实际schema、disposition和agent lifecycle。文档确认command `id`用于response correlation，events通常无command id。
- [ ] **Step 2: Red acceptance/unknown test.**

```python
def test_pi_accepted_is_not_agent_completion(peer):
    adapter = peer('accepted_then_waiting_tools')
    outcome = adapter.steer('public-s1', adapter.active_handle, 'ri_1', '补充')
    assert outcome.state == 'accepted'
    assert adapter.completion_observed('ri_1') is False
    assert adapter.writer_released() is False

def test_pi_response_reorder_cannot_swap_requests(peer):
    adapter = peer('response_reorder')
    first, second = adapter.fixture_concurrent_requests('ri_1', 'ri_2')
    assert first.request_id == 'ri_1' and second.request_id == 'ri_2'
```

Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_pi_rpc_runtime.py -q -p no:cacheprovider`; missing adapter fail。

- [ ] **Step 3: Implement exact Pi command serializer.**

```python
def steer_command(request_id, text):
    return {'id': request_id, 'type': 'steer', 'message': text}

def prompt_steer_command(request_id, text):
    return {'id': request_id, 'type': 'prompt', 'message': text, 'streamingBehavior': 'steer'}
```

只对同runtime、same active turn、single input lane发送。`response.command/id/success/data.disposition`必须匹配；`success:true`不代表completion。Pi缺原生expected turn CAS时，须证明owner读event与command write严格串行并能证明active boundary；无法消除跨turn竞态则`steer`保持unsupported。不能用event无id的顺序猜request receipt。

- [ ] **Step 4: Implement abort/completion fence.** `abort` success仅request ack；须同native session的agent end/idle、tracked tool任务settled、worker确认writer release。write/EOF后无response为unknown；get_state只能辅助read-only reconcile，不能证明哪条文本已接收。
- [ ] **Step 5: Green and checkpoint.** 完整fixture包含stale turn、disconnect前后、duplicate ids、native error、wrong account、unsupported version、child晚完成；本文件+N2通过；exact N5 files commit `feat: add gated Pi RPC runtime steering`。

### Task N6: Agy复用ACP并清楚区分permission、steer、cancel

**Files:** Create `tools/providers/agy_runtime_input.py`, `tests/test_agy_runtime_input.py`; existing `tools/providers/agy_runtime.py` and ACP mailbox wire remain unchanged unless a separately reviewed read-only snapshot seam is required. The facade references the original Agy runtime; it does not create a second identity or registry.

**Interfaces:**
- Consumes: `AgyRuntime.session_id/invocation/background_pending/permissions`、`AcpTransport.client_inflight`、`AcpMailbox.live_owner()`。
- Produces: `AgyRuntimeInputAdapter`的capability facade；现有ACP未证明steer时固定rejected/unsupported，不建立第二session身份。

- [ ] **Step 1: Red permission/cancel tests.**

```python
def test_agy_permission_answer_is_not_a_steering_capability(agy_adapter):
    assert 'interactive_questions' in agy_adapter.session_capabilities
    assert 'steer' not in agy_adapter.capabilities('public-s1')

def test_agy_cancel_notification_does_not_prove_writer_release(agy_adapter):
    result = agy_adapter.interrupt('public-s1', agy_adapter.active_handle, 'ri_1')
    assert result.completion_observed is False
    assert agy_adapter.writer_released() is False
```

Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_agy_runtime_input.py -q -p no:cacheprovider`; absent adapter fails。

- [ ] **Step 2: Implement honest capability facade.**

```python
def agy_live_input_capabilities(acp_capabilities):
    # Current Fleet ACP contract has prompt/resume/cancel, not a steer receipt.
    return frozenset()
```

`answer_native_request`继续原权限问题路径；不得给`session/prompt`加text就声称steer。当前ACP若只有`session/cancel`notification，允许既有cancel流程运行，但新`interrupt_native_turn`必须返回unsupported，直到fixture证明matching turn终态和child release。

- [ ] **Step 3: Add settle/wrong-owner regressions.** 原foreground response已结束而`background_pending`、permission callback或`client_inflight`仍活跃时writer保持。wrong account、revocation、wrong start identity、incarnation改变、session mismatch都在write前拒绝。
- [ ] **Step 4: Green and checkpoint.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_agy_runtime_input.py tests/test_native_continuation.py tests/test_native_delivery_receipts.py -q -p no:cacheprovider`; exact N6 files commit `feat: project ACP live input capabilities without parallel identity`。

### Task N7: Hub同库ledger、observation与dispatch授权

**Files:** Create `hub/domain/runtime_input.py`, `hub/infrastructure/runtime_input_schema.py`, `hub/infrastructure/runtime_input_repository.py`, `hub/application/runtime_input_service.py`, `tests/test_runtime_input_repository.py`; modify `hub/application/supervisor_service.py`, `hub/infrastructure/supervisor_command_repository.py`, `hub/infrastructure/prompt_queue_repository.py`, `hub/domain/session_access.py` only at lane/authority seams。

**Interfaces:**
- Consumes: N1 wire validators、N2 node generation、existing `SupervisorService.enqueue(..., connection=conn)`。
- Produces: `RuntimeInputScope(actor, session_id, machine_id, attempt_id, can_read, can_control, runtime_generation, target_digest)`；`RuntimeInputService.submit(actor,session_id,operation,raw)`、`.lookup(actor,session_id,client_token)`、`.authorize_dispatch(machine,command_id)`、`.record_outcome(machine,raw)`。

- [x] **Step 1: Red token/transaction tests.** Same token/same binding returns originalcommand；换actor/session/action/text/generation一律conflict且不泄露原正文；outbox insert exception回滚operation；native action写入前revocation会拒绝；unknown保留barrier；迟到old boot observation拒绝；freshness hard bound 30s。

```python
def test_runtime_operation_and_command_are_atomic(repo, enqueue):
    enqueue.side_effect = RuntimeError('injected before command commit')
    with pytest.raises(RuntimeError):
        repo.submit(scope(), operation='steer', client_token='tok-1', text='补充',
                    expected_generation='rig_' + 'a' * 64, enqueue=enqueue)
    assert repo.lookup(scope(), 'tok-1') is None
    assert repo.command_count() == 0
```

Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_runtime_input_repository.py -q -p no:cacheprovider`; absentrepo fail。

- [x] **Step 2: Implement explicit additive schema=1 migration.** gatedcomposition在原Supervisor DB执行预备backup，再`BEGIN IMMEDIATE` migration/inspection；key unavailable或库不存在拒绝，不悄悄建第二库。核心表：

```sql
CREATE TABLE runtime_input_operations (
 request_id TEXT PRIMARY KEY, command_id TEXT NOT NULL UNIQUE,
 token_digest TEXT NOT NULL UNIQUE, actor_id TEXT NOT NULL,
 session_id TEXT NOT NULL, operation TEXT NOT NULL,
 target_digest TEXT NOT NULL, content_digest TEXT NOT NULL,
 body_cipher TEXT, runtime_generation TEXT NOT NULL,
 created_s REAL NOT NULL
);
CREATE INDEX idx_runtime_input_session_created
 ON runtime_input_operations(session_id,created_s,request_id);
CREATE TABLE runtime_input_outcomes (
 request_id TEXT PRIMARY KEY, command_id TEXT NOT NULL UNIQUE,
 state TEXT NOT NULL, reason_code TEXT NOT NULL, observed_s REAL NOT NULL
);
CREATE TABLE runtime_input_evidence (
 evidence_id INTEGER PRIMARY KEY AUTOINCREMENT,
 request_id TEXT NOT NULL, evidence_kind TEXT NOT NULL,
 evidence_digest TEXT NOT NULL, observed_s REAL NOT NULL,
 UNIQUE(request_id,evidence_kind,evidence_digest)
);
CREATE INDEX idx_runtime_input_evidence_request
 ON runtime_input_evidence(request_id,evidence_id);
CREATE TABLE runtime_input_lanes (
 session_id TEXT PRIMARY KEY, command_id TEXT NOT NULL,
 state TEXT NOT NULL, runtime_generation TEXT NOT NULL,
 updated_s REAL NOT NULL
);
```

observation表独立按`machine_id,session_id,node_boot_id,sequence`保存不超过32行一批的最新opaque generation/capabilities/target/account/workspace digests；退休boot不可再上报。表结构、unique/nonpartial indexes、nullability和meta值全部inspector验证。body AeadBox加密/AAD绑定request、actor、session、digest；旧outbox仍含node执行所需签名payload，不声称整个数据库已加密。

- [x] **Step 3: Implement atomic submit/outbox/lane.** request_id服务器生成`ri_`+32hex；client_token只保存digest（沿现有token冲突规则）；freeze digest包含actor、session、operation、exact text、generation。先lookup原binding，再复验当前读权限；不依赖list-time capability。新operation和`enqueue`同transaction。若queue表存在，queue promotion和direct append均检查`runtime_input_lanes`，unknown/pending interrupt不得晋升；N gate关闭时无新表查询副作用。
- [x] **Step 4: Implement authorization immediately before dispatch.** node在nativewrite之前调用机器认证的`POST /api/supervisor/runtime-input/authorize`，只带originalcommand_id。Hub重读command actor、source/adoption state、账号original binding、expectedgeneration、权限revision/command expiry。返回短期signedpermit，固定TTL=2s并绑定command/session/machine/target digest/generation；node验证签名和当前binding后write。无法连Hub时不发送nativeinput；明确未write返回rejected。不得宣称可与远端revocation实现跨进程原子性：permit发出之后到实际write存在≤2s租期窗口，审计记录permit revision/issued_at；高敏感策略不发permit。测试覆盖enqueue后/permit前revocation、expiredpermit、wrongmachine以及permit后revocation的明确租期语义。
- [x] **Step 5: Implement lookup and outcomes.** first native outcomeimmutable；conflictingduplicate拒绝。accepted receipt随后有unknown连接状态时，保留accepted原receipt并追加transport/writerblocked证据，不能退回rejected。旧nativeworker未知时只调用原 operation 的只读 lookup，不能重enqueue。retention：正文7天后可清空cipher，token tombstone至少保留现有command retention；unknown/active operation不得清除。per session未确认operation最多1条，actor每分钟60条、全局保留上限10000条（到限拒绝新建，不清除unknown）。
- [x] **Step 6: Green transaction/migration/queue regressions.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_runtime_input_repository.py tests/test_prompt_queue_repository.py tests/test_prompt_queue_lane.py tests/test_prompt_queue_authority.py tests/test_supervisor_control.py -q -p no:cacheprovider`；真实bad-index、migration rollback、two connections并发、outbox conflict、feature-off全部通过。
- [x] **Step 7: Checkpoint.** N7/N8 action/handler 同一受审集成提交 `31eba45`，避免单独提升活动动作；publisher、fallback 与 production binding reader 不在此 checkpoint。

### Task N8: Signed node actions与HTTP capability/read-only recovery

**Files:** Create `hub/http/native_control_routes.py`, `hub/composition/runtime_input.py`, `tests/test_native_control_http.py`; modify `tools/supervisor/control_client.py`, `tools/supervisor/native_requests.py` only if extracting shared authorization routine, `hub/application/session_service.py`, `hub/http/supervisor_routes.py`, `hub/composition/routes.py`, `hub/composition/extensions.py`, `hub/composition/app_config.py`, `hub/config.py`。

**Interfaces:**
- Consumes: N1 validators、N2mailbox、N7service/permit/outcomes。
- Produces: fixed native actions，session `runtime_input` DTO，operator routes与machine-auth node routes。

最终route map固定为：

| Route | 身份 | 行为 |
|---|---|---|
| `POST /api/sessions/<id>/steering` | existing operator/native rights | strict body如上；202返回原command/request |
| `POST /api/sessions/<id>/interrupt` | existing operator/native rights | strict body如上；202不等于停止 |
| `POST /api/sessions/<id>/runtime-input/operations/lookup` | same actor/source read authority | 严格 body `{client_token}`；no-store；只查询原操作，不 dispatch |
| `POST /api/supervisor/runtime-input/observations` | machine-bound supervisor | ≤32 strict observation，retiredboot/sequence拒绝 |
| `POST /api/supervisor/runtime-input/authorize` | machine-bound supervisor | N7short permit，wrongmachine不返回binding |
| `POST /api/supervisor/runtime-input/outcomes` | machine-bound supervisor | immutable originaloutcome +boundedcompletion evidence |

- [x] **Step 1: RedHTTP/security tests.**

```python
def test_steer_rejects_arbitrary_native_method(client, runtime_service):
    response = client.post('/api/sessions/runner_fixture/steering', json={
        'client_token': 'tok-1', 'text': '补充',
        'expected_runtime_generation': 'rig_' + 'a' * 64,
        'method': 'thread/inject_items'})
    assert response.status_code == 400
    runtime_service.submit.assert_not_called()

def test_unknown_lookup_never_enqueues(client, runtime_service):
    runtime_service.lookup.return_value = {'state': 'unknown', 'request_id': 'ri_1'}
    assert client.post('/api/sessions/runner_fixture/runtime-input/operations/lookup',
                       json={'client_token':'tok-1'}).status_code == 200
    runtime_service.submit.assert_not_called()
```

Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_native_control_http.py -q -p no:cacheprovider`；missingroutefail。

- [x] **Step 2: Add default-off composition.** config固定`native_input_enabled=False`、`native_input_migrations_enabled=False`和family gates `codex_app_server_input_enabled=False, claude_stream_input_enabled=False, pi_rpc_input_enabled=False, agy_acp_input_enabled=False`。allowlist为空默认unsupported。Hubgateon要求durableSupervisor、signingkey、sessionstore、explicitbodykey和schema=1已迁移；migrationgate单独运行。nodegate独立；两端只开一端均拒绝。
- [x] **Step 3: Add strict routes and current capability projection.** sessionDTO只加：

```json
{
 "runtime_input": {
  "available": true,
  "capabilities": ["steer", "interrupt"],
  "runtime_generation": "rig_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "reason_code": "native_ack"
 }
}
```

缺观察/过期/错账号/版本不支持时`available:false,capabilities:[],runtime_generation:null,reason_code:<bounded>`。capability不进入旧`append_user_turn`allowed_actions推断；server仍独立复验。unknown lookup 不创建 command；采用只读 POST，token 不进入 URL 或访问日志；响应`Cache-Control:no-store`。HTTPauth需保留accountsboundary的ordinary-user native拒绝；node凭据不能当operator。
- [x] **Step 4: Add controlclienthandlers and receiptmapping.** handler从signedpayload读取request/generation、验证commandtarget、gate、permit，然后交mailbox。顺序固定：known originalcommandlookup → currentauthority → generation/fence → nativewrite。duplicatepoll只上传原receipt。existingcontrol终止/quarantine优先于steer，interrupt优先于新的steer，任何优先级都不能把已可能write的请求伪造rejected；N7lane保存unknown。把runtimeactions加入对应低优先级集合和stateallowlist，terminal会话拒绝；不修改`terminate_session`旧语义。
- [x] **Step 5: Green compatibilitymatrix.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_native_control_http.py tests/test_node_command_control.py tests/test_native_session_api.py tests/test_session_access_consistency.py tests/test_adoption_control_http.py tests/test_provider_account_control.py -q -p no:cacheprovider`。gateoffstartup不新建表、route404、node不接handler；旧DTO和busy行为通过。
- [x] **Step 6: Checkpoint.** N7/N8 coherent checkpoint `31eba45`；主控fresh具体命令见来源记录。此项仅指现有service/routes/node handler，非生产启用或publisher完成。

### Task N9: Agent-chat输入模式、中断状态与unknown只读恢复

**Files:** Create `frontend/assets/views/agent-chat/runtime-input.js`, `runtime-input-journal.js`, `tests/test_native_control_frontend.py`, `tests/fixtures/frontend/native_control_browser.cjs`; modify `frontend/assets/api/client.js`, `frontend/assets/api/contracts.js`, `frontend/assets/views/agent-chat/service.js`, `state.js`, `live.js`, `messages.js`, `frontend/assets/app.js` identity cleanup seam。

**Interfaces:**
- Consumes: N8strictDTO/routes、已有`identityLifetime`、nativequeuejournal、readersignal/abortgeneration；四窗workbench经原agent-chatadapter接入，不复制一套reader。
- Produces: service `.steer/.interrupt/.lookupRuntimeInput`，capability-driven mode，account/origin/session/operation-scoped pending journal。

- [x] **Step 1: Redbrowserfixture.** 记录所有fetch；测试“下一轮”“补充当前轮”显式选择、accepted文案、rejected显式queuefallback、unknown 刷新仅调用只读 lookup、interruptack按钮持续等待、accountswitch丢弃迟到receipt、workerturngeneration改变、390px键盘和aria状态。

```javascript
const assert = require('node:assert/strict');
const writes = [], lookups = [];
page.on('request', request => {
  if (request.method() !== 'POST') return;
  if (request.url().endsWith('/runtime-input/operations/lookup')) {
    lookups.push(request.postDataJSON());
  } else if (/\/(steering|interrupt|messages|prompt-queue\/items)$/.test(request.url())) {
    writes.push(request.url());
  }
});
await page.goto(origin + '/session/' + sessionId + '?view=chat');
await page.getByText('补充是否送达尚未确认', {exact:true}).waitFor();
await page.reload();
await page.getByText('补充是否送达尚未确认', {exact:true}).waitFor();
assert.deepEqual(writes, []);
assert.ok(lookups.length >= 2);
assert.ok(lookups.every(row => row.client_token === originalToken));
```

在 fixture 中先导入 journal 模块、保存冻结 unknown operation，再执行上面的恢复断言；沿用当前 Playwright/Node assert runner，不能引入新的 Vitest/Jest 依赖。Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_native_control_frontend.py -q -p no:cacheprovider`；先因缺模块/fixture失败。

- [x] **Step 2: Implement service and strictparser.** frozenoperation包含originalclient_token、text、expectedgeneration、request/commandid、authenticatedaccount和identityepoch。POST前持久化pending；response丢失后lookuporiginaltoken。publicparser拒绝nativefield、wrongsession、wrongcommand；signal取消不等于服务器未执行。

```javascript
export function runtimeInputPresentation(receipt) {
  if (receipt.state === 'unknown') return {label:'补充是否送达尚未确认', canQueue:false, readOnly:true};
  if (receipt.state === 'rejected') return {label:'当前轮未接收这条补充', canQueue:true, readOnly:false};
  return {label:'当前轮已接受补充', canQueue:false, readOnly:false};
}
```

interrupt展示单独文案“已请求中断，等待结束确认”；matchingcompletion+writerrelease前不得显示“已停止”。acceptedsteer不插入第二个乐观user-message，原nativeevent到达后按request关联去重。
- [x] **Step 3: Implement journal and identitycleanup.** key=`[origin,authenticatedAccountId,typedSessionRef,operation]`；稳定account缺失memoryonly。refresh / route enter 只恢复 card 并调用只读 lookup；logout/accountswitch立即abort、clearactiveplaintext、invalidateepoch；lateack不能清另一个账号草稿。unknownoperation不因TTL、paneclose或缓存压力自动清除；与W4pendingoperations整合使用相同冻结operation，不互相触发重放。
- [x] **Step 4: Add explicitqueuefallback.** 仅原steer明确rejected且当前queuecapability可用才提供按钮；按钮点击创建**新**queuetoken，Hub-side关联原request（关联字段经专用service登记，不能塞进现有严格messagesJSON）。unknown不提供fallback。队列accepted/steeraccepted是两个独立receipt，不合并。
- [x] **Step 5: Greenbrowserandfrontendregressions.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_native_control_frontend.py tests/test_native_chat_frontend.py tests/test_prompt_queue_frontend.py tests/test_prompt_queue_identity_lifecycle.py -q -p no:cacheprovider`；浏览器fixture检查4pane同时运行无第二reader、unknown lookup 只读、sessiongeneration更换和390px可达性。实现UI前先按`awesome-ui-kit`执行proactivelookup，再复用现有input/timeline组件。
- [x] **Step 6: Checkpoint.** 基础 `79a2f74`，fallback `06b41a2`；后端 `eec27ba`，publisher `fa39f58`。主控与独立前端联合证据见 [来源记录](../../development/agent-workbench/references.md#n9转队列节点发布与结果审查2026-12-02)。

### Task N10: 逐family真实验收、发布和回滚证据

**Files:** Create `docs/development/agent-workbench/native-control-acceptance.md`; modify `docs/development/agent-workbench/README.md`, `subsystems.md`, `references.md`, `docs/native-session-api.md`; add fixture cases to N2–N9测试，不能用文档状态取代fixture。

**Interfaces:**
- Consumes: N1–N9greenfixtures、真实CLI版本和approvedsandbox；原capture/session/command/artifact通道。
- Produces: per-family/per-OS验收矩阵、allowlistedversion/schema_digest、默认关闭的新版本策略、部署/回滚SOP。

- [ ] **Step 1: Runfullfocusedmatrix.**

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
 tests/test_runtime_input_contract.py tests/test_runtime_input_mailbox.py \
 tests/test_native_input_lane.py tests/test_runtime_input_repository.py \
 tests/test_codex_app_server_runtime.py tests/test_claude_stream_runtime.py \
 tests/test_pi_rpc_runtime.py tests/test_agy_runtime_input.py \
 tests/test_native_control_http.py tests/test_native_control_frontend.py \
 tests/test_prompt_queue_node.py tests/test_prompt_queue_lane.py \
 tests/test_native_continuation.py tests/test_continuation_results.py \
 tests/test_review_runner_control.py tests/test_round7_client_release.py \
 -q -p no:cacheprovider
```

Expected: allpass；单个familyunsupported是通过了拒绝测试，不是该family真实steering通过。

- [ ] **Step 2: Capture real acceptance for each eligible family/OS.** 在已有明确授权的sandbox/账号执行，不触碰生产会话；无测试账号/权限时标`not_run`并保持familygateoff。每行完整记录：

```yaml
family: codex
os: macos
engine_version: "captured-from-installed-cli"
schema_digest: "sha256-of-generated-schema"
status: not_run
request_id: null
same_native_session_proved: false
unique_visible_steering_message_count: 0
original_receipt_digest: null
turn_completion_digest: null
writer_release_digest: null
interrupt_completion_digest: null
verified_at: null
```

`status`允许`not_run,passed,failed,unsupported`。只有run产生真实值后可把`passed`写入；nativeidentifier不写公开repo，以sanitizeddigest和privateevidence location引用。依次测试单条steer、active-turn替换拒绝、断线afterwrite、interruptackwithoutend、child晚完成和wrongaccount。每条模型输入计入测试预算，不为了freshness反复真实调用。

- [ ] **Step 3: Deploy in safe order.** （1）Hubroutes/gatesoff、backupexistingSupervisorDB和nodeprivateledger；（2）节点发布支持新action但familygatesoff；（3）显式migration并验证meta/index/nullability；（4）开readonlycapabilityprojection；（5）只开真实通过的family/version/OS；（6）观察原receipt、unknownlane和queuepromotion，不能把transportuptime当验收。
- [ ] **Step 4: Rehearse rollback.** 先禁新HTTP写操作和签发permit，再停止投递新action；等待已发operation明确终态或保留unknownbarrier。旧节点不得接收新action；旧Hub对保留ledger只读。不降级删除schema，不清理unknown，不把acceptedrequest再发queue。需恢复DB时使用停写窗口中的同unitbackup；恢复旧DB不能抹除backup之后的已发命令证据，先保留并reconcile该窗口，否则不执行恢复。
- [ ] **Step 5: Documentationclosureandcheckpoint.** 在README挂本计划/验收入口，subsystems标已实现与unsupported分列，references更新本次exactSHA/协议版本与真实限制；vault文档由总控按master规则维护并完成双向索引，不由子任务擅自写vault。Run`git diff --check`、UTF-8/BOM和本地链接检查；exactN10filescommit `docs: record native input acceptance and rollout gates`。

## 完整fixture矩阵和责任归属

| 必验场景 | 主测试任务 | 禁止的假成功 |
|---|---|---|
| response reorder/duplicate id | N3/N4/N5 | 以最后一个response回答所有请求 |
| active turn替换、worker重启、旧generation | N2/N3/N7 | 命中新turn或以新worker重放旧请求 |
| disconnect beforewrite | N2/N3–N5 | 未证明未write却称rejected |
| disconnect afterwrite/beforeack | N2/N3–N5 | 自动重发或queuefallback |
| accepted后disconnect | N3–N7 | 覆盖accepted原receipt；误把writer空闲 |
| nativeerror/unsupportedversion | N3–N6 | 用CLIresume模拟steer |
| writerlock/queuepromotion竞态 | N2/N7 | 新建第二nativewriter |
| stopack/unconfirmedstop | N2/N3–N6 | RPC返回就称已停止 |
| nativechild晚完成/processtree | N2/N3/N5/N6 | 以前台assistantreply结束释放writer |
| authorizationrevocation | N7/N8 | 只在入队时验一次权 |
| wrongaccount/workspace/session | N2–N8 | 相同family或同owner推导控制权 |
| HTTP响应丢失/refresh/accountswitch | N8/N9 | 自动POST；迟到响应写入新账号草稿 |
| explicitrejected→queue | N7/N9 | unknown也fallback；复用steertoken |
| gateoff/migrationrollback | N7/N8/N10 | 关闭route却仍启动adapter或自动迁移 |

## W1只读审查的独立发现（不阻塞N、不得混入N提交）

审查时间2026-12-02，文件为共享工作树当时版本，不代表后续修复状态。

1. **已复现的activity-index检查缺口。** `hub/infrastructure/platform_db_workbench.py:inspect_workbench_directory()` 对 `idx_workbench_runs_owner_conversation_activity` 只检查`PRAGMA index_info`列名，未检查index是否nonpartial/nonunique或DESC。用相同四列但`WHERE state='running'`的partialindex，validator返回True，而真实无statefilter的latest-runquery执行计划为`SCAN runs`和`USE TEMP B-TREE FOR ORDER BY`，破坏有界卡片查询承诺。修复属于W1owner：用`PRAGMA index_list(runs)`检查`unique=0,partial=0`、`index_xinfo`检查key列与DESC，并增加bad-indexmigrationtests。
2. **没有把nativeauthorization误报为漏洞。** 当前codec的ref/cursor绑定actor，composition在每次list/open调用`accounts.is_active_admin()`；这与既有nativeoperator/admin边界一致。`SessionService.get_session()`无actor参数本身不能证明越权；N新写操作仍须currentcapability/originalaccount复验。
3. **v4migration已有明确计划授权。** W1计划已定义`platform_workbench_directory_v1`→version4，现有`MAX_READER_VERSION`负责旧reader边界。不能仅因`SCHEMA_VERSION=3`把additiveversion4误报为缺陷；需保留gateoff、oldreader兼容和rollback证据。

## Self-review与交付边界

- [x] N规格全部接点已有任务：N1合同、N2exactbinding/fence、N3Codex、N4Claude、N5Pi、N6ACP复用、N7Hubledger/auth、N8action/HTTP、N9UI恢复、N10真实验收。
- [x] signedaction固定；浏览器不能传nativeRPC/nativeID；Hub不import`tools`；nativeprotocol各自独立文件。
- [x] queue与steer显式选择，rejected才可新请求fallback，unknown 只 lookup；reconnect不重放。
- [x] accepted与completed/interrupted分离；foreground结束、interruptack、进程名/PID均不能替代writerrelease。
- [x] 计划的完整进程 fixture 矩阵已定义：response reorder、turn replacement、disconnect 前后、native error、writer lock、stop 未确认、process tree、revocation、wrong account 和 unsupported version；已执行子集与尚未装配范围分列于 N2/N3，不能将此设计检查视作全部 runtime fixture 已通过。
- [x] 默认gatesoff、additivemigrationbackup、旧API兼容、rollback和逐family/OS真实证据已定义。
- [x] 文档为实施计划；未凭本计划宣称任何family的liveinput已实现或真实验收通过。

**执行顺序：** N1→N2→N3；N4、N5、N6可由独立agent在各自文件边界并行；N7依赖N1/N2接口冻结，N8在N3/N7后集成，N9在N8strictDTO冻结后实施，N10由总控逐项验收。总控保留sharedseam文件写权限；协议agent不得同时修改`control_client.py`、`session_service.py`、`supervisor_command_repository.py`或`continuation_capture.py`。
