# Agent 工作台后续子系统规格

> 开发设计 v1 · 2026-12-01 · 全部为拟新增设计。P0 合同独立见 [消息队列](prompt-queue.md)。入口：[文档索引](README.md)。

## 通用开发约束

各工作包独立 gate、独立验收，不以其余工作包是否上线为前提。现有 actor、owner/workspace、operator/admin 边界不变。公开 DTO 使用不透明引用；新增命令 action 只在 `fleet_core` 定义 wire 合同，Hub 不 import `tools`。

下面的文件名中“新增”是计划位置；“修改”均是固定基线的现有接点。未来实现前检查最新主分支，变更接点时同步本文件和验收矩阵，不维护两份互相矛盾的规格。

## W：通用会话工作台、草稿与收件箱

### 产品合同

会话引用为 `{kind:'platform'|'native'|'muse', id:string}`，服务端根据 kind 映射到原服务，不能由浏览器拼 native 路径。通用卡片包含显示名、项目引用、Agent family、节点显示名、最近活动、能力、等待原因和深链。没有某项事实时显示未知，不能从 Agent 名字推导模型或权限。

拟新增 `AgentProfile`：`profile_id, owner_id, revision, display_name, machine_id, registered_project_id, family, model_profile_id?, provider_account_id?, enabled`。它是启动偏好，不是会话、账号、项目授权的副本。创建任务时冻结 profile revision 和真实目标；profile 后来变更不改写原任务。

拟新增接口：

| 接口 | 合同 |
|---|---|
| `GET /api/workbench/sessions?kind=&limit=50&cursor=` | 按当前权限聚合摘要；limit 1–100；opaque 稳定分页，失权引用不返回 |
| `GET/POST /api/workbench/agent-profiles` | 当前 actor 的配置；严格引用目录，无任意路径和命令 |
| `POST /api/workbench/agent-profiles/<id>/mutations` | request_id + expected_revision；修改／启停，幂等与 CAS |
| `GET /api/workbench/inbox?limit=50&cursor=` | 授权提问、失败、unknown、等待接受；不复制源状态机 |
| `POST /api/workbench/inbox/<id>/read` | 只标阅读；不能回答授权、接受交付或解除 unknown |

收件箱 item 唯一键为 `(owner, source_kind, source_id, source_revision, notice_class)`，源事件失效后标 resolved；点击动作仍到原接口复验。已读与已解决分开。P1 可以先通过有界查询生成收件箱投影，真正通知发布前必须完成持久 outbox。

### 客户端恢复与布局

- IndexedDB stores：`drafts`、`pending_operations`、`pane_layouts`、`read_positions`；键包含 origin、authenticated account、typed session ref。草稿上限每账号 100 条／总 2 MiB，超限先提示，不能丢弃未确认操作。
- pending_operation 只保存冻结原操作及恢复身份；普通 POST 不在页面恢复时自动重放。任务、queue、批注等各自使用原协议的 token。
- 窗格首版最多 4 个，每窗独立 draft、scroll、reader 和 focus；关闭窗格不停止任务。移动端只显示一个活动窗格，其余保留布局引用。
- 活跃窗格可读增量；后台窗格仅接摘要唤醒或降低读取频率。每窗最多保留 500 条可见事件，历史按原 cursor 继续加载；不能为每个窗格扫描全部历史。
- 离线缓存不是跨设备同步。换设备重新从服务端加载摘要、队列和待办，默认不跨设备上传草稿正文。

### 文件与验收

新增 `hub/application/workbench_service.py`、`hub/domain/workbench.py`、`hub/infrastructure/workbench_repository.py`、`hub/http/workbench_routes.py`；前端新增 `views/workbench/` 下的 typed refs、draft store、panes、inbox 模块。修改 `conversation-target.js`、`sessions.js`、shell navigation、API parser 与 composition。UI 实施时先按 awesome-ui-kit 查询并复用现有 chat/pane/timeline 组件。

W 验收：两类会话各一条、四窗独立输入、刷新／切页／断网恢复、账号切换清缓存、失权不泄露正文、390px 键盘与读屏、四窗连续流 10 分钟内存有界。5000 条目录 fixture 下首屏仅取 50 条；单操作不触发全目录重读。新增测试文件 `tests/test_workbench_service.py`、`tests/test_workbench_frontend.py`，浏览器 fixture `tests/fixtures/frontend/workbench_browser.cjs`。

## N：原生持续协议与运行中干预

### 引擎接入顺序与合同

优先 Codex app-server；Claude 双向流和 Pi RPC 分别在独立工作包验收。Agy 复用现有 ACP，不再建平行身份系统。每个运行时根据真实协商、当前 worker 与实际版本投影能力，不能把一个引擎支持推广到所有 family。

