# Agent 工作台后续子系统规格

> 开发设计及实现边界 · 维护于 2026-12-05。功能分支的已提交切片、待评审工作树及后续规格分别标记。所有新 gate 默认关闭，未生产部署。P0 合同见 [消息队列](prompt-queue.md)，精确提交及验证范围见 [交付登记](delivery.md#交付登记表) 与 [分包审计](references.md#2026-12-05-qwo-audit)。入口：[文档索引](README.md)。

> **当前开发状态：** 2026-12-06、HEAD `52220824`，跨模块生命周期集成中。可信派发、Node 执行、认证回执与 coordinator 正向 terminal handoff 已获 L2 证据；stale-claim、artifact retry/replay、registration/store/observation 与失败测试路径均已通过，完整 8 文件核心回归为 **158 passed in 368.99s**，AF-3 settlement/control/receipt/authenticated-Node 五文件复验为 **109 passed in 266.27s**，lifecycle 选择为 **7 passed**。真实 Linux、N/G 与 L3/L4 未闭合，未发布；以 [总控阶段总结](references.md#2026-12-06-root-stage-summary) 为准。下方历史描述不替代当前验收。

## 通用开发约束

各工作包独立 gate、独立验收，不以其余工作包是否上线为前提。现有 actor、owner/workspace、operator/admin 边界不变。公开 DTO 使用不透明引用；新增命令 action 只在 `fleet_core` 定义 wire 合同，Hub 不 import `tools`。

下面的文件名中“新增”是相对研究基线的计划位置；已经 checkpoint 的准确路径以对应实施计划和实现提交为准。未实施包开工前检查最新主分支，变更接点时同步本文件和验收矩阵，不维护两份互相矛盾的规格。

跨包架构研究见 [TaroBird 对照与开发路线](tarobird-comparison.md)。该文档映射现有 authority 与后续缺口；它不授予 adapter、relay 或 Agent Bus 任何新增执行权限，不改变本文件的独立 gate 和支持范围。

## W：通用会话工作台、草稿与收件箱

### 产品合同

目标会话引用为 `{kind:'platform'|'native'|'muse', id:string}`；W1/W4 最初仅接受 platform/native。W5 Muse source 已在当前功能分支完成 M1–M6 本地集成，仍由独立 default-off gate 控制。服务端根据 kind 映射到原服务，不能由浏览器拼 native 路径。通用卡片包含显示名、项目引用、Agent family、节点显示名、最近活动、能力、等待原因和深链。没有某项事实时显示未知，不能从 Agent 名字推导模型或权限。

W2 后端 `a6a9449` 已实现 `AgentProfile`、registered target adapter、native-only task launch、不变 snapshot 和持久回执；精确字段与 file map 见 [W2 实施计划](../../superpowers/plans/2026-12-02-agent-profiles.md)。Profile 是启动偏好，不是会话、账号、项目授权的副本；每次新 launch 复验真实目标、安装证据和精确 AGY account revision，先持 provider fence 再进入 task DB 事务。profile/task/snapshot/launch receipt 同库提交，不能宣称与 provider DB 跨库原子。model override 保持 unsupported。W2 前端已 checkpoint 于 `454954b`。

W1/W2/W3 已 checkpoint 的主要接口（下表不表示对应 UI 已完成）：

| 接口 | 合同 |
|---|---|
| `GET /api/workbench/sessions?kind=&limit=50&cursor=` | 按当前权限聚合摘要；limit 1–100；opaque 稳定分页，失权引用不返回 |
| `GET/POST /api/workbench/agent-profiles` | 当前 actor 的配置；严格引用目录，无任意路径和命令 |
| `POST /api/workbench/agent-profiles/<id>/mutations` | request_id + expected_revision；修改／启停，幂等与 CAS |
| `GET /api/workbench/inbox?limit=50&cursor=` | 授权提问、失败、unknown、等待接受；不复制源状态机 |
| `POST /api/workbench/inbox/<id>/read` | 只标阅读；不能回答授权、接受交付或解除 unknown |
| `GET /api/workbench/inbox/<opaque-id>/open` | 重新检查当前 source 授权后只返回同源站内深链；不触发业务动作 |

W3 后端 `efbbb72` 已实现持久 inbox、四源 metadata observer、显式迁移和独立默认关闭路由；前端与 shell 接线已 checkpoint 于 `454954b`，通过总控 fresh 集成回归。历史 authority 回归与迁移证据见 [实现证据](references.md#实现阶段证据与限制2026-12-02)。内部 occurrence 唯一键为 `(owner_id, source_kind, source_id, occurrence_revision, notice_class)`；`source_revision` 单独记录最近读取的权威版本，用于打开、核验和解决证据，不作为 occurrence 身份。无可信 occurrence revision 时 adapter 返回 `partial`/`unavailable`，不能用 `updated_at`、缺失值或当前页没有该行代替。

各 source 的 inbox observer 只读 bounded metadata，resolution evidence 由原 source writer 在原有事务内记录，不由 inbox 跨库写 source。Native interaction 使用 `(session_id, request_id, sequence)`，仅真实已存 `interaction_response` 或有序 session-close expiry 可解决；命令入队后 `interaction_requests.status='answered'` 不证明引擎已回答。Native session failed/unknown 增加 `state_entry_sequence`，只在可信 accepted state 改变时推进，必须绑定同一 `attempt_id`；同状态重复观测不能生成新 occurrence，默认 unknown 或 sequence 0 不生成通知。Platform run 使用同 attempt 的事务性 `state_transition_sequence` 区分重复等待/失败/unknown；不能用 `updated_at` 或 `MAX(run_events.sequence)` 推算，缺少序号的旧行保守报告 partial。Queue unknown 从只读 metadata observer 查询，身份绑定原 `item_id + command_id + attempt_id + target_digest + event_id`；禁止用会 expire/purge/decrypt 的 queue `snapshot()`。Workflow failure/unknown 绑定当前 step generation 与状态进入时的 `state_entry_event_sequence`；waiting acceptance 以 `delivery_digest` 作为 occurrence、workflow revision 作为 source revision，并复用 acceptance 当前使用的纯 delivery digest/projection helper。

内部持久状态仅记录必要的 source 定位元数据、固定 summary code、source/occurrence revisions、证据摘要、read/resolved 时间与 bounded source status；不复制问题正文、队列正文、命令 payload/token、路径、cookie、workflow definition、transcript/event body。公开 DTO 省略 owner/source 数据库键，source ref 和 revisions 是 actor/purpose 绑定的 opaque 值，不包含拼接的 command/request 身份。源失败、超时、撤权、删行、partial scan 或跨 SQLite 不一致都不会 resolve 旧 item；失权 item 隐藏而不泄露摘要。已读与已解决严格分离；失败/unknown 只有原 authority 为同一 occurrence 给出显式、可核对 resolution evidence 后才解决。

Public cursor 与每个 source 的 durable scan cursor 分开。Public cursor opaque 且绑定 actor scope、source/filter digest、inbox domain schema version、不可变 inbox high-water 和 before cursor；分页仅冻结 occurrence 插入范围，不宣称跨库 source/read/resolution 原子快照。每源 observer 使用支持状态/owner/keyset 的索引与硬 LIMIT，每源最多 32 候选、整次最多 128，workflow 重算最多 8 个对象、每对象最多 8 current steps；不能以全表扫描后的 LIMIT 冒充有界读取。无全局变更 cursor 的 metadata 做可续接、有界 keyset sweep，完整扫完前仍报告 partial，下一轮重新核对。partial/unavailable 返回 warning，空页不是完整全局快照。标已读使用 owner + request-id digest 唯一 receipt，同 request/item 重放幂等，同 key 不同 item 冲突；GET/read/open 不执行 answer、accept、retry、cancel 或清 unknown。

W3 使用现有 `platform.db`，另建 `workbench_inbox_schema_meta(1,1,1)`，不占用或改变 global platform schema version；gate 默认关闭，migration 仅显式运行。普通启动即使 gate off 也验证已安装的完整 inbox schema，在 writer lock 后、任何 DDL 前二次验证；partial/future schema fail closed。Run 状态序号同在 platform store，使用独立 `platform_workbench_run_state_meta(1,1,1)`；两项 platform migration 前共用一份 pre-change platform DB + artifacts 备份，冻结 writer 后分别在各自事务迁移和验证。Native interaction/state entry 元数据属 session DB，使用 `session_workbench_inbox_meta(1,1,1)` 并单独备份、迁移。Queue 只有经 EXPLAIN 证明需要新索引时才改 supervisor command DB，并用 `supervisor_workbench_inbox_meta(1,1,1)` 独立备份和迁移。每个 store 独立 marker、事务和恢复点；一个 store 迁移失败不声称跨库回滚或原子。普通启动需验证每个已安装 marker，即使 inbox gate off；缺失的可选 schema 允许，partial/future fail closed。W3 source projection 是有界轮询投影；持久 outbox 与跨设备送达属于 O。

普通账号只精确放行 workbench inbox page/read/open 三个 endpoint，且只能看到经当前 owner 检查的平台 occurrence；不得把整个 `workbench` blueprint 加入普通用户 allowlist。每次 page、mark-read、open 都重新验证 active actor 和 source 权限；native、queue、workflow 沿用现有 admin/operator/session/account/workflow 边界，拒权时不返回缓存摘要。Inbox ref 是按 actor 与 source kind 绑定的 opaque ref；open 只回到原 source，原服务仍重新授权。

W3 前端接线已 checkpoint 于 `454954b`：既有 `GET /api/workbench/capabilities` 新增可选严格 bool `inbox_enabled`，值来自实际装配的 `workbench_inbox` service，响应 `no-store`；旧 Hub 缺少该字段时按关闭处理。只有 W1 fresh capability 成功且此值为 true 时启用 inbox UI；发现失败立即关闭，route resume 先关闭再重新发现。站内定位仅接受 canonical `/workbench?inbox=wbi_<32lowerhex>`，重复／多余参数、fragment 和非 canonical encoding 均拒绝。公开 DTO parser 位于 `frontend/assets/api/workbench-inbox-contracts.js`，`inbox.js` re-export 保持原模块接口；client 是唯一 HTTP boundary 并严格解析响应。此 UI 只列待办、标已读和打开原 source，不执行原业务动作。fresh frontend integration 为 236 passed、2 subtests、0 failed；独立 inbox shell union 为 47 passed，两个 viewport 各 27 requests／1 read POST／1 open GET／0 errors，gate-off 各 0 inbox requests。

### 客户端恢复与布局

W4a scoped journal 已提交于 `04aa071`；W4c 原权威只读回执后端已 checkpoint 于 `1a63a27`。W4b 四窗格、W4c 客户端适配与 Workflow 深链已 checkpoint 于 `454954b`；总控 fresh frontend integration 为 236 passed、2 subtests、0 failed，readonly authority 为 13 passed。丢响应恢复通过 `/api/workbench/sessions/<opaque-ref>/receipt?kind=&protocol=&token_digest=` 核对原操作的 source-owned proof，支持 platform turn、native message、queue submission、queue mutation 四个独立协议；URL 不含原 token／正文／raw source ID。客户端独立生成 digest 并严格检查 ref/kind/protocol/token/proof，rich platform payload 或缺稳定账号的 mutation 不能得到 text-only proof 确认。账号／handle 改变时迟到 proof 无效；恢复仅 GET，不重发业务 POST。1440/390px 丢响应和 fake-clock 十分钟窗格证据见 [实现证据](references.md#实现阶段证据与限制2026-12-02)。

- IndexedDB stores：`drafts`、`pending_operations`、`pane_layouts`、`read_positions`；键包含 origin、authenticated account、typed session ref。草稿上限每账号 100 条／总 2 MiB，超限先提示，不能丢弃未确认操作。
- pending_operation 只保存冻结原操作及恢复身份；普通 POST 不在页面恢复时自动重放。任务、queue、批注等各自使用原协议的 token。
- 窗格首版最多 4 个，每窗独立 draft、scroll、reader 和 focus；关闭窗格不停止任务。移动端只显示一个活动窗格，其余保留布局引用。
- 活跃窗格可读增量；后台窗格仅接摘要唤醒或降低读取频率。每窗最多保留 500 条可见事件，历史按原 cursor 继续加载；不能为每个窗格扫描全部历史。
- 离线缓存不是跨设备同步。换设备重新从服务端加载摘要、队列和待办，默认不跨设备上传草稿正文。

### 文件与验收

W5 的详细合同见 [Workbench Muse](../../superpowers/plans/2026-12-02-workbench-muse.md)：现有 Muse list 没有已证实的上游分页、generic ref 不含 account/revision、status/audit 与 account lease 会写私有数据库。因此实现使用显式有界 refresh／持续 `partial` 的 catalog、server-only 不变 binding、平台与私有 Muse 各自的独立迁移／备份，以及不调用 audit／maintenance／lease 的严格只读 receipt GET。当前分支已集成 source/service/receipt/four-pane/composition/security/release wiring，gate 和生产验收仍关闭；fresh W5 core `319 passed`、frontend/Chrome/compatibility `251 passed, 2 subtests passed`、1440/390px production-composition Chrome fixture 的证据见 [交付登记](delivery.md#交付登记表) 与 [实现证据](references.md#实现阶段证据与限制2026-12-02)。这些本地 fixture 不表示真实 Muse 账号、模型或生产已验收。

新增 `hub/application/workbench_service.py`、`hub/domain/workbench.py`、`hub/infrastructure/workbench_repository.py`、`hub/http/workbench_routes.py`；前端新增 `views/workbench/` 下的 typed refs、draft store、panes、inbox 模块。修改 `conversation-target.js`、`sessions.js`、shell navigation、API parser 与 composition。UI 实施时先按 awesome-ui-kit 查询并复用现有 chat/pane/timeline 组件。

W 验收：两类会话各一条、四窗独立输入、刷新／切页／断网恢复、账号切换清缓存、失权不泄露正文、390px 键盘与读屏、四窗连续流 10 分钟内存有界。5000 条目录 fixture 下首屏仅取 50 条；单操作不触发全目录重读。新增测试文件 `tests/test_workbench_service.py`、`tests/test_workbench_frontend.py`，浏览器 fixture `tests/fixtures/frontend/workbench_browser.cjs`。

## N：原生持续协议与运行中干预

### 引擎接入顺序与合同

优先 Codex app-server；Claude 双向流和 Pi RPC 分别在独立工作包验收。Agy 复用现有 ACP，不再建平行身份系统。每个运行时根据真实协商、当前 worker 与实际版本投影能力，不能把一个引擎支持推广到所有 family。

N1 `7f889b5`、N2 `00f2eb1` / `aa72757` 已实现合同、mailbox、generation、lane 与 Supervisor shared writer seam；N3 `5ebafde` / `fbbab82` / `c7b7ca9` / `3b94423` / `a44ed8d` 已实现 codec、owned attachment、bootstrap helper、capture mapper 和原 RPC pipe lease。N4 `fc94379`、N5 `525e33f`、N6 `15f0bfa` 均保持显式 unsupported。N7/N8 核心集成 `31eba45` 包括 original authority、同库 outbox/lane、arrival-order proof、2 秒 permit、严格 HTTP 和原 owner node handler；当前分支已安装 Codex-only、caller-owned、read-only binding adapter，并在原 outbox writer 内复验完整 binding，但生产 original launch/account source、launcher、真实 family/OS 与 L3 证据仍缺。节点 observation/proof publisher、显式 rejected→queue 与 N9 前端已有本地切片；公开 live input 仍 unsupported。所有 gates 默认关闭，真实 family/OS 与 N10 发布边界见 [验收记录](native-control-acceptance.md) 和 [原生控制计划](../../superpowers/plans/2026-12-02-native-control.md)。节点 runtime adapter 的目标逻辑接口：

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

N2 的 `RuntimeBindingRegistry`、`SessionInputLane`、`RuntimeInputMailbox` 与现有 `Supervisor` control lock 都绑定到当前 Python `ProcessIdentity`，只允许由同一进程内的 owner host 调用。Codex app-server 是该 owner host 启动的 stdio 子进程；N3 worker/adapter 本身须留在 Supervisor 进程内，保管 registry/lane/mailbox 并串行化 `process_pending`，子进程只处理原生协议。禁止把这些 owner-bound 对象直接传给另一个 Fleet Python worker。若未来需要将 owner host 隔离到单独进程，必须另行设计经过认证的 IPC 与 Supervisor owner proxy，并单独验证租约、重启与取消边界；当前 N3 不实现该跨进程架构。

拟新增 `POST /api/sessions/<id>/steering`：`{client_token,text,expected_runtime_generation}`。通过新增固定 signed action，禁止客户端提供任意 RPC method 或 native turn ID。返回原 command 身份；节点回复 accepted/rejected/unknown。steer 的 accepted 只证明本轮接收，不代表任务成功。

### queue 与 steer 的互斥

用户显式选择“下一轮”或“补充当前轮”。steer 请求如果明确未被原生引擎接收，可向用户提供“改为排队”的动作；这是一次新的显式请求，并关联原拒绝。结果 unknown 时仅核对原 request，不能自动 fallback 到 queue。原生重连时也不能将未确认 steer 当作普通用户消息重放。

停止流程必须有 fence；原生子任务可能晚于前台回复结束，只有 adapter 证明 writer 释放才能处理下一条。列出／停止子任务时返回 node-scoped opaque task handles，不能以进程名或猜测 PID 操作。

### 文件与验收

新增 `tools/providers/codex_app_server.py`、`tools/providers/runtime_input.py`；修改 `tools/supervisor/native_resume.py`、`tools/supervisor/control_client.py`、`fleet_core/control.py`、session 能力投影和交互界面。Claude／Pi adapter 各自独立文件，尽量复用 transport，不把所有状态堆入一个大 adapter。

测试包括本地协议进程：响应重排、回合替换、断开前后接受、原生错误、writer lock、stop 未确认、进程树结束、权限撤销、错误账号、启动版本不支持。新增 `tests/test_runtime_input_contract.py`、`tests/test_codex_app_server_runtime.py`。真实引擎验收逐 family 记录版本、OS、request、同 native session、唯一可见补充、原回执及结束证据，fixture 不替代。

## R：不可变结果审查与批注回送

实施入口：[R1–R3 计划](../../superpowers/plans/2026-12-02-result-review.md)。R1/R2/R3 的 parser、存储、HTTP、装配与 UI 已有本地 L1/L2 checkpoint；生产模型结果与发布仍未验收。

### 数据与接口

保留当前 command-bound before/after 工作区结果和 collection_state。文件视图读取不可变结果，不读取当前节点磁盘来补造旧行。binary、truncated、redacted、重叠／损坏 hunk 无可信坐标时只读。

R1 已 checkpoint `fa74be4` + `9f905d3`，R2 与 R3 HTTP/装配已 checkpoint `b1ad2e6`，R3 UI 与前端审查已 checkpoint。parser 只读保存的结果，不访问工作区/Git；完整结果、file/hunk/side/range/quote 均参与对应 digest。实现的 ReviewComment：`comment_id, owner_id, session_id, command_id, result_digest, file_key, side, start_line, end_line, hunk_digest, quoted_text_digest, body, revision, state, delivery_item_id?`。正文 1–2000 字、最多 50 条未发批注；行范围最多 50 行，必须位于保存的可信 hunk。file_key 由后端从结果解析生成，拒绝客户端文件系统路径。

| 接口 | 输入与结果 |
|---|---|
| `GET /api/sessions/<sid>/results/<cid>/files` | 返回 bounded 文件／hunk 元数据及可信行号，遵循现有 patch 100 KiB 边界 |
| `POST .../results/<cid>/comments` | client_token + result_digest + file_key + side/line range + body；服务端复验坐标 |
| `POST .../results/<cid>/comments/deliver` | client_token + comment_ids/revisions；冻结一条 queue item，返回其 ID |

comment 与 queue 共用 Supervisor DB 中的独立 `review_comment_schema=1` 专属表，以同库事务保存“这些 revision 已回送到此 item”。没有 queue capability 时仅保留批注，不隐式启动新任务。批注后来修改形成新 revision，不悄悄改变已发文本。目标会话不可用时要求用户明确选择 handoff，新会话保留来源。

### 验收

新增 `hub/domain/review_comments.py`、`hub/application/review_comment_service.py`、对应 repository/routes；前端新增 `views/agent-chat/result-review.js`，复用原 `turn-results.js`。测试文件 `tests/test_review_comments.py`、`tests/test_result_review_frontend.py`。

覆盖文件后续被改／删除仍可审查旧版本、重复回送只有一个 queue item、回送事务崩溃、过期 revision、路径伪造、二进制／截断、无换行／重命名／删除文件、XSS 文本及手机只读。接受按钮仍调用原 Workflow 接受合同，批注清零不等于接受。

## C：现有线性 Workflow 的协作产品化

当前实现为 C1 facade、C2 原 Run／Task 交付、C3 HTTP／界面和 `6fd3883` 可信 root 注册。注册只能来自显式 Python composition，固定模板、原 executor 和目标在原 catalog 构造前展开；不接受请求中的任意命令或 executor。实际模型质量、真实 sandbox 与生产验收另列，见 [C 计划](../../superpowers/plans/2026-12-02-collaboration-workbench.md)。

首批三个模板：`实现→独立审查→固定测试→人工接受`、`调查→方案→人工确认`、`实现→固定测试→人工接受`。模板登记生成不可变 definition snapshot，继续遵守 schema 1 的最多 8 步线性限制，不把用户自然语言直接变为任意命令。

每步展示执行者／节点、输入产物及版本、原会话引用、运行与等待原因、结果、校验、接受状态。执行层失败、证据缺失、等待人工是不同状态；取消、重试、失效和 reconcile 均调用原 Workflow API。审查输入固定具体代码 revision，不能默认读取实现 Agent 后来改过的当前目录。

入口从主助手 inspector 提升为可发现的协作工作台；原 inspector 和原深链继续可用。复用 `frontend/assets/views/assistant/workflow.js` 的用例，抽出公共 service/model，而不是复制一套 workflow state。首版独立页面路径采用现有 shell 路由机制登记并测试直接刷新。

验收复用 `tests/test_workflow_http.py`、`tests/test_workflow_coordinator.py`，新增 `tests/test_collaboration_workbench.py` 和对应 browser fixture；必须演示输入版本变更导致校验失效、原命令 unknown 保持等待、刷新后保持步骤证据、无接受权限按钮隐藏且后端拒绝。

## D：Workflow schema 2 的并行分发与汇合

D1、D2a 与 D3a 已实现 exact schema2 合同、显式完整备份迁移、纯 ready／active 投影与 typed producer pins。D2b `6b2c9c0` 新增原 repository 内可重放的持久建图和 reader-18 路由隔离；迁移与创建均须显式开启，旧 v1 coordinator 不会领取 v2。后续 `134ac36` 在写库前复用精确 canonical definition 重验，拒绝 bool／float／字符串 subclass 及缺失 frozen slot；不把普通 dataclass 相等视为有效合同。`ef7f11dd` 进一步拒绝 compact snapshot 中大小写 output 前缀别名，不受 SQLite `case_sensitive_like` 设置影响。

D2c1 `3d82b84` 仅实现纯物理根／完整祖先身份、精确目标绑定及保守比较。逻辑别名不能制造不同物理根；跨 host／namespace、重叠和变化祖先保持不确定或拒绝。成功比较不证明 live confinement、hardlink／Git metadata 独立或可执行 backend。D2c2 `382f1769` 已按 [隔离注册计划](../../superpowers/plans/2026-12-03-dag-isolation-registry.md) 交付内部持久观测注册、reader-19 精确迁移与备份闭包；同原事务最多32项查询只读一个 fresh SchemaCatalog，历史 canonical 记录可在目录不存在或当前 catalog 改变时离线恢复。迁移／注册默认关闭，没有生产可信注册 caller、live probe 或物理执行许可。

[D2d1 执行事实](../../superpowers/plans/2026-12-03-dag-execution-facts.md) 已 checkpoint 于 `c76429a0`：仅从原事务有界读取当前事实和完整预算历史，并向原 D3a 提供纯适配；与命名空间修复联合九模块为 `670 passed in 11.22s`，不与此前644项交叉矩阵累计。后续 `d7be799c` 将 reader 显式扩展至完整 inspector 验证的 reader18/19，未来 marker 或缺失 schema 仍拒绝；兼容十模块679项通过，D2c2 独立21模块1073项通过，二者不累计。`ready_steps` 仍只是最多32个提案；code publication envelope 与 source bundle 保持各自身份，预读材料不授予 publication 或 input authority。原 writer 的并行准入、边／root/subbudget／workspace occupancy、当前 producer generation 复验、控制／失效传播、协调器和 UI 继续按 [D 计划](../../superpowers/plans/2026-12-02-workflow-dag.md) 实施。当前没有 DAG 执行入口，缺完整交付事实时 digest 为 null、delivery 为 unavailable。[D2d3 只读操作界面](../../superpowers/plans/2026-12-03-dag-readonly-operator.md) 已接入原 HTTP、完整32步图与严格浏览器 DTO；历史预算保留 unknown/null，大整数保持精度，code publication 只展示原发布 envelope 的 artifact 身份。D2e 控制／历史切片现已在独立 `dag_control_enabled=False` gate 后实现：schema 2 的 retry/invalidate 只影响选中节点及真实后代，保留 sibling 与历史 generation；它不授予 dispatch、admission、writer lease、provider execution 或 usage settlement。总控 Chrome／HTTP／原接收联合268项通过。Phase P P0/P1 准备链已在当前功能分支实现到原 Node receipt readiness（`ready`），包括历史代次冻结、reader20 迁移/备份合同及实际消费的历史 code publication/source-bundle 链；Root fresh P0/P1/D2e 矩阵与代码审查已完成，私有 gate 仍关闭。两阶段都不授权 DAG dispatch 或执行。

当前 fixed-test integration 的最新证据见 [总控阶段总结](references.md#2026-12-06-root-stage-summary)：8 文件核心回归 **158 passed**，AF-3 settlement/control/receipt/authenticated-Node 五文件 **109 passed**，lifecycle **7 passed**。旧的 provider/qualification/lineage 80/1 与正向 coordinator/settlement RED 选择保留在 dated history 中，不再作为当前状态；真实 Linux、physical-stop/no-start、多步 DAG、生产 provider 与 L3/L4 仍未验收。普通 native sibling 不应被 fixed-test recovery consumer 截获；root 继续保持 consumer 的注册与 binding 限制。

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

G1、G2a 与 G2b 已实现有向准入、原 Task 同库预算／trace／child 预留和原 runner lease 来源适配。来源由每次原凭据验证及同一 Task writer 中的当前租约推导，提交前再次复验；不由 DTO 或 owner 推导。安装 G 后单次原 poll 最多32个候选／昂贵 G fence，游标保证固定有限队列持续推进；并非全部 SQL 恒定工作量。

G2c `0034e37` 交付纯三维预算／用量／结算决策及原 `task_dispatch_allowed` 的固定拒绝护栏。真实生产实现目录为空；通过原授权和有限 held 检查也不能取得 G child 的 lease、轮换执行 attempt 或启动 provider。普通 Task 派发、已有 token、历史 held／released 证据继续保留。纯结算 receipt 不等于持久原子结算；未知用量不记为0，timeout／取消请求／进程退出不证明 provider 已停或零花费，见 [执行预算计划](../../superpowers/plans/2026-12-03-delegation-execution-budget.md)。

Q／G3a1 `244d228` 只修复原 N rejected fallback 的 exact permit、同 Task handle 的 metadata 读取及 source fence 直到原 Supervisor 事务关闭的寿命。重叠锁序仍为 S→T，普通 Q 不取得 Task source fence；它没有添加 native G association、公开工具、执行实现或第二调度器，见 [事务基础计划](../../superpowers/plans/2026-12-03-delegation-queue-foundation.md)。硬预算执行、持久用量证据／原子结算、profile 准入、公开工具和 native 投递继续实施。

G 的 Task D 父取消采用显式 whole-TaskDB 备份后的 v1→v2 升级，正常启动不安装或升级。原 Task 取消事务同时将当前可取消后代设为 `cancelled` 并记录原 owner／path／operation／actual attempt 的持久取消意图；读取17条以拒绝损坏的第17个链接，合法 trace 最多16个子任务。该意图是子任务整个生命周期的取消栅栏：直接 `retry` 返回 `changed=False`，不会复活旧 child，也不替换其冻结尝试；重新开展工作需要新的原始委派操作。普通 Task 和没有父取消意图的独立取消 child 保持原有重试。根任务自身可以重试，但不撤销旧后代取消、未知用量或 held reserve。

控制命令和子取消事件只在 Task 事务提交后处理，复用原 Supervisor 幂等 outbox；重复父取消即使 `changed=False` 也恢复未完成意图。控制回执、本地进程退出或取消命令已入队均不证明 provider 已终止、零花费或预算可释放。只有原 no-lease／no-result／no-descendant 证据才能按既有 receipt 释放未启动预留；历史已派发尝试继续 held。事件发布与意图确认之间的崩溃允许重复事件；当前分支新增 default-off、bounded/keyset 的后台恢复 worker，复用原 Task snapshot/CAS 和 Supervisor idempotency key。durable=false 的临时事件保持 pending；worker 不授予 provider termination、执行或结算权限。见 [Task D 证据与边界](../../superpowers/plans/2026-12-05-delegation-parent-cancel-fanout.md#delegated-parent-cancel-fanout-and-child-lifetime-fence) 与 [最新审计](references.md#2026-12-07-af-2af-4af-5-continuation)。

Hub 继续是权限与投递中枢。拟新增 grant 以 `owner + source_agent_ref + target_agent_ref + workspace_scope + allowed_operation + revision + expires_at` 定义有向边；引用来自可信 profile/注册实体，不允许模型自报 source identity。网络成员、同 owner 或可读会话不自动构成 grant。

委派操作 `POST /api/agent-delegations` 采用固定 tool schema：`client_token, source_ref, target_ref, parent_task_ref, instruction, artifact_refs, max_budget`。source 从 authenticated tool execution context 复验；target 固定到允许节点／工作区；第一次创建冻结 grant revision 与有效预算，派发前仍复验撤销。

首版深度最多 3，总子任务最多 16，同 trace 循环路径拒绝；子预算从父预算原子预留，父取消向可取消子任务传播。回复仅允许回原 parent 的专用 reply 操作，不能由此取得目标反向委派权限。文件通过原 Artifact 通道，保留 SHA、来源与 owner/workspace；不直接发送任意本机路径。

trace 统一关系为 `trace_id, parent_ref, operation_ref, session_ref, command_id, artifact_refs`，各对象原状态独立；trace 只做有权限的聚合，不是新执行权威。原请求响应丢失只查原 token；远程执行 unknown 不自动换节点重发。

新增 `fleet_core/delegation.py`、Hub delegation domain/service/repository/routes；修改 `agent_session_service.py` 的显式工具登记。测试含定向／反向权限、撤销竞态、预算回收、循环／深度、文件越权、父取消、响应丢失和跨节点恢复。委派到 native session 时必须经过 Q/N 的现有输入通道，不能绕开执行槽。

## S：原生引擎健康、账号额度与可解释选机

S5a 已把健康适配器接入原 Workflow service／coordinator，只缩小原准入候选，并在原 platform writer 内复验和 pin；账号锁先于原 writer。S5b 节点被动 metadata 采集 `ed044e4` 与显式只读解释 UI `0059198` 已 checkpoint。

节点只读取可信显式登记的 AGY account state：不构造可写 account store，不枚举凭据目录，不修权限、不获取 runtime lease、不做 OAuth／quota／模型探测。固定原 node credential 上报，每轮最多一个账号，cursor 在失败后继续前进；无配置时没有 health 读写。当前 metadata 仅证明登录状态，quota／health 保持 unknown、active_slots=0、capacity=0，不能产生自动执行资格。source-owned runtime occupancy／liveness 及真实 Windows/NTFS 行为另验，见 [S 计划](../../superpowers/plans/2026-12-02-engine-health.md#s5b-node-local-observation-and-bounded-publisher-plan--2026-12-02)。

解释 UI 仅在原 collaboration 步骤按钮被显式点击后，通过原 client GET 读取原 workspace／definition digest／step 的依据；最多256项，未授权时清空候选身份，mount／resume 不自动请求，不保存结果、不提交业务动作。账号／workflow revision／step generation 改变即丢弃迟到响应。1440/390 Chrome fixture 已验证，真实额度和生产选机资格仍取决于原 account／policy／writer，见 [解释计划](../../superpowers/plans/2026-12-02-engine-health-explanation.md)。

节点上报新增版本化观测 `engine_account_health_v1`，内容限 `family, account_ref, observed_at, boot_id, auth_state, health_state, quota_state, reset_at?, active_slots, capacity`。quota 为 `ok|warning|blocked|unknown`；unknown 不能伪装无限额度。上报不包含 token、邮箱、原始账单或任意探测 URL；读取额度不得偷偷发起模型回合或 OAuth。

路由先用现有 owner/workspace/template/residency/capability/freshness 过滤，再验证明确账号 ready、容量、quota。自动模式拒绝 blocked；unknown 默认不自动选择，显式人工选择可在告知未知后按原准入执行。账号可用性不改变会话原账号绑定。

合格候选使用确定性排序：`policy_priority` 升序、quota ok 优于 warning、`held_slots/capacity` 升序、freshness 新优于旧、node_id 稳定兜底。首版不引入难以解释的 CPU/延迟综合分数。每个候选返回受限 reason code；不同 owner 节点不泄露 ID。

选择只是提案，持久层必须同时复验观测 revision、策略与原子 reserve；容量抢占失败重新选候选，但一旦 command 已派发就不进入换机逻辑。quota reset 到点后等待新鲜观测，不能仅凭本地时钟判定可用。

修改 capability router、节点 capability 观测合同与注册服务；新增 `fleet_core/engine_health.py`、健康观测测试。覆盖 auth 过期、quota unknown/blocked、boot 变化、过期 reset、并发 reserve、私有候选隐藏和旧节点缺字段。先提供只读解释页，再开自动选机 gate。

## O：持久通知与移动恢复

O1–O4 已提交原 inbox 投影、加密设备 ledger、原来源复验、RFC Web Push transport、严格 operator HTTP 与三项独立默认关闭配置。正式生命周期复用原 lease callback：先原 lease，再 `tick(limit=1)`，每轮最多增加一次10秒网络 deadline 及有界本地工作；下一 interval wait 从 callback 返回后开始，实际租约扫描间隔会增加。

O5a `3bf1c47` 提供严格 DTO、无秘密 intent journal、原 token GET 恢复与通用 module service worker。O5b `e9b7bd5` 将显式浏览器授权／订阅／绑定、偏好 CAS、撤销和恢复接入原 Workbench、API client、Hub、nginx 与静态发布检查。每次通知请求携带预期账号，服务端先与原认证 operator 比较；该 header 仅防迟到客户端写错账号，不授予权限。mount／恢复只读，不重放业务 POST；通知能力读取不会阻塞原窗格恢复。

worker 只显示通用文案并定位原 same-origin inbox，不执行业务请求；绑定不修改偏好，撤销账号绑定不取消 origin 共用的 PushSubscription。真实原 Hub／SQLite／cookie 与 1440/390 Chrome 已本地验收 module 激活、丢响应恢复及静态原 URL 字节检查；权限为 fixture 注入，没有真实 PushSubscription／provider／手机后台到达证明。生产凭据、完整备份及发布回滚仍待验收，三 gate 保持关闭，见 [O 计划](../../superpowers/plans/2026-12-02-durable-notifications.md) 和 [O5b 计划](../../superpowers/plans/2026-12-03-workbench-notification-ui.md)。

先以 W 的 inbox 作为统一业务事件源，首批通知限权限提问、执行失败、unknown、等待接受。每一条源状态变更与 notification outbox 在其权威存储同事务写入；跨库事件通过 durable cursor 幂等投影，不能声称多个 SQLite 文件天然原子。

通知唯一键 `(owner, device, source_event_id, notice_class)`。worker 在每次发送前复验当前读取权限、源对象是否已解决、已读位置、mute、通知偏好、quiet hours、设备撤销和 binding revision。默认只显示通用摘要，正文预览由用户主动启用；敏感审批不带可执行答案链接。

首版 Web Push，每次最多 32 条，指数退避最多 8 次、事件最多存活 24 小时。provider 返回 gone 时只撤销同 binding revision，避免旧失败覆盖新订阅。推送传输不能保证外部系统 exactly-once；payload 带稳定通知 ID 供客户端去重，重复通知绝不重复执行业务动作。

点击通知后先登录／验权，再取原对象最新状态；不能在 GET 或通知点击中自动批准、重试或接受。移动端先优化网页缓存、草稿与导航；原生壳是独立平台包，不作为 Web Push 的前置条件。

新增 notification repository/service/worker/routes 与前端 subscription/inbox 模块；部署前单独配置 provider 凭据。测试 quiet/mute/read、失权、撤销竞态、超时／gone、重复事件、源对象清理、旧订阅失败、新设备和断网恢复。真实手机后台到达需单独记录 OS、浏览器与系统限制。

## TaroBird 对照后的跨子系统原则

完整事实、文件责任、Phase A–F 与 TB 故障矩阵维护在 [对照文档](tarobird-comparison.md)，本页只保留共同约束：

- W 使用 typed ref、草稿和缓存投影原 source；统一工作台不合并各 Host、Task/Run/native session 的权威生命周期。
- Q/N 共用原执行槽、command/outbox 和 completion authority；native adapter 只处理实际引擎差异，不各自维护第二套任务状态或自动重放 unknown。
- C/D 的固定模式、静态 DAG 与历史准备沿用原 Workflow；ready、publication envelope 或 source-bundle 接收不授予 checkout/build/dispatch/execution。
- G 仅传递经原来源认证、有向 grant 与预算检查的请求/回复；“Agent Bus”不成为通用消息中间件、隐式调度或任意执行授权。
- S 的账号/健康/额度/容量观测继续分别证明；同 Host、网络可达或 relay 成功均不替代原准入与 reserve。
- 跨 Host 通道只传递经认证、原签名与内容校验的命令/产物/回执；Node 执行事实仍由原 receipt 和 completion 路径提交。O 通知只定位原业务对象，不能从点击或恢复触发业务动作。

各包实施前把适用 TB ID 映射到自己的精确测试或人工记录；文档 L0、fixture L1/L2、真实 family/OS L3 和生产/回滚 L4 分开登记。不得因为对照完成就开启 gate 或省略生产验收。

## 所有工作包的交付证据

R/C/W/N 的历史 checkpoint 与 D/G/S/O 本轮提交统一维护在 [交付登记表](delivery.md#交付登记表)，精确命令、计数与限制见 [实现证据](references.md#2026-12-03-后续切片证据)。已有 Workflow 原接口、深链、Q 或纯事实类型不等于相应新执行包交付；各测试矩阵有交集，不累计计数。

D2b 持久创建及修复、D2c1 纯隔离观测、D2d1 只读事实与纯适配、G2c 固定拒绝护栏、S 被动节点采集／解释 UI、O5a/O5b 浏览器恢复及设置均已提交；D2c2 持久观测注册与 reader19 兼容已提交，生产注册 caller 和物理隔离未交付。D 的原 writer 并行执行、G 的硬预算实现／持久结算／工具与 native 投递、N 的 production account provenance／launcher／真实 family/OS、O 的真实设备后台到达继续实施。G C1／E 的可行性研究仍是计划评审，不授予执行准入。本轮没有 fresh L4 snapshot、release、灰度或 rollback 证据，不能启用生产 gate，也不能据此断言当前磁盘可用空间状态。

每包至少交付：版本化合同、准确 file map、故障测试、默认关闭 gate、旧版本行为回归、1440/390 涉及界面的浏览器证据、指标和运维回滚说明。具体实施计划在开工该包时以当时主分支为基线细化；本文件已冻结产品语义和边界，不能用“未来再定”绕开本包完成条件。

实施顺序、追踪 ID 和验收表见 [交付路线](delivery.md)。
