# Agent 工作台总体架构

> 开发设计 v1 · 2026-12-02 · P0 持久队列已在功能分支实现；其余子系统仍为设计。实际支持与发布状态见[交付记录](delivery.md)。入口：[文档索引](README.md)。

## 1. 产品目标与可观察结果

Fleet 的分布式控制基础已经存在，本项目将其组织成日常开发工作台。成功指标首先是任务链闭合，而不是增加页面数量。

| 场景 | 当前阻力 | 目标行为 |
|---|---|---|
| Agent 正在改代码，用户想到补充要求 | 原生会话忙碌通常返回 `session_busy` | 可保存下一条、修改待发内容；明确支持时才干预当前回合 |
| 用户刷新、切页或重新打开项目 | 原生发送恢复记录主要在单标签页，工作位置分散 | 恢复草稿、窗格与待处理事项；新设备重新取权威状态 |
| 一个任务交给多个 Agent | 已有 Workflow 但入口深，单流程严格线性 | 先提供可靠串行模板，再提供有预算的并行与汇合 |
| 查看本轮改动并指出问题 | 有绑定 command 的 patch，审查交互有限 | 文件视图、可信行号批注、一次回送原会话、跟踪修复 |
| 多节点有不同引擎和账号 | 已有资源／能力路由，原生额度语义不足 | 看见候选与排除原因；在权限内按额度、健康与容量选机 |

首版记录以下指标：提交到持久保存时延、空闲证据到命令创建时延、队列深度与最老年龄、未知投递数、重放命令创建数、恢复后草稿保全率。目标与测试负载在 [验收文档](delivery.md) 定义。

## 2. 固定基线的能力盘点

| 领域 | Fleet 已实现事实 | tarobird 参考 | 下一步 |
|---|---|---|---|
| 身份与会话 | 受管／采集／纳管与 native identity 分层，原会话续接 | Bot 是持久身份，统一会话工作区 | 增加配置与投影，不复制原生身份 |
| 消息 | `send_message` 的 token、正文摘要和原命令恢复 | Host-owned 可变待发队列 | 增加派发前队列，保留原命令链 |
| 引擎 | 多 CLI 精确 resume；Agy ACP | Codex app-server、Claude 双向流、Pi RPC 等 | 按会话声明运行能力 |
| 协作 | 主助手可读／写跨 VM 会话；有 handoff 与 Workflow | Agent Bus 五种模式；有方向的 Bot grant | 将集中协调产品化，再增受控委派 |
| 流程 | schema 1，最多 8 步，每步仅依赖前一步 | fan/chain/verify 等预设 | 新 schema 支持 DAG，旧 schema 不改义 |
| 调度 | 授权、freshness、资源、能力版本和原子预留 | 额度、健康、偏好、负载评分 | 增加原生账号／引擎观测 |
| 结果 | 原 command 绑定、不可变 before/after 工作区差异 | 原生工具编辑回执与批注 UI | 保留完整性边界，补审查操作 |
| 客户端 | 原生聊天、SSE 唤醒、分页、单 tab journal；Muse 并排 | 通用 12 窗格、IndexedDB、可靠推送 | 通用工作台和恢复 |

tarobird 当前已实现跨 Host dispatch 与群组；Agent Bus 仍限同 Host。它的集成测试包含真实 TLS Hub，但模型输出可由 fixture 注入，不能据此宣称真实模型端到端验收。固定引用见 [证据表](references.md)。

## 3. 领域所有权

| 对象 | 权威所有者 | 工作台允许做什么 | 不得推导的事实 |
|---|---|---|---|
| 平台 Conversation/Run | 现有平台服务 | 引用、展示、进入原页面 | 不能转成 native session 副本 |
| CLI Task/attempt | 现有 Task/Runner | 关联启动与会话 | 启动成功不等于原生会话就绪 |
| native session | 节点原生运行时；Hub 保存权威绑定和观测 | 使用不透明 session ID、能力与事件 | 有记录不等于可控制 |
| signed Command | Supervisor outbox | 引用原 command、读取回执 | 创建／投递不等于引擎完成 |
| PromptQueueItem | Hub 队列服务 | 派发前编辑和排序；派发后只读 | 排队不等于创建 command |
| Workflow/step | 现有 Workflow 服务 | 展示步骤、提交显式控制 | 其他会话文本不能替代校验证据 |
| Artifact/ContinuationResult | 现有产物与结果服务 | 展示、绑定批注、作为依赖 | 当前磁盘内容不能替代历史版本 |
| AgentProfile | 拟新增配置服务 | 保存节点／项目／引擎等首选配置 | profile 不授予账号、工作区或执行权限 |
| WorkbenchSessionRef | 拟新增只读投影 | 聚合最近会话、状态、待办 | 不获得底层重命名／删除权限 |

AgentProfile 只持有已注册对象 ID、模型／profile 首选项和 revision。每次启动仍用目标目录验证安装、项目、账号与策略。已有会话继续绑定原账号，中途不得自动换号。

## 4. 目标装配与数据流