拟新增 `fleet_core/runtime_input.py` 定义 `RuntimeInputCapability`、`SteeringOutcome` 和有界命令 payload。节点 runtime adapter 的逻辑接口：

```python
from dataclasses import dataclass
from typing import Literal, Protocol

@dataclass(frozen=True)
class SteeringOutcome:
    request_id: str
    state: Literal['accepted', 'rejected', 'unknown']
    reason_code: str

class LiveInputAdapter(Protocol):
    def capabilities(self, session_id: str) -> frozenset[str]: ...
    def steer(self, session_id: str, turn_handle: str,
              request_id: str, text: str) -> SteeringOutcome: ...
```

此处是接口定义，turn_handle 仅节点内部使用。Hub 对外保存 opaque runtime generation，节点将签名请求绑定到该 generation 与确切活跃回合。worker 重启、原生 turn 变化、writer 被其他应用占用均拒绝旧请求。

拟新增 `POST /api/sessions/<id>/steering`：`{client_token,text,expected_runtime_generation}`。通过新增固定 signed action，禁止客户端提供任意 RPC method 或 native turn ID。返回原 command 身份；节点回复 accepted/rejected/unknown。steer 的 accepted 只证明本轮接收，不代表任务成功。

### queue 与 steer 的互斥

用户显式选择“下一轮”或“补充当前轮”。steer 请求如果明确未被原生引擎接收，可向用户提供“改为排队”的动作；这是一次新的显式请求，并关联原拒绝。结果 unknown 时仅核对原 request，不能自动 fallback 到 queue。原生重连时也不能将未确认 steer 当作普通用户消息重放。

停止流程必须有 fence；原生子任务可能晚于前台回复结束，只有 adapter 证明 writer 释放才能处理下一条。列出／停止子任务时返回 node-scoped opaque task handles，不能以进程名或猜测 PID 操作。

### 文件与验收

新增 `tools/providers/codex_app_server.py`、`tools/providers/runtime_input.py`；修改 `tools/supervisor/native_resume.py`、`tools/supervisor/control_client.py`、`fleet_core/control.py`、session 能力投影和交互界面。Claude／Pi adapter 各自独立文件，尽量复用 transport，不把所有状态堆入一个大 adapter。

测试包括本地协议进程：响应重排、回合替换、断开前后接受、原生错误、writer lock、stop 未确认、进程树结束、权限撤销、错误账号、启动版本不支持。新增 `tests/test_runtime_input_contract.py`、`tests/test_codex_app_server_runtime.py`。真实引擎验收逐 family 记录版本、OS、request、同 native session、唯一可见补充、原回执及结束证据，fixture 不替代。

## R：不可变结果审查与批注回送

### 数据与接口

保留当前 command-bound before/after 工作区结果和 collection_state。文件视图读取不可变结果，不读取当前节点磁盘来补造旧行。binary、truncated、redacted、重叠／损坏 hunk 无可信坐标时只读。

拟新增 ReviewComment：`comment_id, owner_id, session_id, command_id, result_digest, file_key, side, start_line, end_line, hunk_digest, quoted_text_digest, body, revision, state, delivery_item_id?`。正文 1–2000 字、最多 50 条未发批注；行范围最多 50 行，必须位于保存的可信 hunk。file_key 由后端从结果解析生成，拒绝客户端文件系统路径。

| 接口 | 输入与结果 |
|---|---|
| `GET /api/sessions/<sid>/results/<cid>/files` | 返回 bounded 文件／hunk 元数据及可信行号，遵循现有 patch 100 KiB 边界 |
| `POST .../results/<cid>/comments` | client_token + result_digest + file_key + side/line range + body；服务端复验坐标 |
| `POST .../results/<cid>/comments/deliver` | client_token + comment_ids/revisions；冻结一条 queue item，返回其 ID |

comment 与 queue 共用 Supervisor DB 中的专属表，以同库事务保存“这些 revision 已回送到此 item”。没有 queue capability 时仅保留批注，不隐式启动新任务。批注后来修改形成新 revision，不悄悄改变已发文本。目标会话不可用时要求用户明确选择 handoff，新会话保留来源。

### 验收

新增 `hub/domain/review_comments.py`、`hub/application/review_comment_service.py`、对应 repository/routes；前端新增 `views/agent-chat/result-review.js`，复用原 `turn-results.js`。测试文件 `tests/test_review_comments.py`、`tests/test_result_review_frontend.py`。

覆盖文件后续被改／删除仍可审查旧版本、重复回送只有一个 queue item、回送事务崩溃、过期 revision、路径伪造、二进制／截断、无换行／重命名／删除文件、XSS 文本及手机只读。接受按钮仍调用原 Workflow 接受合同，批注清零不等于接受。

