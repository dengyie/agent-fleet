# 分期交付、测试与验收

> 2026-12-02 · P0/Q 已在功能分支实现，正进行最终集成回归，默认 gate 关闭；W/N/R/C/D/G/S/O 仍是设计。详细证据见 [P0 验收记录](../../testing/prompt-queue-acceptance.md)。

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

| 级别 | 证明内容 | 不能证明 |
|---|---|---|
| L0 文档／静态检查 | 链接、编码、合同完整和接点存在 | 功能已实现 |
| L1 领域／SQLite 故障测试 | 幂等、事务、恢复、状态规则 | 真实引擎接受 |
| L2 HTTP／协议进程／浏览器 fixture | 装配与用户流程、可观测行为 | 用户节点和线上环境 |
| L3 真实 family／OS 试点 | 指定引擎版本的原生行为与身份 | 其他引擎／平台 |
| L4 生产发布与回滚 | 同 run 产物上线、当前 gate 和真实操作 | 未执行的路径 |

## 6. 发布、回滚与运维交接

每包发布前先 rebase 最新 main，在功能分支解决冲突，执行对应检查并更新设计偏差。使用现有受限 CI 部署，不手工绕过 receiver。部署生产数据库前准备快照与可执行恢复方案；所有涉及新命令的回滚先冻结接收与派发，核对节点已执行事实。

Q 发布顺序：Hub schema＋gate off → 单节点新 capability → API on／dispatch off → 单会话试点 → 双端证据 → 扩大。观察至少包括保存／派发时延、unknown、冲突、队列年龄与磁盘增长。出现重复命令、身份错绑或权限绕过立即关闭接收与 promotion，保留 ledger，不清证据。

文档说明应包括：当前启用 gate、适用节点版本、仍不支持的 family、备份与密钥位置的安全引用、报警原因表、冻结／恢复方式、各未知操作的原 command。通知、配额和 DAG 分别给独立回滚边界，不能以关闭整个 Fleet 代替。

## 交付登记表

本表是开发设计跟踪，不是生产发布账。真实运行状态另写运维权威入口。

| 工作包 | 规格状态 | 实现 commit | 验证级别与证据 | 发布状态 |
|---|---|---|---|---|
| Q 持久队列 | v1 已实现（功能分支） | `a3db684` + 账号准入／节点代际补强（待提交） | L1/L2 本地验收；Q-A01–Q-A28 映射见验收记录；真实供应商与生产未验证 | 未发布，gate off |
| W 工作台 | v1 子系统规格 | 尚未实现 | 未执行新增验收 | 未发布 |
| N 原生控制 | v1 子系统规格 | 尚未实现 | 未执行新增验收 | 未发布 |
| R 审查回送 | v1 子系统规格 | 尚未实现 | 未执行新增验收 | 未发布 |
| C 线性协作 | v1 子系统规格 | 尚未实现 | 原有 Workflow 不等于本包 UI 验收 | 未发布 |
| D DAG | v1 子系统规格 | 尚未实现 | 未执行新增验收 | 未发布 |
| G 受控委派 | v1 子系统规格 | 尚未实现 | 未执行新增验收 | 未发布 |
| S 额度选机 | v1 子系统规格 | 尚未实现 | 原能力路由不等于新增额度验收 | 未发布 |
| O 通知 | v1 子系统规格 | 尚未实现 | 未执行新增验收 | 未发布 |

每次更新同时记录日期、实施范围、例外和剩余边界。只有证据满足对应工作包所有发布门槛时，才将其从“未实现”改为“已实现／已发布”。
