# Agent Workbench Prompt Queue Implementation Plan

> **实施状态（2026-12-01）：** Q1–Q7 已在 `codex/agent-workbench-prompt-queue` 功能分支实现；已 rebase 至 main `08c4afc` 并补强 AGY 原 task 账号准入与节点启动代际。Q8 的最终门禁、跨平台 CI、真实供应商试点与生产发布分别记录，不将本地 fixture 视为真实供应商支持。原始检查项保留为可审计的实施计划，实际证据以 [P0 验收记录](../../testing/prompt-queue-acceptance.md) 为准。

**Goal:** 为受管、精确绑定的非交互原生会话提供可编辑的持久待发队列，复用签名 command 和原结果证据，避免重复执行。

**Architecture:** 队列表和 Supervisor command 共用原数据库，通过同一连接原子 promotion。SessionService 保留直接发送准入，所有追加入口共用执行槽；dispatcher 只在可信空闲及原 command-bound 结束证据成立时推进。节点仍是 writer 和原生身份的最后执行防线。

**Tech Stack:** Python 3.10+、Flask、SQLite WAL、现有 AES-GCM/AeadBox、模块化静态 JavaScript、pytest 与现有 Playwright fixture。

## Global Constraints

- 固定研究基线 `a5011274f98e5ae149867c5dcf57113b15a96ee7`；实施前重新 rebase 最新 main 并核对接点。
- 主工作树受保护；实施使用分支或隔离工作树，UTF-8 无 BOM。
- 规格：[总体架构](../../development/agent-workbench/architecture.md)、[P0 合同](../../development/agent-workbench/prompt-queue.md)、[验收矩阵](../../development/agent-workbench/delivery.md)。合同优先于示例代码。
- 不改旧直接消息 API 语义，不以 queue 放开 busy；不向 PTY/stdin 注入文本，不自动切账号、换机重放或清除 unknown。
- 每次测试只使用临时数据库、独立测试账号和假运行时；真实引擎 L3／生产 L4 按显式试点步骤执行并保存证据。
- 容量、超时、状态与错误码采用合同固定值；不得用实现方便更改语义。
- 每项任务先建立能失败的行为证据，再最小实现，再跑专项和相关现有回归。提交只包含该任务文件。

---

## 文件与接口预先约定