## C：现有线性 Workflow 的协作产品化

首批三个模板：`实现→独立审查→固定测试→人工接受`、`调查→方案→人工确认`、`实现→固定测试→人工接受`。模板登记生成不可变 definition snapshot，继续遵守 schema 1 的最多 8 步线性限制，不把用户自然语言直接变为任意命令。

每步展示执行者／节点、输入产物及版本、原会话引用、运行与等待原因、结果、校验、接受状态。执行层失败、证据缺失、等待人工是不同状态；取消、重试、失效和 reconcile 均调用原 Workflow API。审查输入固定具体代码 revision，不能默认读取实现 Agent 后来改过的当前目录。

入口从主助手 inspector 提升为可发现的协作工作台；原 inspector 和原深链继续可用。复用 `frontend/assets/views/assistant/workflow.js` 的用例，抽出公共 service/model，而不是复制一套 workflow state。首版独立页面路径采用现有 shell 路由机制登记并测试直接刷新。

验收复用 `tests/test_workflow_http.py`、`tests/test_workflow_coordinator.py`，新增 `tests/test_collaboration_workbench.py` 和对应 browser fixture；必须演示输入版本变更导致校验失效、原命令 unknown 保持等待、刷新后保持步骤证据、无接受权限按钮隐藏且后端拒绝。

## D：Workflow schema 2 的并行分发与汇合

### v2 定义

新 `schema_version:2`，schema 1 parser 与语义原样保留。首版 v2 最多 32 节点、每节点最多 8 个直接依赖、流程并发上限 4、单节点入边不得重复；只支持静态 DAG，不支持动态子图或无界循环。

```json
{
  "schema_version": 2,
  "template_id": "review-fan",
  "revision": 1,
  "max_parallel": 2,
  "failure_policy": "fail_fast",
  "steps": [
    {"step_key":"code","requires":[],"contract_ref":"registered-code-contract-r1"},
    {"step_key":"review-a","requires":["code"],"contract_ref":"registered-review-a-r1"},
    {"step_key":"review-b","requires":["code"],"contract_ref":"registered-review-b-r1"},
    {"step_key":"join","requires":["review-a","review-b"],"contract_ref":"registered-join-r1"}
  ]
}
```

这是**登记输入示例**，`contract_ref` 只可引用本地已登记合同；准入时必须展开完整 contract 并冻结快照，执行期间不得实时查可变模板。验证 ID／revision、无环、依赖存在、输入产物类型、owner/workspace、总预算与可执行能力。join 首版只支持全部依赖成功且所需产物已发布；任一失败不执行 join。

### 协调与隔离

- 将单 `eligible_step` 投影升级为有界 ready set；每个 step 有独立 generation、claim、deadline、target、command/outbox 和输出引用。
- 整个 Workflow 预算先预留，再按 step 子预留，包含失败与 unknown 占用；并发不放大预算上限。
- 多分支禁止直接写同一工作树；使用独立 worktree／sandbox 或显式串行 writer lease。review/test 默认只读同一个固定 artifact/revision。
- 失败政策首版固定 fail_fast：停止未发节点，向可取消的其他 active 分支发取消，不能把请求取消记作已取消；unknown 分支保留阻塞与 reconcile。
- 重试 step 创建新 generation，递归失效所有下游输出、校验与接受；旧结果保留历史，不能再满足新 generation 的依赖。
- Coordinator worker claim 失效不等于节点执行失效；恢复读取原 command 并核对，不能因换协调器而重发。

### 文件与验收

修改 `fleet_core/workflow/contract.py`、workflow projection/schema/repository/coordinator 与原 Workflow 前端；新增 `fleet_core/workflow/dag.py` 和 DAG 专项测试。至少测试 diamond、循环、缺依赖、32/33 节点、预算竞争、并发 claim、两个分支同时完成、失败取消竞态、join 前后崩溃、重试失效、schema1 同库恢复。没有这些证据，不开放 fan UI。

## G：受控 Agent 委派与统一 trace

Hub 继续是权限与投递中枢。拟新增 grant 以 `owner + source_agent_ref + target_agent_ref + workspace_scope + allowed_operation + revision + expires_at` 定义有向边；引用来自可信 profile/注册实体，不允许模型自报 source identity。网络成员、同 owner 或可读会话不自动构成 grant。

委派操作 `POST /api/agent-delegations` 采用固定 tool schema：`client_token, source_ref, target_ref, parent_task_ref, instruction, artifact_refs, max_budget`。source 从 authenticated tool execution context 复验；target 固定到允许节点／工作区；第一次创建冻结 grant revision 与有效预算，派发前仍复验撤销。