```mermaid
flowchart TB
  UI[会话工作台与待处理收件箱] --> API[现有 HTTP 认证边界]
  API --> QS[PromptQueueService]
  API --> SS[SessionService 原有准入]
  QS --> QDB[Supervisor DB 队列与命令同库]
  QD[有界 QueueDispatcher] --> QS
  QS --> AUTH[当前身份／授权／绑定复验]
  QS --> SUP[SupervisorService 签名命令]
  SUP --> QDB
  QDB --> POLL[节点出站 poll]
  POLL --> CC[ControlClient 身份与执行槽复验]
  CC --> AD[引擎适配器]
  AD --> EV[原事件／回执／逐轮结果]
  EV --> SS
  EV --> QD
  SS --> UI
  QDB --> UI
  WF[Workflow 协调器] --> SUP
  WF --> ART[现有 Artifact 与交付证据]
```

新增队列表与 Supervisor 命令共用 `commands.db`，复用 `SupervisorService.enqueue(..., connection=conn)` 的现有同库事务能力。会话库和结果库是独立事实源，不伪装成跨库原子提交；权限和精确目标仍由节点在执行前复验。

新增后台循环在 composition/lifecycle 装配，禁止 HTTP handler、模块 import 或页面轮询顺带启动调度线程。所有循环有上限、超时、关闭与错误退避。

## 5. 不变量

1. **权威隔离**：观测、安装、profile、会话采集和网络可达性均不能授予控制权。新权限是当前身份、目标策略和会话能力的交集。
2. **明确派发边界**：待发队列可变；创建 command 的事务一旦提交，正文与目标冻结，无法再取消成“从未发送”。
3. **单目标串行**：P0 同一精确会话只能有一个未解决的原生追加回合，所有普通消息入口共用执行槽。节点执行锁是最后的并发防线。
4. **未知不重放**：响应丢失只找回原操作／命令；无法证明未执行时保留 unknown，阻塞后续追加。
5. **身份固定**：队列绑定 machine、session、attempt、注册工作区与账号／配置身份摘要；身份变化不自动重绑。
6. **事件有来源**：队列、回执、运行、产物各自保留自己的 cursor 与身份；前端不按文本猜测合并。
7. **三层交付**：执行成功、校验通过、人工接受分别保存。工作台不把 command admission 显示成任务已交付。
8. **隐私一致**：草稿、待发正文、推送预览、错误和日志按账号隔离；不把 token、原生文件路径、凭据或隐藏推理写入公开 DTO。
9. **有界资源**：每个读、写、后台 tick、缓存和输出都有明确上限；无无限重试、无限事件回放和跨库写锁期间网络调用。

## 6. 能力声明与兼容

新增能力统一由后端投影；字段名是本设计拟定值：

```json
{
  "input_capabilities": {
    "queue": {"supported": true, "available": true, "reason": "", "schema_version": 1},
    "steer": {"supported": false, "available": false, "reason": "runtime_unsupported"}
  }
}
```

- `supported` 表示该会话绑定具备对应机制；`available` 表示当前用户和服务允许新操作。缺失或未知按 false 处理。
- busy 可允许 queue，同时 `append_user_turn` 仍不可用。不得为了 queue 放宽直接续聊。
- 旧前端继续使用旧接口；新前端仅在明确支持时调用新增队列端点，不能在 404/503 后自动退回直接发送。
- 旧节点仍可沿用直接发送；队列只在可证明 command-bound 结束边界的受管会话开放。
- 每个新 wire 能力、DTO、数据库 schema 和配置分别版本化，禁止用“客户端最新”作为能力证明。

P0 的完整资格条件、迁移和回滚见 [队列合同](prompt-queue.md)。

## 7. 架构决策记录

| ADR | 决策 | 原因与代价 | 重新评估条件 |
|---|---|---|---|
| AW-001 | 保留中心 Hub 和节点出站连接 | 适配 NAT 多云，复用既有认证与发布；Hub 可用性仍是共同依赖 | 出现离线多 Host 自治的明确需求 |
| AW-002 | 会话做投影，执行事实不合并 | 避免双写 Task/Run/native history；前端需使用类型化引用 | 底层统一身份协议另立迁移方案 |
| AW-003 | 队列与 command 同一 SQLite 文件 | 可原子冻结正文与命令；需复用同库连接并严控写锁 | 多 Hub 写入或实测容量超限 |
| AW-004 | P0 仅受管非交互原生会话 | 已有 command/result 可关联；外部终端无可靠空闲边界 | 完成原生协议 writer/turn 协商 |
| AW-005 | 先 queue，再 steer | queue 可跨引擎实现，steer 依赖活跃回合与原生确认 | 某引擎独立完成可信 steer 合同 |
| AW-006 | 先现有线性协作，再 DAG schema 2 | 保留执行／验收链，降低并行恢复复杂度 | D 工作包全部合同与故障测试完成 |
| AW-007 | 保留 vanilla 模块与现有 UI 组件 | 目标能力无需全站换栈；大列表与多窗格性能单独验证 | 可证明的维护或性能瓶颈 |
| AW-008 | 独立实现上游行为 | 上游 AGPL 与本仓 MIT 存在许可边界 | 完成兼容许可决策后才讨论代码移植 |

## 8. 非目标与范围边界

P0 不支持向 PTY/stdin 注入输入、不排队回答权限问题、不解析 slash command 为控制、不跨会话迁移待发消息、不自动创建／切换账号、不自动重试执行失败。终止／隔离继续使用既有专用控制链。普通文本以原有 `append_user_turn` payload 校验为准。

P2 前不承诺自由 DAG、任意 Agent 网状自治或自动跨机重放。P3 前不承诺完整离线执行、所有原生壳或手机系统推送。交付范围由明确启用的能力和 [登记表](delivery.md#交付登记表) 决定。