完整文件责任见 [file map](../../development/agent-workbench/delivery.md#2-p0-文件责任与边界)。以下接口均为拟新增，实施时一起定义，避免任务之间猜测名称。

```python
# fleet_core/prompt_queue.py
from dataclasses import dataclass
from typing import Literal, Mapping

@dataclass(frozen=True)
class QueueSubmission:
    client_token: str
    text: str

@dataclass(frozen=True)
class QueueMutation:
    request_id: str
    expected_revision: str
    action: Mapping[str, object]

class QueueError(ValueError):
    def __init__(self, code: str, status: int):
        self.code, self.status = code, status
        super().__init__(code)

# 解析函数：严格字段；validate text 复用 fleet_core.control 原规则。
# parse_submission(raw: Mapping[str, object]) -> QueueSubmission
# parse_mutation(raw: Mapping[str, object]) -> QueueMutation
# content_digest(text: str) -> str
# submission_digest(actor: str, session_id: str, text: str) -> str
# mutation_digest(actor: str, session_id: str, mutation: QueueMutation) -> str
```

repository 对应用层公开：`init()`、`submit(scope, submission)`、`mutate(scope, mutation)`、`snapshot(scope)`、`find_operation(scope, *, client_token=None, request_id=None)`、`history(scope, limit, before)`、`events(scope, after, limit)`、`promote(scope, evidence, enqueue)`、`reconcile(scope, evidence)`。find_operation 的两个标识必须恰好一个非空，分别查询原提交或原 mutation；不产生任何写入。`scope` 和 `evidence` 必须是 Q1 定义的不可变类型，不能由 HTTP 原样字典构造。repository clock 可注入；enqueue 只能使用 repository 当前事务 conn。

拟新增 domain 类型：

```python
# hub/domain/prompt_queue.py
from dataclasses import dataclass
from typing import Literal

@dataclass(frozen=True)
class QueueScope:
    actor: str
    session_id: str
    machine_id: str
    attempt_id: str
    target_digest: str
    can_read: bool
    can_enqueue: bool
    reason_code: str

@dataclass(frozen=True)
class CompletionEvidence:
    session_id: str
    command_id: str | None
    attempt_id: str
    execution: Literal['idle', 'running', 'succeeded', 'failed', 'rejected', 'unknown']
    fresh: bool
    target_digest: str
    reason_code: str
```

evidence reader 在构造 succeeded 前必须验证 command-bound 结果、结束边界与当前 freshness；bool `fresh` 不是客户端可提交字段。QueueScope 只是一份当前读取结果，不替代节点执行前复验。

## Task Q1：纯合同、资格与结束证据

**Files:** Create `fleet_core/prompt_queue.py`、`hub/domain/prompt_queue.py`、`hub/domain/prompt_queue_ports.py`、`tests/test_prompt_queue_contract.py`；Modify `hub/domain/session_access.py`。

**Interfaces:** 消费原 payload validator／session 权限事实；产出上面的解析与 dataclass、`queue_scope(...) -> QueueScope`、`completion_evidence(...) -> CompletionEvidence`。函数参数从可信记录显式传入，不读取全局 app 或数据库。

- [ ] 写并运行以下行为测试，先看到缺模块／缺函数失败：

```python
import pytest
from fleet_core.prompt_queue import QueueError, parse_submission, parse_mutation

def test_queue_text_uses_existing_2000_character_boundary():
    assert parse_submission({'client_token': 'q-1', 'text': '中' * 2000}).text == '中' * 2000
    with pytest.raises(QueueError, match='invalid_message'):
        parse_submission({'client_token': 'q-2', 'text': '中' * 2001})

def test_queue_rejects_unknown_native_target_fields():
    with pytest.raises(QueueError):
        parse_submission({'client_token': 'q-1', 'text': 'continue', 'native_id': 'forged'})

def test_mutation_revision_is_canonical_decimal_string():
    with pytest.raises(QueueError):
        parse_mutation({'request_id': 'm-1', 'expected_revision': '01',
                        'action': {'type': 'cancel', 'item_id': 'pqi_one'}})
```

- [ ] 实现严格解析、canonical digest、状态枚举和固定上限；错误只返回 code/status。
- [ ] 为 busy可保存／identity缺失／agf终端／adoption／旧节点分别加 scope 参数化测试；为 `appended`、跨 command 结果、执行 unknown 和可信结束加 completion 测试。对应 Q-A11/A14/A18/A22。
- [ ] 运行 `python3 -m pytest tests/test_prompt_queue_contract.py tests/test_session_access_consistency.py tests/test_agent_capability_layers.py -q`；全部通过且原 direct busy 断言不变。
- [ ] 提交 `feat(queue): define bounded input and authority contracts`。

## Task Q2：持久队列、加密与迁移

**Files:** Create `hub/infrastructure/prompt_queue_repository.py`、`tests/test_prompt_queue_repository.py`；Modify `hub/infrastructure/supervisor_command_repository.py` 的独立 schema 装配，不修改既有 meta 键含义。

**Interfaces:** 消费 Q1、`AeadBox`、Supervisor DB 与注入 clock；产出 repository 除 promotion 之外的全部操作。`submit` 返回 `{item,revision,replayed}`；`mutate` 返回 receipt+snapshot，确定性拒绝保存后抛 QueueError。

- [ ] 建立临时真实 Supervisor DB fixture（先初始化现有 repository，再 queue.init），以及 `QueueScope(actor='owner',session_id='runner_one',machine_id='m1',attempt_id='a1',target_digest='a'*64,can_read=True,can_enqueue=True,reason_code='')`。key 固定 `bytes(range(32))` 仅用于测试，clock 为测试可推进数值。
- [ ] 写失败测试：8 个独立连接同 token submit；同 token 不同内容；编辑后原 token 找回；CAS 拒绝后延迟重放；队头暂停／重排；24h 不续期；50/51、500/501 与全局上限；cipher/AAD 损坏。对照 Q-A01–A04/A16/A19/A20。
- [ ] 实现同库 `BEGIN IMMEDIATE`、表／索引／CHECK、密文与摘要、mutation receipt、revision、稳定 history/event cursor、速率窗口。
- [ ] 增加未知 schema／部分表／nullable PK／索引错误／迁移中断测试。用回滚式有效与无效 insert 探针证明约束存在；迁移失败原库不改变。对应 Q-A21。
- [ ] 运行 `python3 -m pytest tests/test_prompt_queue_repository.py tests/test_provider_accounts.py tests/test_session_schema.py -q`；确认跨重启同 item、无明文日志与无原 schema 回归。
- [ ] 提交 `feat(queue): persist encrypted prompts and mutation receipts`。

## Task Q3：用例、HTTP、能力与默认关闭装配

**Files:** Create `hub/application/prompt_queue_service.py`、`hub/http/prompt_queue_routes.py`、`hub/composition/prompt_queue.py`、`tests/test_prompt_queue_service.py`、`tests/test_prompt_queue_http.py`；Modify `hub/config.py`、composition routes/extensions/app_config、`session_service.py`。

**Interfaces:** 消费 scope reader 和 Q2；公开 service `submit(session_id,raw,actor)`、`mutate(...)`、`snapshot(...)`、`find_operation(...)`、`history(...)`、`events(...)`。HTTP 路径／DTO／错误严格按队列合同，不能借用原 `/messages` 增加 mode。

- [ ] 使用 `create_app(FleetConfig.from_root(tmp_path,...))` 的现有 HTTP fixture 模式，构造已验证 Runner 记录；开 queue gate，但 dispatch 关闭。
- [ ] 先写 API 测试：busy保存202、unsupported409、未认证401、不同actor的token不可读、额外字段400、旧revision409、API关闭503或能力不可用且无表写入。覆盖 Q-A02/A14/A15/A22/A26。
- [ ] 实现 service 的读权限／新写权限分离，路由严格字段与单值 cursor，统一异常；只读 lookup 的 token 只在请求正文且不写日志。gate off 不初始化临时存储。
- [ ] 将 queue 能力投影到详情／目录／主助手读取的同一 session DTO；不能改变旧 `message_delivery` 与 `allowed_actions`。
- [ ] 运行 `python3 -m pytest tests/test_prompt_queue_service.py tests/test_prompt_queue_http.py tests/test_session_access_consistency.py tests/test_assistant_session_capabilities.py -q`。
- [ ] 提交 `feat(queue): expose authenticated queue APIs and capabilities`。

## Task Q4：所有原生追加入口的同库执行槽

**Files:** Modify `supervisor_service.py`、`supervisor_command_repository.py`、`session_service.py`、`agent_session_service.py`、相关交互／控制接点；Extend `tests/test_prompt_queue_service.py`、`tests/test_session_access_consistency.py`、`tests/test_assistant_vm_sessions.py`。

**Interfaces:** 新增 repository 内部 `assert_followup_lane(conn,session_id,attempt_id,queue_item_id=None)`；只接受可信队列事务上下文，HTTP 不得传 queue_item_id。现有 `enqueue(...,connection=conn)` 保持兼容。

- [ ] 先写 direct-send 与 queue submit/promotion 竞争，断言只有一条普通追加 command；已有 token 恢复仍返回原 command。
- [ ] 写 terminate/quarantine 同事务屏障、主助手直接入口、普通交互回答与 native_permission 独立通道测试。不得用 blanket guard 阻止当前回合回答权限问题。对应 Q-A09/A15。
- [ ] 实现同库 guard：查 active、未解决 direct command、pending队列与高优先级控制；拒绝插队／并发，原幂等恢复优先于新准入。
- [ ] 将所有新增绕过参数限制在内部服务，repository 拒绝外部／autocommit／其他DB连接。运行 `python3 -m pytest tests/test_prompt_queue_service.py tests/test_session_access_consistency.py tests/test_assistant_vm_sessions.py tests/test_supervisor_control.py -q`。
- [ ] 提交 `fix(queue): serialize every native follow-up admission`。

## Task Q5：原子 promotion、调度与恢复

**Files:** Extend queue repository；Create `hub/application/prompt_queue_dispatcher.py`、`tests/test_prompt_queue_dispatcher.py`；Modify composition/lifecycle 的显式周期调度接点。

**Interfaces:** `PromptQueueDispatcher.tick() -> TickSummary`，`TickSummary` 字段 `scanned_sessions,promoted,reconciled,blocked,errors` 均有界计数。repository `promote(scope,evidence,enqueue)` 在当前 conn 调用 issuer；返回 item／command 引用，不返回签名 envelope 给前端。

- [ ] 先写真实 SQLite + 真正 SupervisorService fixture，故障注入在 command insert 后、item update 前。断言同库回滚后 commands 和 item 都未变化。
- [ ] 写 promotion 提交后重建对象、双 dispatcher、paused、review_required、unknown、expired with/without dispatch、结果晚到等测试。Q-A05–A08/A10–A13/A16–A18。
- [ ] 按合同顺序实现 `promote/reconcile`；signature在短事务内生成，不做网络；恢复始终找原 command，terminal result 用 exact binding验证。
- [ ] 实现每秒最多32 session 的可恢复轮转扫描，避免总取前32导致饥饿；事件只唤醒，周期读做兜底。关闭 gate 后停止promotion但保留读取／核对。
- [ ] 在10000 pending fixture测量 p95 与查询计划；不满足验收阈值时保留报告并优化索引／锁长度。运行 `python3 -m pytest tests/test_prompt_queue_dispatcher.py tests/test_prompt_queue_repository.py tests/test_workflow_coordinator.py -q`。
- [ ] 提交 `feat(queue): promote prompts atomically and reconcile exact results`。

## Task Q6：节点能力、writer 与逐轮结束证据

**Files:** Modify `tools/supervisor/control_client.py`、`native_resume.py`、`tools/session/runner_capture.py`、现有 session capability合同和 signed client packaging清单；Create `tests/test_prompt_queue_node.py`；Extend `tests/test_continuation_results.py`。

**Interfaces:** Runner 仅在具备精确绑定、writer互斥、同command结束结果与恢复spool时上报 `queued_followup_v1`。原 command payload仍只有现有允许字段，队列 item 不成为任意本地参数。

- [ ] 先写本地协议／子进程 fixture，模拟 busy/idle、外部writer、错误账号、结束结果晚到、进程退出与spool恢复。断言调用计数、原生session ID、command绑定。
- [ ] 实现实际能力声明与节点执行前复验；旧节点无字段按unsupported。不能仅看family名称或客户端版本号上报能力。
- [ ] 验证 `appended` 后进程仍跑，Hub不发下一条；进程结束但结果未上传时只重传原结果。对应 Q-A11/A12/A14/A22/A27。
- [ ] 运行 `python3 -m pytest tests/test_prompt_queue_node.py tests/test_continuation_results.py tests/test_native_continuation.py tests/test_review_runner_control.py -q`；相关平台限定项在对应CI job验证。
- [ ] 提交 `feat(queue): advertise verifiable native follow-up completion`。

## Task Q7：前端队列、草稿与原操作找回

**Files:** Create `frontend/assets/views/agent-chat/prompt-queue.js`、`queue-journal.js`、`tests/test_prompt_queue_frontend.py`、`tests/fixtures/frontend/prompt_queue_browser.cjs`；Modify API client/contracts、agent-chat与service/state、已有样式与静态打包清单。

**Interfaces:** `createPromptQueueController({sessionId,service,journal,onChange})` 返回 `mount/suspend/resume/dispose`；service方法对应Q3；journal以origin/account/session隔离，只恢复冻结原操作。

- [ ] UI实现前应用 awesome-ui-kit lookup，选择已有 ChatPromptInput、pane、状态卡和菜单；不复制全套聊天页。
- [ ] 先写浏览器验收：busy仍能输入排队、编辑/暂停/重排、commit后取消409、错误保留正文、原提交和mutation只读lookup恢复、不同账号不泄露、390px键盘操作、迟到请求取消。Q-A23–A25。
- [ ] API parser严格处理revision字符串、unknown、缺失能力；new queue端点失败不自动fallback `/messages`。
- [ ] IndexedDB先保存冻结提交，再POST；响应丢失先调用只读lookup找回。离线仅保存draft，页面恢复不自动发业务写POST；存储失败提示仅内存可恢复。
- [ ] 运行 `python3 -m pytest tests/test_prompt_queue_frontend.py tests/test_native_chat_frontend.py tests/test_frontend_contracts.py tests/test_package_frontend_release.py -q`，使用现有浏览器运行时并保留1440/390截图／写请求计数。
- [ ] 提交 `feat(queue): add recoverable prompt management to native chat`。

## Task Q8：集成、试点、发布与文档闭环

**Files:** Update `docs/native-session-api.md`、`native-web-frontend.md`、`agent-capability-architecture.md`、本目录交付登记；新增验收记录 `docs/testing/prompt-queue-acceptance.md`；修改现有 journeys 定义和客户端打包检查。

**Interfaces:** 输出每个Q-A ID的测试函数／证据链接、对应Hub/节点版本与gate；未验证family必须保留unsupported。

- [ ] 执行 [新增专项命令](../../development/agent-workbench/delivery.md#5-验证命令与证据分级) 与受影响旧回归；完成Q-A01–Q-A28映射，没有空白验收项。
- [ ] 执行现有Linux／Windows／macOS完整CI与release-evidence；检查默认关闭、API-only、dispatch-enabled三个配置组合。
- [ ] 按队列合同的发布顺序做指定真实引擎试点：两条待发、第一条忙碌、唯一原命令、第二条等待结束、同native ID、编辑／取消、断线找回；逐family/OS登记，未运行者不宣称支持。
- [ ] 发布前rebase最新main，部署同run产物，核对公网资源、Supervisor DB迁移和真实节点capability。回滚演练先冻结promotion再排空，保留unknown ledger。
- [ ] 更新原API/前端/能力文档为已实现事实，更新Obsidian导航与部署记录；只将有L4证据范围标已发布。
- [ ] 提交 `docs(queue): record contracts acceptance and rollout evidence`。

## 计划自检与交接

- [ ] 所有数据／错误／路由与P0合同一致，新增名称有唯一定义。
- [ ] 每个Q-A有具体测试或人工证据，跨平台skip有对应真实执行记录。
- [ ] 队列、command、native回合、产物和接受状态未合并。
- [ ] 没有通过UI、主助手、恢复接口或旧节点绕过执行槽。
- [ ] 当前gate、支持family、schema及回滚边界都已记录。

本文件保留最初的任务拆分与验收要求；未逐项勾选的历史步骤不表示代码仍未实施，也不表示其发布门槛已经满足。Q1–Q7 的实现、后续整合修复与实际执行证据统一维护在 [P0 验收记录](../../testing/prompt-queue-acceptance.md)；Q8 的跨平台 CI、真实引擎试点和生产验证分别登记。真实引擎未验证的范围继续保持 unsupported。
