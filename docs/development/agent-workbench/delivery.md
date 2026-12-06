# 分期交付、测试与验收

> **当前验收状态：** 2026-12-06（Asia/Singapore），功能分支 `codex/tarobird-deep-development`、HEAD `52220824`。terminal authority 当前 **9 项通过**，覆盖 stale claim、artifact retry/replay、inbox state_changes/dispatch observation、同一 ArtifactStore、registration digest 与 failed-pytest 终态检查；完整 8 文件核心回归为 **158 passed in 368.99s**。AF-3 fresh 五文件复验为 **109 passed in 266.27s**（含 reader-24 settlement 35 项），已覆盖 terminal proof snapshot/digest、历史释放验证、相同/不同物理资源下一 workflow 准入和篡改拒绝；lifecycle 选择为 **7 passed**。完整 failure/recovery matrix、真实 Linux physical-stop/no-start、L3/L4 仍未完成。
>
> Provider 缺失与重建非空 provider 的 restart replay 均已验证，精确重传原 NodeJournal receipt，不重复 pytest。本轮子 agent 跨包/browser/static-release 16 文件为 **402 passed, 2 subtests passed in 123.56s**，DAG join 原链路专项为 **17 passed**，join 与 preparation/budget 相邻回归为 **142 passed**，Linux live-probe wrapper 为 **11 passed in 0.10s**；均属于本地合同/fixture 或 wrapper 边界证据，测试选择有交集、不累计。精确命令与九包剩余项见 [总控阶段总结](references.md#2026-12-06-root-stage-summary)。阶段增量已提交于 `52220824`，但未推送、未合并、未发布；真实 Linux、P1 stop/no-start、N/G、多步 DAG 实际并发执行和 L3/L4 未闭合。

以下带日期或 commit 的 checkpoint 保留原结果与当时边界；其中“尚未接通”等历史描述不替代上方当前摘要。

> 2026-12-05 · 功能分支已有 Q、W、N、R、C 及 D/G/S/O 的分阶段 checkpoint；本轮新增 Q 原事务护栏、D2b 持久建图与命名空间修复、D2c1 纯隔离观测、D2d1 只读执行事实、G2c 固定拒绝执行、S 被动节点采集／解释 UI、O5a/O5b 通知恢复与显式设置，以及 fixed-test/DAG 纵向切片。精确提交和验证范围见下方登记表，最新固定测试、发布阻塞与沙箱边界见 [2026-12-05 纵向切片证据](references.md#2026-12-05-固定测试纵向切片证据)，并参见 [12-05 生命周期与父取消验收](references.md#root-integration-follow-up-lifecycle-ownership-and-parent-cancellation-2026-12-05)。
>
> D2d1 与 D2c2 持久隔离观测注册已 checkpoint；DAG 并行执行、G 硬预算执行／持久结算／公开投递、真实原生控制账号与 launcher、手机后台通知到达均未完成验收。所有新 gate 默认关闭，未生产发布。P0 证据见 [验收记录](../../testing/prompt-queue-acceptance.md)。

> 2026-12-06 最新 Node/authority checkpoint：`97b7604e` 增加 retained controller 的 descriptor-relative source materialization 和 open-handle closure fence，`28e6ba4e` 补齐异常 fd 清理，`826e5d15` 补齐控制退出清理、最后成员取消与精确异常回归；source/controller/qualification focused verification 为 `214 passed`，materialization 专项为 `9 passed`。helper 只在 caller-owned directory fd 下写入，失败时回滚本次创建的树，保留调用方 fd；这仍是 L1/L2 合同与 fixture 证据，不是 live Linux qualification、provider availability、terminal receipt、settlement 或 release evidence。

> `72e409a3` adds a pure provider-caller binding contract around the retained source receipt and materialization handle. It requires exact admission/receipt/handle/authority identity, handle closure before seal/re-observe, and unknown publication occupancy retention; its focused suite is `6 passed`. It performs no provider, filesystem, Linux, NodeJournal, ArtifactStore, settlement or gate I/O.

> `2386a7d5` adds the Node consumer's caller-owned authority guard. A schema-2 provider must expose an exact retained-admission identity callback after `prepare()` and before `execute()`; a missing callback or value-equal copied admission returns an uncertain `unknown` result before source materialization or runner invocation. The command-consumer focused suite is `57 passed`; the provider gate and `_provider_available()` remain unchanged, and the existing positive Node, recovery and settlement RED probes remain real.

> Historical checkpoint (2026-12-06; superseded by the current root stage summary): lookup-only recovery was caller-owned and fail closed (`99 passed`; recovery/reader/legacy union `224 passed`). The then-current settlement/closure selection was `82 passed, 1 intentional RED` (`dag_fixed_test_settlement_reader21_required` → `dag_fixed_test_settlement_unavailable`). Current AF-3 evidence is the fresh five-file **109 passed in 266.27s** selection, including reader-24 settlement and released-history admission checks; full Linux physical-stop/no-start and L3/L4 release authority remain open.

> 2026-12-07 reader-22 closure persistence checkpoint（历史标题，晚于本机日期）：`workflow_fixed_test_closure_schema_meta` and `platform_fixed_test_closure_publications` are additive successor objects. The original writer validates and stores receipt provenance, NodeJournal receipt, canonical closure bytes/digest/size/source binding, and terminal command state in one caller-owned transaction; exact replay preserves the original bytes and timestamp. The focused persistence selection is **100 passed**. 后续 root 源码审查发现 schema-2 issuer envelope 进入 `workflow_fixed_test_receipt.py` 的 closure reader 时，inner closure canonical bytes 与 outer envelope 的比较仍触发 `workflow_fixed_test_closure_noncanonical`；AF-3 正在修复 receipt envelope → SQL reader → backup 原路径。因此这 100 项不能概括为严格 issuer envelope 端到端完成。The settlement positive RED remains `dag_fixed_test_settlement_reader21_required` → `dag_fixed_test_settlement_unavailable`; provider, physical-stop, real Linux qualification, release and production gates remain closed. See [latest integration evidence](references.md#2026-12-05-final-development-state), [reader-22 plan](../../superpowers/plans/2026-12-07-fixed-test-closure-persistence.md), [TaroBird research](research/tarobird-architecture.md) and [local gap audit](research/agent-fleet-gap-audit.md).

> 2026-12-07 AF-2/AF-4/AF-5 continuation（历史标题，已被当前 root stage summary superseded）：旧的 record-only/provider/qualification/lineage 选择、AF-4 native-input selection 和 AF-5 worker/cancel matrix 结果均保留为历史证据。当前 fixed-test authority 以本页顶部的 terminal authority 9、AF-3 109 passed、lifecycle 7 passed 和完整 8 文件 158 passed 为准；这些本地 L2 结果仍不启用 provider execution、live native input、physical stop、production settlement 或生产 gate。

## 1. 工作包依赖与交付方式

```mermaid
flowchart LR
  Q[Q 持久队列] --> N[N 原生持续控制]
  Q --> R[R 批注回送]
  W[W 工作台／草稿／收件箱] --> C[C 线性协作入口]
  W --> O[O 可靠通知]
  C --> D[D DAG schema 2]
  Q --> G[G 受控委派]
  S[S 额度与健康选机] --> G
```

W 可在 Q 之前交付基础只读工作台；Q 完成后启用队列操作。S 的只读观测可独立交付。图中的依赖是启用完整行为的条件，不要求多个工作包在一个 PR 合并。

| 包 | 可评审交付单元 | 主要风险 | gate / 完成条件 |
|---|---|---|---|
| Q1–Q2 | 纯合同、加密队列仓储与迁移 | schema、token、CAS、事务 | 已通过 schema1 恢复、约束探针与并发测试 |
| Q3–Q4 | 保存／修改 API、统一追加执行槽 | 旧入口绕过、失权 | 已通过 feature-off 回归；所有入口共享准入 |
| Q5–Q6 | 调度、结束证据、节点 capability | 重复执行、未知误清除 | 已通过本地 fixture；真实供应商/跨平台仍未验证 |
| Q7–Q8 | 队列 UI、恢复与分阶段试点 | 误导状态、丢草稿 | UI/恢复已通过本地 Chrome；真实引擎试点与发布待执行 |
| W | 摘要、profile、草稿／窗格、inbox 分别交付 | 双写状态、缓存泄露 | typed refs、账号切换、性能边界 |
| N | 每个引擎单独交付 | 原生版本差异、steer unknown | 协议 fixture + 对应真实 family 验收 |
| R | 文件解析／批注存储，再回送与 UI | 伪行号、重复回送 | 可信 hunk、结果版本、同库原子关联 |
| C | 线性模板与协作工作台 | 用 UI 状态覆盖原证据 | 原 Workflow API 与三层交付 |
| D | v2 parser／持久化，再 coordinator／UI | 并发、失效传播、预算 | diamond 与崩溃恢复完整验收 |
| G | grant／预算／trace，再委派投递 | 权限放大、递归、重放 | 有向权限、深度与原操作核对 |
| S | 观测和解释，再自动选择 | 额度过期、跨 owner 泄露 | 硬准入、原子 reserve、确定性排序 |
| O | inbox outbox，再 Web Push | 重复提醒、失权泄露 | 发送前复验，真实设备单独验收 |
| TaroBird 对照 / Host-Core-Relay | 固定架构事实、Fleet authority 映射、relay/Agent Bus 边界与分阶段验收 | 把参考架构误写成已实现、重复生命周期／receipt、跨 Host 重派 | 文档 L0 完成；后续各包必须补对应 L1–L4、真实节点与回滚证据 |

工程估算仅在实施者确认 file map、基线与测试环境后登记，不给没有依据的天数承诺。每包指定一个主负责人、一个评审角色和一组具体证据；不要求额外创建 AI 子任务。

## 2. P0 文件责任与边界

| 路径 | 类型 | 责任 |
|---|---|---|
| `fleet_core/prompt_queue.py` | 新增 | wire 常量、严格输入、类型、digest 与纯动作规则；不 import Hub |
| `hub/domain/prompt_queue.py` | 新增 | scope、目标绑定、屏障和结束证据决策 |
| `hub/domain/prompt_queue_ports.py` | 新增 | queue store、scope reader、command issuer、completion reader 协议 |
| `hub/infrastructure/prompt_queue_repository.py` | 新增 | 同 Supervisor DB 表、迁移、加密、CAS、幂等、事件与 promotion 事务 |
| `hub/application/prompt_queue_service.py` | 新增 | actor 资格、保存／修改／恢复／snapshot，用例编排 |
| `hub/application/prompt_queue_dispatcher.py` | 新增 | 有界 tick、事件唤醒、结果核对和公平扫描 |
| `hub/http/prompt_queue_routes.py` | 新增 | operator 认证、严格解析、统一错误，禁止领域逻辑 |
| `hub/composition/prompt_queue.py` | 新增 | 显式服务和 lifecycle 装配，默认不启动线程 |
| `hub/config.py`、`hub/composition/app_config.py`、`routes.py`、`extensions.py` | 修改 | gate、公开能力、服务／路由登记 |
| `hub/domain/session_access.py`、`hub/application/session_service.py` | 修改 | 统一身份基础；保留直接 busy；投影 queue 能力 |
| `hub/application/supervisor_service.py`、`hub/infrastructure/supervisor_command_repository.py` | 修改 | 同库 lane guard、所有追加路径互斥、高优先级屏障 |
| `tools/supervisor/control_client.py`、`native_resume.py`、`tools/session/runner_capture.py` | 修改 | 声明真实 queue 能力，复验 writer／目标，保存 command-bound 结束证据 |
| `frontend/assets/api/client.js`、`contracts.js` | 修改 | 唯一网络与严格 DTO parser |
| `frontend/assets/views/agent-chat.js` 与其 `service.js`、`state.js` | 修改 | 输入模式、队列视图接入、生命周期与原命令关联 |
| `frontend/assets/views/agent-chat/prompt-queue.js`、`queue-journal.js` | 新增 | 队列交互与按账号隔离的持久恢复 |

修改位置按责任定位，不依赖旧行号。节点真实能力必须在现有 session/capability 合同中版本化声明；实施前核对精确上报字段接点，并更新原 API 文档，不能只在前端加布尔值。

## 3. P0 故障与验收矩阵

下列测试名是拟新增的验收标识，必须在实现中落为可运行测试。各项验证外部行为／持久事实，而非仅检查函数是否被调用。

| ID | 场景与注入点 | 必须观察到的结果 | 测试位置 |
|---|---|---|---|
| Q-A01 | 同 token 并发保存 8 次 | 1 item，所有响应原身份 | `test_prompt_queue_repository.py` |
| Q-A02 | 同 token 不同用户／session／初始文本 | 409，不覆盖、不泄露 | repository + HTTP |
| Q-A03 | item 编辑后重试原初始提交 | 返回原 item 当前状态，不误判初始 digest | repository |
| Q-A04 | 旧 revision 编辑；恢复到旧顺序后延迟重试 | 原拒绝稳定，不重新应用 | repository |
| Q-A05 | promotion 与 edit/cancel/pause 竞争 | 一方生效；已 commit 返回 409；signed body 唯一 | dispatcher + repository |
| Q-A06 | promotion 创建 command 后、更新 item 前抛异常 | 同库全部回滚，重启不留半状态 | repository |
| Q-A07 | promotion 提交后 HTTP／进程中断 | 原 item 与原 command 找回，命令数=1 | dispatcher |
| Q-A08 | 两个 dispatcher、多进程连接竞争 | 每 session 只有一个 active 和 command | dispatcher |
| Q-A09 | 旧直接消息／主助手与队列竞争 | 共用 lane；已知恢复可读，新发送不能插队 | session access + assistant |
| Q-A10 | 初始 Task 正忙、没有追加 command | 可保存，不派发；可信 idle 后才派发 | dispatcher |
| Q-A11 | `appended` receipt 已到、Agent 仍在跑 | 槽不释放，下一条不派发 | completion domain |
| Q-A12 | result 上传响应丢失、节点重启 | 重传原结果，不再调用 Agent | node + continuation results |
| Q-A13 | command TTL 到期，分别有／无 dispatch | 有 dispatch 无终态→unknown；无 dispatch→未启动失败屏障 | dispatcher |
| Q-A14 | 会话绑定／账号／boot 改变、观测 stale | 不重绑、不换号、不派发 | scope + node |
| Q-A15 | 权限撤销、terminate/quarantine 并发 | 新派发拒绝；已发保留核对；后续不复活 | authority + supervisor |
| Q-A16 | paused 队头、显式重排、unknown active | paused 阻止后续；显式移到前才可；unknown 不能越过 | domain + UI |
| Q-A17 | 失败／拒绝、用户确认继续 | 原 item 不重试；仅解除对应已知失败屏障 | service + UI |
| Q-A18 | unknown，只有文本声称完成或跨 session 结果 | unknown 不清除；无第二个 command | completion domain |
| Q-A19 | 24 小时到期、编辑、暂停／恢复 | 不续期，到期不执行；容量释放 | repository |
| Q-A20 | 密文／AAD／key 损坏 | blocked、无明文降级、错误不带原文 | repository + HTTP |
| Q-A21 | schema unknown/partial/nullable PK/缺索引 | 初始化拒绝，原库字节／指纹保留 | migration |
| Q-A22 | 旧节点、外部终端、desktop/adoption 记录 | queue unavailable；已有直接路径按原合同 | capability + HTTP |
| Q-A23 | 503、断网、刷新、关 tab 后重开 | 原 token／request_id 只读 lookup 恢复，无自动业务写 POST | browser |
| Q-A24 | 切账号／失权、缓存失败、迟到响应 | 无跨账号正文，旧 view 不覆盖新 view | browser |
| Q-A25 | 1440/390px、键盘重排／取消、长文本 | 可操作、状态准确、无水平溢出 | browser |
| Q-A26 | gate off、API on dispatch off、回滚排空 | 原行为保持；关闭 promotion 后命令数不增加 | config + lifecycle |
| Q-A27 | node 同 writer／账号、结束事件和进程边界 | 不并发启动；同 native ID；command-bound 结果 | Mac/Windows node fixture |
| Q-A28 | 全局 10000 pending、32 session tick | 查询有索引，单 tick 有界，轮转公平 | performance fixture |

性能验收使用临时数据库和伪时钟：10000 pending／1000 session／单 worker，记录硬件与 SQLite 版本；列表最多 50 条，promotion tick p95 ≤500ms，保存 p95 ≤200ms（8 个并发 writer），writer 锁事务不含网络。阈值是发布目标；不达标先给测量与原因，不能删除故障测试以通过。本机测量与适用边界见 [P0 验收记录](../../testing/prompt-queue-acceptance.md#性能与查询证据)。

## 4. 后续工作包最小验收矩阵

| ID | 合同依据 | 阻断上线的场景 |
|---|---|---|
| W-A01 | [W](subsystems.md#w通用会话工作台草稿与收件箱) | typed ref 混淆、草稿丢失、切账号泄露、关闭窗格终止任务、四窗读取无界 |
| N-A01 | [N](subsystems.md#n原生持续协议与运行中干预) | 向错误 turn steer、unknown 自动排队、旧 writer 锁被绕过、停止未确认后继续 |
| R-A01 | [R](subsystems.md#r不可变结果审查与批注回送) | 历史 diff 被当前磁盘替换、伪行号、批注版本串线、重复回送 |
| C-A01 | [C](subsystems.md#c现有线性-workflow-的协作产品化) | UI 假完成、越权接受、审查读取可变输入、unknown 被跳过 |
| D-A01 | [D](subsystems.md#dworkflow-schema-2-的并行分发与汇合) | 依赖循环、共享 writer、预算超限、join 提前、重试未失效下游、v1 恢复改变 |
| G-A01 | [G](subsystems.md#g受控-agent-委派与统一-trace) | grant 反向放大、源身份伪造、循环／深度失控、父取消遗漏、unknown 换机重放 |
| S-A01 | [S](subsystems.md#s原生引擎健康账号额度与可解释选机) | 软分数绕权、旧 quota 生效、抢占超容、泄露其他 owner、自动换账号 |
| O-A01 | [O](subsystems.md#o持久通知与移动恢复) | 失权仍发正文、旧订阅失败撤销新订阅、已读仍业务执行、重复推送重复操作 |
| TB-A01 | [TaroBird 对照](tarobird-comparison.md#2-tarobird-值得参考的架构事实) | 把 Host、single execution core、durable queue、relay 或 Agent Bus 边界误写成 Fleet 已有能力 |
| TB-D01 | [TaroBird 对照](tarobird-comparison.md#phase-d贯通-durable-delivery历史准备和跨-host-回执) | 跨 Host 断连、丢 ack 或历史材料变化后创建第二 command 或替换 pinned generation |
| TB-E01 | [TaroBird 对照](tarobird-comparison.md#phase-e收紧-agent-bus-最小范围与权限证明) | Agent Bus/委派绕过原 Task、预算、Q/N 通道或取得反向权限 |

所有验收 ID 在 PR 描述中关联具体测试函数或人工证据记录。测试 skip 必须注明平台与替代环境，不将 skip 计入通过。

## 5. 验证命令与证据分级

现有合同回归（本设计调研基线已有 255 passed 历史记录；每次实施仍须重新执行）：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_agent_capability_layers.py tests/test_session_access_consistency.py \
  tests/test_workflow_contract.py tests/test_capability_router.py \
  tests/test_workflow_coordinator.py -q -p no:cacheprovider
```

Q 专项命令（实际结果与环境见验收记录）：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_prompt_queue_contract.py tests/test_prompt_queue_repository.py \
  tests/test_prompt_queue_service.py tests/test_prompt_queue_authority.py tests/test_prompt_queue_http.py \
  tests/test_prompt_queue_dispatcher.py tests/test_prompt_queue_node.py \
  tests/test_prompt_queue_lane.py tests/test_prompt_queue_integration.py \
  tests/test_prompt_queue_frontend.py -q -p no:cacheprovider
```

浏览器测试复用 [原生前端测试环境](../../native-web-frontend.md#验证) 的已安装 Playwright，设置 `FLEET_PLAYWRIGHT_MODULE`、`FLEET_BROWSER_CHANNEL`；实施时将真实绝对路径写入证据，不为文档任务安装依赖或下载浏览器。

完整发布沿用 `.github/workflows/ci.yml`：Linux 全套、journeys 与 release evidence、Windows、macOS、package、deploy 及公网资源验证。新增节点文件必须进入现有签名客户端清单与打包测试；只发布 Hub 不能启用尚未升级的节点能力。

2026-12-02 实施阶段的具体历史命令与适用边界集中维护在 [实现证据](references.md#实现阶段证据与限制2026-12-02)。其中 W3+authority `613 passed, 1 skipped, 3 subtests passed in 22.81s` 对应 `efbbb72`，不是当前共享工作树的最终回归。W4b 十分钟流测试使用 Chrome fake clock；W4c 丢响应恢复使用正式 `create_app` composition 和真实 Chrome。当前总控 fresh 证据已登记：frontend integration `236 passed, 2 subtests, 0 failed`（session 6578，102.24s）；后端 focused `726 passed, 1 skipped, 3 subtests`（29.74s）；readonly authority `13 passed`（1.01s）；inbox shell union `47 passed`（12.68s）。这些结果对应后续 checkpoint `1a63a27`（后端）和 `454954b`（前端）；最后 inbox shell＋XSS fresh 8 passed（7.20s）。它们不能替代 L3/L4 或生产发布证据。

| 级别 | 证明内容 | 不能证明 |
|---|---|---|
| L0 文档／静态检查 | 链接、编码、合同完整和接点存在 | 功能已实现 |
| L1 领域／SQLite 故障测试 | 幂等、事务、恢复、状态规则 | 真实引擎接受 |
| L2 HTTP／协议进程／浏览器 fixture | 装配与用户流程、可观测行为 | 用户节点和线上环境 |
| L3 真实 family／OS 试点 | 指定引擎版本的原生行为与身份 | 其他引擎／平台 |
| L4 生产发布与回滚 | 同 run 产物上线、当前 gate 和真实操作 | 未执行的路径 |

## 6. 发布、回滚与运维交接

每包发布前先 rebase 最新 main，在功能分支解决冲突，执行对应检查并更新设计偏差。使用现有受限 CI 部署，不手工绕过 receiver。部署生产数据库前准备快照与可执行恢复方案；所有涉及新命令的回滚先冻结接收与派发，核对节点已执行事实。

最近一次只读 AWS 检查记录：可用空间约 **16.45 GiB**、使用率约 **74%**；transcript 约 **19.3 GB** 且与 rollback 兼容；有 **7 个完整 DB snapshots**；Muse 数据约 **1.06 GB**；9 项 code 约束中有 5 项会触发 `unsnapshotted_database_code_changed`。这些数字是历史只读观察，不是当前实时空间或 release capacity 结论。它们没有证明完整 production snapshot、release 或 rollback 已成功；不得绕过 receiver，也不得删除 rollback 所需快照。完整 production snapshot／release／rollback 证据仍不足，所有新 gate 保持关闭，不进行生产启用。

Q 发布顺序：Hub schema＋gate off → 单节点新 capability → API on／dispatch off → 单会话试点 → 双端证据 → 扩大。观察至少包括保存／派发时延、unknown、冲突、队列年龄与磁盘增长。出现重复命令、身份错绑或权限绕过立即关闭接收与 promotion，保留 ledger，不清证据。

文档说明应包括：当前启用 gate、适用节点版本、仍不支持的 family、备份与密钥位置的安全引用、报警原因表、冻结／恢复方式、各未知操作的原 command。通知、配额和 DAG 分别给独立回滚边界，不能以关闭整个 Fleet 代替。

## 交付登记表

本表是开发设计跟踪，不是生产发布账。真实运行状态另写运维权威入口。

| 工作包 | 规格状态 | 实现 commit | 验证级别与证据 | 发布状态 |
|---|---|---|---|---|
| Q 持久队列 | v1 已实现；原 N fallback permit、同 Task handle 与 source fence 寿命修复已 checkpoint | `686659f` + `141363a` + `56bee0c` + `bf38495` + `244d228` | L1/L2；原验收及本轮 Q/N／Task／account／health 44 模块 `1503 passed in 94.62s`、零 skip；见 [事务基础计划](../../superpowers/plans/2026-12-03-delegation-queue-foundation.md#root-integration-verification--2026-12-03) | PR #173，gate off，未生产发布；Q 修复不启用 native G |
| W1 目录 | typed bounded directory 已 checkpoint | `0bdfc3d` | L1/L2；历史 HTTP/source 267 项、identity+queue/operator 223 项、真实 Chrome 4 场景 | 未发布，gate off |
| W2 后端 | registered targets、native-only launch、同 task DB 不可变快照与持久回执已 checkpoint | `a6a9449` | L1/L2；owner/CAS、任务原子参与、精确账号 revision/admission、迁移／保留／恢复测试；细目见 [W2 计划](../../superpowers/plans/2026-12-02-agent-profiles.md) | 未发布，独立 profile gate off；不支持 model override |
| W2 前端 | profiles 页面、严格 DTO、操作 journal 与恢复已 checkpoint | `454954b` | 独立 profile 页面／严格 DTO／启动恢复 fixture；frontend integration fresh 236 passed、2 subtests、0 failed（session 6578） | 未发布，不将本地 UI 当真实引擎能力 |
| W3 后端 | 四源有界 inbox 与显式证据／迁移已 checkpoint | `efbbb72` | L1/L2；历史 W3+authority 613 passed、1 skipped、3 subtests；平台 run、native interaction/state、queue、workflow；各库独立备份／恢复点 | 未发布，gate off；跨 SQLite 最终一致，无 push/outbox 保证 |
| W3 前端 | typed inbox、gate discovery 和 shell 接线已 checkpoint | `454954b` | frontend integration fresh：236 passed、2 subtests、0 failed（session 6578）；inbox shell union 47 passed；gate-off 每 viewport 0 inbox request | 未发布，gate off |
| W4a | scoped journal、CAS、草稿配额、不可变 pending、无重放恢复原语已 checkpoint | `04aa071` | L1/L2；真实 Chrome IndexedDB 生命周期与跨页隔离 fixture | 未发布；完整 W4 需 W4b+c |
| W4c 后端 | 四协议 source-owned GET receipt 与所有 SQLite mode=ro authority 护栏已 checkpoint | `1a63a27` | backend focused fresh 726 passed、1 skipped、3 subtests；readonly authority 13 passed；21 文件／1632 行新增 | 未发布；原 receipt 是权威，无业务 POST 重放 |
| W4b+c 前端 / Workflow 深链 | 四窗格、bounded reader、四协议 GET receipt 客户端适配与原 Workflow 深链已 checkpoint | `454954b` | frontend integration fresh 236 passed、2 subtests、0 failed（session 6578）；1440/390 Chrome fake-clock 有界流；正式 composition 丢响应恢复且 POST 不增加 | 未发布；rich platform payload／缺稳定账号的 mutation recovery 仍 unsupported；深链不等于 C 包 |
| W5 Muse | M1–M6 source、binding/catalog、history/approval、原权威 receipt、四窗格、composition、security/release integration 已在当前功能分支完成；frontend/security/integration checkpoint 为 `c369ca6` | `c369ca6` | 当前分支精确 backend W5 命令 `319 passed in 6.32s`；frontend/Chrome/compatibility 命令 `253 passed, 2 subtests passed in 104.16s`；旧 Muse 三文件兼容 `92 passed, 1 skipped`；1440/390px production `create_app`/SQLite browser recovery。缺上游分页证据，catalog 必须 partial；真实 Muse 账号／模型和生产未验收；计划偏差见 W5 计划状态段 | 未发布，source/migration gates off |
| N1 合同 | bounded runtime input 纯合同已 checkpoint | `7f889b5` | L1；历史 153 项合同、联合 308 passed／5 platform skips；未扩大 active actions | 未发布，无 runtime support |
| N2 原语 / shared seam | crash-safe mailbox、generation、lane；default-off Supervisor owner seam 与真实 queue writer 竞争已 checkpoint | `00f2eb1` + `aa72757` | L1/L2；13 例 Supervisor seam 含真实 continuation 锁竞争、staged 后 completed fence、未知/中断保留 writer；总控 N2/N3/queue/continuation fresh union `775 passed in 26.06s` | 无生产 consumer；无真实账号／模型能力 |
| N3 codec / owned attachment | bounded codec、exact turn CAS、owner host、bootstrap helper、capture mapper 与原始 RPC pipe lease 已 checkpoint | `5ebafde` + `fbbab82` + `c7b7ca9` + `3b94423` + `a44ed8d` | L1/L2；capture focused `665 passed in 14.22s`；owned/bootstrap/runtime `597 passed, 3 skipped, 6 subtests passed in 22.26s`；命令见 [来源](references.md#n3-capture-与-owned-rpc-pipe-证据2026-12-02) | 无生产 account provenance、launcher 或真实模型验收 |
| N4/N5/N6 | Claude unsupported facade、Pi bounded codec/probe、ACP readonly capability facade 已 checkpoint | `fc94379` / `525e33f` / `15f0bfa` | 固定版本协议证据与独立 fixture；Pi 无 exact-turn CAS，ACP permission/cancel 不等于 live interrupt | 三个 family live input 仍 unsupported |
| N7/N8 核心集成 | original account/target/generation 准入、immutable first outcome、arrival-order proof、双向 queue lane、2 秒 permit、严格 HTTP、原 owner node handler 已 checkpoint；当前分支补充 Codex-only read-only binding adapter | `31eba45` + 当前功能分支 | 主控 backend union `403 passed in 110.22s`；本轮 native/binding fresh **161 passed**；HTTP/legacy matrix `223 passed, 5 skipped in 38.22s`；node `438 passed, 2 skipped, 6 subtests passed in 86.80s`；测试交集不相加 | gate off；adapter source 仍须由生产 original launch/account owner 注入；launcher、真实 family/OS 与 L3 证据缺失，单未决 lane 同时禁止新 steer/interrupt，rejected 保守锁住 |
| N9 与 N 发布闭环 | 界面/四窗格、显式 rejected→queue、同 owner observation/proof publisher 已 checkpoint；N10 真实验收未执行 | `79a2f74` + `eec27ba` + `fa39f58` + `06b41a2` | 主控 fallback backend `673 passed in 13.88s`；node publisher `648 passed, 1 skipped in 21.19s`；frontend focused `46 passed in 39.23s`，子 agent 完整前端联合 `295 passed in 257.84s`；1440/390 Chrome；不相加 | 所有 family 公开 live input unsupported；production binding/launcher 缺失；未生产发布 |
| R1/R2/R3 | immutable结果／AEAD批注／原子queue association／strict HTTP与UI恢复已checkpoint | `fa74be4` + `9f905d3` + `b1ad2e6` + `ec3d05d` + `e4a4410` + `fac395e` | L1/L2；R3总控完整307passed270.26s，隔离index快照171passed/2subtests，packager缺HEAD环境修正后另2passed；1440/390截图检查 | gate off；无真实模型／生产发布 |
| C 线性协作 | C1固定模板／facade、C2原交付／可信root注册、C3 HTTP／UI已checkpoint | `8445ce3` + `bd559e0` + `3e6ebde` + `6fd3883` | L1/L2；C2总控380passed60.84s；C3/S4联合457passed/2subtests；root注册联合592passed22.11s；Chrome1440/390；命令见C计划 | gate off；结构校验不代表语义质量，真实模型与sandbox另验 |
| D DAG | D1/D2a/D3a、D2b 持久建图／路由隔离及合同／命名空间修复、D2c1 纯隔离观测／D2c2 持久注册、D2d1 只读执行事实及 reader19 兼容、D2e gated generation control、D2d4 budget observation、fixed-test terminal/settlement lifecycle | `dc0b900` + `a19e64f` + 当前 feature branch checkpoint | L1/L2；历史 D2b/D2c/D2e/D2d4 选择按对应计划登记；当前 8 文件核心回归 `158 passed`、AF-3 settlement/control/receipt/authenticated-Node `109 passed`、lifecycle `7 passed`，覆盖 coordinator terminal handoff、reader-24 settlement、release/replay 与 fail-closed authority；真实 Linux physical-stop/no-start、多步 DAG 汇合、L3/L4 仍未验收 | 创建／迁移／注册／control/precheck 默认关闭；不授予真实 production provider/backend、Linux physical-stop 或生产执行；只读 UI 与历史结果继续保留 |
| D2d3 只读界面 | 原 operator HTTP、schema2 完整图、严格 DTO、恢复及移动布局已本地验证 | 本次 checkpoint | L1/L2；总控268项联合、独立后端733项（有交集）；恢复真实RED/GREEN见 [计划](../../superpowers/plans/2026-12-03-dag-readonly-operator.md) | 未发布；operations/execution false，delivery unavailable |
| Phase P P0 准备链 | `a7e68699` 已包含准备链基线；当前隔离分支后续修改另行核对 | 基线已提交；后续工作树变化可能未提交 | 原 coordinator 准备、全部祖先代次冻结、原签名 Node receipt、reader20 兼容迁移与 frozen backup/restore；已有本地 L1/L2 证据；仍止于 `ready`。[P0 计划](../../superpowers/plans/2026-12-03-dag-phase-p-preparation.md) | 私有 gate 默认关闭；不代表真实 Node qualification、生产准备发布或 DAG dispatch/execution |
| Phase P1 prior-code preparation | `a7e68699` 已包含准备链相关基线；当前隔离分支后续修改另行核对 | 基线已提交；后续工作树变化可能未提交 | 仅选择实际消费的历史 publication；原 ArtifactStore barrier→writer、原 Node content/receipt preflight、terminal replay、staged plaintext/keyed backup/restore；已有本地端到端 L1/L2 证据（计划记录 `929 passed, 5 skipped`） | gate 默认关闭；未授权 checkout/build/provider execution；生产发布与回滚仍待独立审批 |
| V1 fixed-test provider admission denial | 已交付限定安全切片；固定测试来源在原 Usage writer 中拒绝 Fleet provider reservation，普通 provider-backed Workflow admission/replay 保持兼容 | `c22973bf` | Root fresh provider-admission safety 回归 `186 passed in 51.64s`；历史 shared-diff 同范围 `186 passed in 53.06s`、专用模块此前 `50 passed in 21.24s`，均有交集，不相加；[计划记录](../../superpowers/plans/2026-12-03-v1-fixed-test-zero-usage.md#completion-record) | 仅 provider admission safety boundary；不代表 zero-usage settlement、Node stop proof、sandbox/network permission、DAG execution gate 或生产启用 |
| V1 fixed-test terminal proof pure contract | 纯 exact proof DTO 与 zero-usage verifier 已实现 | `73710d89`；typed proof 修复 `04382b50` | L1；2026-12-04 专项 `98 passed`；不接 authenticated receipt writer、Usage projector、NodeJournal 或真实 sandbox | 仅 core building block；不代表生产结算、Node closure、Linux qualification、DAG gate 或生产发布 |
| V1 fixed-test schema-2 result codec | 独立 schema-2 result adapter 已实现，legacy schema-1 parser 保持严格隔离 | `73710d89`；typed proof 修复 `04382b50` | L1；2026-12-04 codec 专项 `81 passed`；DAG contract + codec `298 passed, 3 skipped`；纯 codec，无 Hub/Node consumer | 仅协议 building block；不代表 terminal proof authenticated、Usage settlement、sandbox qualification 或生产启用 |
| V1 fixed-test usage reader | 只读候选实现已实现 | 当前功能分支未提交 | L1；2026-12-04 专项 `67 passed`；reader/safety/DAG-contract selection `334 passed, 3 skipped`。对所有输入始终返回 `None`；marker 不产生 zero settlement，不写入或调用原 projector | 仅非正向 reader building block；原 Workflow budget 保持 `unknown` |
| DAG fixed-test pure contract/codec | schema-2 request/result DTO 与 exact codec 已实现 | `73710d89`；typed proof 修复 `04382b50` | L1；request 显式包含 `node_id`；contract + result codec `298 passed, 3 skipped`；Node 拒绝 consumer `ef3607e8` 与 Journal 身份关联 `94e0fa3e` 已交付；没有 DAG admission、dispatch、Node 正向执行或 result receipt consumer | 仅纯合同／codec；不表示 DAG execution gate、Node qualification 或生产执行已启用 |
| NodeJournal DAG identity/outbox fence | 首次 schema-2 claim 与 side association 同事务；读取使用同一 SQLite snapshot；旧 side 无主摘要时标记 unverified 并 fail closed | `94e0fa3e` + `1bd608e9` | 2026-12-04 Root fresh 六模块矩阵 `109 passed in 2.69s`；Ruff、`py_compile`、提交 diff check 通过；[实施记录](../../superpowers/plans/2026-12-04-node-journal-dag-binding.md) | 只保护 Node 本地 command identity 与回执 outbox 完整性；不提供 retained physical pin、pytest 执行、terminal proof、Hub authenticated receipt 或预算结算 |
| Node closure publication lineage | 同一 opaque first claim、同一 NodeJournal 与当前 execution fence 下，一次性持久化 schema-2 closure publication association；相同 replay 可读回，冲突与 unknown 保持占用；结果 handoff 会复核 published lineage 的 result digest | 当前 `codex/tarobird-deep-development` | NodeJournal focused `69 passed`（含 lineage、结果 digest fence checks）；Ruff、`py_compile`、UTF-8/no-BOM、`git diff --check` 通过；[实施计划](../../superpowers/plans/2026-12-06-node-closure-publication-lineage.md) | 仅 durable provenance/replay fence；不认证 physical stop、terminal receipt、provider、settlement、release 或 production gate |
| DAG fixed-test provider lifecycle/caller contract（当前隔离开发分支） | `DagFixedTestProviderLifecycle` 与 `RetainedFixedTestProviderCaller` 强制 `prepare → verify_admission → materialize → seal/re-observe → execute_once → validate_captured → close → issue_closure → publish → assemble`，保留 exact object identity、publication/artifact identity 与未知占用；caller 不执行 provider/runner/IO | 当前新切片；caller 与相邻选择 `239 passed`；Ruff、`py_compile`、UTF-8/no-BOM、`git diff --check` 通过 | 仅定义 caller-owned record-only contract；不提供 Linux qualification、source materialization、runner、NodeJournal、ArtifactStore、terminal receipt、settlement 或 release gate；四个 full-chain RED 继续保留 |
| Schema-2 历史清点与原子首派发 | all-generation history reader；default-off atomic admission + signed Command/outbox + external/null-Run binding | 本地 history/atomic-dispatch checkpoint | Root focused reader `61 passed`、writer `50 passed`；联合 `111 passed`；相邻回归 `321 passed`；Command/capability/delivery `214 passed`；Ruff/编译/UTF-8/diff 检查通过。精确命令见 [证据](references.md#tarobird-current-main-source-refresh-and-ft-1ft-2-2026-12-04) | 未接 coordinator/Node；step 保持 dispatching、execution false；历史 observation 不认证终态、释放或结算，备份接受范围须另验 |
| Linux cgroup v2 controller | FD-relative process-domain controller 与 inherited-FD exec trampoline 已实现；限额初始化恢复失败会保留原控制器 authority 并 fence execution | 初始实现 `157dbe4c`；恢复 fence 修复 `b010eae9` | Root fresh `tests/test_linux_cgroup_controller.py`：`34 passed, 1 skipped in 0.18s`；Ruff CLI、`py_compile`、`git diff --check` 通过；live Linux 测试需要管理员授权 delegated cgroup FD，未做 live qualification | 只覆盖 cgroup process-domain 基础控制；不等于 namespace/network/source-tree/full sandbox qualification；未连接 Node runtime，不开启生产 gate |
| Linux fixed-test sandbox controller and retained slot authority | 固定 recipe、keeper namespace/mount/proc 观测、保留 cgroup/root/runtime authority、停止/关闭/释放；lifecycle/recovery lock、usr-merge runtime alias、原子 retained slot snapshot 与 fail-closed slot adapter | `a7291735` + `42401e48` + `76aac30e` + `fe006f22`；实现计划见 [2026-12-05 controller](../../superpowers/plans/2026-12-05-linux-fixed-test-controller.md) 与 [2026-12-06 slot authority](../../superpowers/plans/2026-12-06-linux-slot-authority-adapter.md) | Root fresh controller/keeper/cgroup/slot：`72 passed, 1 skipped`（slot/controller selection）；runtime boundary focused `60 passed`；Ruff、编译、diff/编码检查通过；macOS fixture不构成 live Linux qualification。远端 Linux inventory 初始 `sandbox_symlink_escape`，修复只收紧/明确 runtime alias 边界，尚未重新取得 qualification | slot adapter 仅生成 `SandboxSlotObservation` 读事实；真实 delegated cgroup、namespace/network/seccomp、物理 stop、Node provider 接线与生产 gate 仍关闭 |
| G 受控委派 | G1/G2a/G2b 与 G2c 纯用量决策／固定拒绝执行护栏已 checkpoint；新增原 Task `DispatchAuthorityObservation` 只读观察 | `8e0ad80` + `1ef4268` + `f0a5b21` + `0034e37` + 当前功能分支 | L1/L2；G2c 原 Task／runner／auth／account 20 模块 `1162 passed in 37.00s`；新增观察接口四模块 focused `580 passed`；snapshot drift 仍保留 persisted held reservation 与 attempt refs；caller-owned read-only 原库事务、固定 `execution_supported=false`、`dispatch_allowed=false`，不写 lease/attempt/usage/permit | Task D 父取消扇出与 AF-5 recovery worker 已通过独立审查与总控验收：worker `43 passed`，原 G/Task/cancel `719 passed`；worker 只恢复持久 cancel intent 的事件/control，durable=false 保持 pending，相邻权限/schema `286 passed, 1 skipped in 19.34s`；[证据与恢复限制](../../superpowers/plans/2026-12-05-delegation-parent-cancel-fanout.md)。生产执行目录仍为空，G child 不获原 lease；已派发/unknown 继续 held；原子用量结算／公开工具与 native 投递仍待实施 |
| S 额度选机 | S1–S5a 与保守节点 metadata publisher、显式只读解释 UI 已 checkpoint | `7aa756f` + `bcacd9d` + `1b951bf` + `3e6ebde` + `03782b2` + `ed044e4` + `0059198` | L1/L2；节点 `571 passed in 26.12s`；解释／原 Workflow／前端联合 `456 passed, 2 subtests in 44.88s`；本次审计精确选择 **246 passed in 15.79s**，执行者与命令见 [Q/W/N/R/C/S/O 审计](references.md#2026-12-05-qwo-audit)；1440/390 Chrome、只 GET；[S 计划](../../superpowers/plans/2026-12-02-engine-health.md)／[UI 计划](../../superpowers/plans/2026-12-02-engine-health-explanation.md) | 四 gate off；quota／health unknown、capacity=0 不获自动执行；真实 runtime occupancy、Windows/NTFS 和生产账号证据另验 |
| O 通知 | O1–O4、O5a 严格 browser journal／通用 worker、O5b 显式设置与原账号／静态发布接线已 checkpoint；新增 gate-off 启动 schema preflight | `3e99ab3` + `446db9a` + `b7fe425` + `3ed28de` + `c36d5e9` + `3bf1c47` + `e9b7bd5` + 当前功能分支 | L1/L2；O5a `208 passed, 2 subtests`；O5b 原 Hub／cookie／SQLite／1440/390 Chrome 联合 `660 passed, 2 subtests in 185.83s`；新增 notification/platform/inbox/backup matrix `260 passed`；本次审计精确选择 **191 passed in 36.49s**，执行者与完整命令见 [Q/W/N/R/C/S/O 审计](references.md#2026-12-05-qwo-audit)，命令保留重复 integration 文件；安装的 notification schema 即使 gate 全关也须先读校验，缺失 optional schema 仍合法；[O5b 证据](../../superpowers/plans/2026-12-03-workbench-notification-ui.md#root-integrated-acceptance--2026-12-03) | 三 gate off；权限为 fixture 注入，真实 PushSubscription／provider／手机 OS 后台到达及生产备份／发布仍未验收；provider accepted 不是设备到达 |
| TaroBird 架构对照与 Fleet 路线图 | 已追加当前上游 `main` `b7d75766e4e65a7e81adbbe38344c0cc64a016ac` 的 README、架构、Bus、dispatch、客户端恢复和 backup 对照；保留旧 516fea92 研究基线作为历史证据 | — | L0；固定上游来源/源码 SHA256、219453 KB 仓库元数据、Host/Core/durable delivery/permission/relay/Team work 边界；FT-1–FT-9 任务与依赖、能力差距及验收条件见 [对照与路线图](tarobird-comparison.md)，源码和本地 fresh 验证证据见 [references](references.md#tarobird-current-main-source-refresh-and-ft-1ft-2-2026-12-04) | 只读架构对照和开发任务文档；未运行 TaroBird，也不代表完整代码审计、feature parity、任何 gate、dispatch/execution、provider、真实 Linux qualification 或生产 relay 已启用 |

D2d1 `c76429a0` 仅交付只读事实与原 D3a 适配器；输出命名空间独立修复为 `ef7f11dd`，两者由九模块 `670 passed in 11.22s` 联合验证。D2b 的 `2616 passed, 30 subtests` 发生在 `134ac36` 精确合同修复之前；修复后分别登记实际重跑的 7 模块 `261 passed in 19.78s` 和本次九模块范围，不宣称扩大矩阵已重新执行。各行测试有交集，不能累计为总数。

每次更新同时记录日期、实施范围、例外和剩余边界。只有证据满足对应工作包所有发布门槛时，才将其从“未实现”改为“已实现／已发布”。