首版深度最多 3，总子任务最多 16，同 trace 循环路径拒绝；子预算从父预算原子预留，父取消向可取消子任务传播。回复仅允许回原 parent 的专用 reply 操作，不能由此取得目标反向委派权限。文件通过原 Artifact 通道，保留 SHA、来源与 owner/workspace；不直接发送任意本机路径。

trace 统一关系为 `trace_id, parent_ref, operation_ref, session_ref, command_id, artifact_refs`，各对象原状态独立；trace 只做有权限的聚合，不是新执行权威。原请求响应丢失只查原 token；远程执行 unknown 不自动换节点重发。

新增 `fleet_core/delegation.py`、Hub delegation domain/service/repository/routes；修改 `agent_session_service.py` 的显式工具登记。测试含定向／反向权限、撤销竞态、预算回收、循环／深度、文件越权、父取消、响应丢失和跨节点恢复。委派到 native session 时必须经过 Q/N 的现有输入通道，不能绕开执行槽。

## S：原生引擎健康、账号额度与可解释选机

节点上报新增版本化观测 `engine_account_health_v1`，内容限 `family, account_ref, observed_at, boot_id, auth_state, health_state, quota_state, reset_at?, active_slots, capacity`。quota 为 `ok|warning|blocked|unknown`；unknown 不能伪装无限额度。上报不包含 token、邮箱、原始账单或任意探测 URL；读取额度不得偷偷发起模型回合或 OAuth。

路由先用现有 owner/workspace/template/residency/capability/freshness 过滤，再验证明确账号 ready、容量、quota。自动模式拒绝 blocked；unknown 默认不自动选择，显式人工选择可在告知未知后按原准入执行。账号可用性不改变会话原账号绑定。

合格候选使用确定性排序：`policy_priority` 升序、quota ok 优于 warning、`held_slots/capacity` 升序、freshness 新优于旧、node_id 稳定兜底。首版不引入难以解释的 CPU/延迟综合分数。每个候选返回受限 reason code；不同 owner 节点不泄露 ID。

选择只是提案，持久层必须同时复验观测 revision、策略与原子 reserve；容量抢占失败重新选候选，但一旦 command 已派发就不进入换机逻辑。quota reset 到点后等待新鲜观测，不能仅凭本地时钟判定可用。

修改 capability router、节点 capability 观测合同与注册服务；新增 `fleet_core/engine_health.py`、健康观测测试。覆盖 auth 过期、quota unknown/blocked、boot 变化、过期 reset、并发 reserve、私有候选隐藏和旧节点缺字段。先提供只读解释页，再开自动选机 gate。

## O：持久通知与移动恢复

先以 W 的 inbox 作为统一业务事件源，首批通知限权限提问、执行失败、unknown、等待接受。每一条源状态变更与 notification outbox 在其权威存储同事务写入；跨库事件通过 durable cursor 幂等投影，不能声称多个 SQLite 文件天然原子。

通知唯一键 `(owner, device, source_event_id, notice_class)`。worker 在每次发送前复验当前读取权限、源对象是否已解决、已读位置、mute、通知偏好、quiet hours、设备撤销和 binding revision。默认只显示通用摘要，正文预览由用户主动启用；敏感审批不带可执行答案链接。

首版 Web Push，每次最多 32 条，指数退避最多 8 次、事件最多存活 24 小时。provider 返回 gone 时只撤销同 binding revision，避免旧失败覆盖新订阅。推送传输不能保证外部系统 exactly-once；payload 带稳定通知 ID 供客户端去重，重复通知绝不重复执行业务动作。

点击通知后先登录／验权，再取原对象最新状态；不能在 GET 或通知点击中自动批准、重试或接受。移动端先优化网页缓存、草稿与导航；原生壳是独立平台包，不作为 Web Push 的前置条件。

新增 notification repository/service/worker/routes 与前端 subscription/inbox 模块；部署前单独配置 provider 凭据。测试 quiet/mute/read、失权、撤销竞态、超时／gone、重复事件、源对象清理、旧订阅失败、新设备和断网恢复。真实手机后台到达需单独记录 OS、浏览器与系统限制。

## 所有工作包的交付证据

每包至少交付：版本化合同、准确 file map、故障测试、默认关闭 gate、旧版本行为回归、1440/390 涉及界面的浏览器证据、指标和运维回滚说明。具体实施计划在开工该包时以当时主分支为基线细化；本文件已冻结产品语义和边界，不能用“未来再定”绕开本包完成条件。

实施顺序、追踪 ID 和验收表见 [交付路线](delivery.md)。
