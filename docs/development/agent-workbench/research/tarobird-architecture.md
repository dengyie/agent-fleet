---
title: TaroBird 架构研究与 Agent Workbench 对照证据
updated: 2026-12-05
doc_type: research
authority: supporting
lifecycle: active
source_repository: https://github.com/cloveric/tarobird
source_commit: 3b9a62a04b87b6ea011a4563467da6dbad3e8b4b
---

# TaroBird 架构研究与 Agent Workbench 对照证据

入口：[Agent Workbench 开发文档](../README.md) · [架构对照与实施路线](../tarobird-comparison.md) · [来源记录](../references.md)。本文是固定上游快照的研究材料，Fleet 的当前实现和验收仍以这些项目文档及其对应代码、测试为准。

## 速读（当前有效 · 维护于 2026-12-05）

- **代码事实**：TaroBird 是每 Host 自持 Bot、原生引擎进程和状态的 ADE；普通输入由 Hub 持久化，再由 Bot Gateway 进入共享 Bridge 与 adapter。Relay 提供传输路径，不复制 Hub 的执行状态。证据：[入口](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/index.ts#L1)、[消息事务](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/store.ts#L1053)、[Bridge](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/bridge.ts#L554)、[RelayTunnels](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/relay/tunnels.ts#L42)。
- **代码事实**：当前同时存在定向 Bot 消息、群组协作、Legacy Agent Bus、Superagent 工单调度，以及新 Team work 图编排。新 Team work 已有 App 编排与 Hub headless runner；不能把旧 Agent Bus 的同 Host 限制泛化到整个产品。证据：[Team work 设计](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/docs/teamwork-design.md)、[Hub 接线](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/server.ts#L629)、[Legacy managedBot](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/agent-bus.ts#L417)。
- **代码事实**：并发有不同作用域：会话 Promise 队列、逻辑会话与原生 session 锁、可选共享文件 turn pool、dispatch 的每 Host 上限；图中的并行分支最终仍走这些底层入口。证据：[ChatQueue](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/chat-queue.ts#L7)、[Bridge 临界区](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/bridge.ts#L570)、[FileTurnPool](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/turn-pool.ts#L95)、[dispatch 配额](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/dispatch.ts#L807)。
- **代码事实**：Hub 重启把中断的 headless Team work run 标记 failed；Watch 依赖活跃 App session。停止 Team work 只停止后续 handoff，已被 Bot 接受的工作可以继续。未知执行结果、网络 ACK 与物理停止不能互相替代。证据：[中断标记](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork.ts#L295)、[stop](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork-runner.ts#L115)、[执行边界](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/docs/teamwork-design.md)。
- **设计推断**：Fleet 最值得借鉴的是持久身份、入口共用、方向授权、回执分层和 fail-closed 恢复；上游的 run JSON、消息完成或 review 文本，不足以证明 Fleet schema-2 fixed-test 的执行资格、物理停止或预算结算。

## 1. 研究基线、方法与可信度

固定基线为 [`3b9a62a04b87b6ea011a4563467da6dbad3e8b4b`](https://github.com/cloveric/tarobird/tree/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b)，GitHub API 查询时 main 指向此 SHA，commit 时间 `2026-12-05T05:03:15Z`。它是本研究的源码基线；后续 main 变化不改变本文证据。

| 项目 | 直接观察 | 证据与限制 |
|---|---|---|
| 包版本、运行时 | `1.7.0`，Node `>=22.12.0`，Hub schema `29` | [package.json](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/package.json)；是源码配置，未证明对应二进制已发布或部署。 |
| 获取方式 | grok-search `fetch.js` 读取 GitHub 入口；GitHub repository/commit/tree API 固定 SHA；raw URL 获取精选文本 | [repository API](https://api.github.com/repos/cloveric/tarobird)、[commit API](https://api.github.com/repos/cloveric/tarobird/commits/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b)、[完整 tree API](https://api.github.com/repos/cloveric/tarobird/git/trees/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b?recursive=1)。tree `truncated=false`。 |
| 本轮材料 | 79 个固定 SHA 文本文件，共 3,430,598 bytes；逐一计算 Git blob SHA-1，与 tree 的 blob identity 全部相符 | 临时只读研究缓存 `/tmp/tarobird-architecture-research/source/`，持久证据为本文的固定 GitHub URL。没有下载全仓、媒体或依赖。 |
| 仓库大小 | API `size=216585` KB | API 字段用于下载范围判断，不代表本轮获取字节；未 clone 大仓。 |
| 树规模 | `src/` 723、`client/` 2576、`tests/` 886、`docs/` 933、`scripts/` 115 个 blob；其中 `tests/` 下 811 个 `.test.ts` | 文件数量不是测试用例数量，也不是通过率或质量评分。 |
| 验证范围 | 阅读实现、协议、测试断言和 CI 定义，核验源码身份、链接目标与 UTF-8 编码 | 未运行上游全套测试、真实模型、移动设备、跨云部署或性能压测；不声称运行验收通过。 |

本文标记含义：**代码事实**可由固定文件与符号直接观察；**文档声明**是上游对预期行为、历史验收或产品范围的描述；**设计推断**是对 Fleet 的建议，需要本仓独立实现与验证。测试源码仅证明它定义了对应行为断言，不证明本轮执行通过。

`docs/architecture-notes.md` 已说明旧 Telegram/Lark transport 退役，但仍保留 Telegram flow、历史实例 `~/.cctb/`、旧 delivery 改进建议等背景。`docs/client/architecture.md` 也含早期 single-identity 限制段。当前接线以 `src/index.ts`、Hub server、Team work 实现和固定协议为准，不把历史段落当作现行开放问题。证据：[architecture-notes](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/docs/architecture-notes.md)、[client architecture](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/docs/client/architecture.md)、[当前入口](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/index.ts)。

## 2. 目录、模块边界与执行 authority

| 区域 | 责任与主要符号 | 直接证据 |
|---|---|---|
| `bin/`、`src/index.ts`、`src/host-cli/` | CLI dispatcher 选择 host、desktop-host、hub、gateway、relay、gdocs、search-mcp；缺省进入 Host CLI | [main()](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/index.ts#L5)；Team work CLI 使用已有 LocalHostClient 合同：[teamwork CLI](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/host-cli/teamwork.ts)。 |
| `src/hub/` | Host 数据库、认证、消息与投递、Bot 进程监管、网络授权、协作工单、附件、backup | [HubServer 装配](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/server.ts#L509)、[HubDatabase](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/database.ts#L14)、[BotManager](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/bot-manager.ts#L260)。 |
| `src/gateway/` | 每 Bot worker；连接 Hub `/instance`，持久 RPC outbox、收据、队列 pull、共享 Core 的 App surface adapter | [worker](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/gateway/worker.ts#L32)、[service](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/gateway/service.ts#L73)、[GatewayTransport](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/gateway/transport.ts#L103)。 |
| `src/core/`、`src/runtime/` | 共享命令/消息处理、运行上下文、会话映射、Bridge、会话排队、权限、恢复及用量 | [createCoreServiceRuntime](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/core/runtime.ts#L222)、[createBridgeDependenciesForConfig](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/core/engine-factory.ts#L748)、[Bridge](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/bridge.ts#L261)。 |
| `src/codex/` | 名称保留历史，但承载多 engine adapter；channel-neutral `CodexAdapter` + 可选原生 capability | [CodexAdapter](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/codex/adapter.ts#L639)、[createAdapter](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/core/engine-factory.ts#L534)。 |
| `src/state/` | Bot 文件状态、原子 JSON、文件锁、session/usage/audit；另有 Board SQLite | [JsonStore](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/state/json-store.ts#L23)、[SessionManager](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/session-manager.ts)、[state-model](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/docs/state-model.md)。 |
| `src/client-protocol/` | Zod schema、传输与持久化共享类型，包括消息、queue、dispatch、Team work | [Team work 协议](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/client-protocol/teamwork.ts)、[Legacy Agent Bus 协议](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/client-protocol/agent-bus.ts)。 |
| `client/`、`web/` | React UI、IndexedDB、连接与 native shells；Team work App orchestrator | [client package](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/client/package.json)、[runtime-manager](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/client/src/teamwork/runtime-manager.ts)、[client architecture](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/docs/client/architecture.md)。 |
| `src/relay/` | 独立 tunnel/relay transport；不成为 Bot/session 数据库 owner | [RelayServer](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/relay/server.ts#L32)、[RelayTunnels](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/relay/tunnels.ts#L43)。 |

**代码事实**：普通授权输入路径以 `Bridge.handleAuthorizedMessage()` 汇聚，但 Bridge 还暴露 native goal、steering、side-session、task control 等独立 capability。应把它理解为共享执行边界，不断言所有 engine side effect 都只能经一个函数。证据：[普通 turn](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/bridge.ts#L554)、[controlNativeInput](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/bridge.ts#L1048)、[stopTask](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/bridge.ts#L1170)、[openSideSession](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/bridge.ts#L1186)。

## 3. 普通输入、队列与结果链路

```mermaid
flowchart LR
  C[App / 已认证客户端] --> H[HubStore 消息事务]
  H --> D[(messages / deliveries / events)]
  D --> Q[HubPromptQueue claim / take]
  Q --> G[Bot Gateway worker]
  G --> CQ[Core ChatQueue]
  CQ --> B[Bridge 会话临界区]
  B --> P[可选 FileTurnPool]
  P --> A[Engine adapter / 原生 CLI]
  A --> E[事件 / 回复 / 回执]
  E --> O[Gateway durable outbox]
  O --> H
  H --> C
```

此图表达职责顺序；实际 pull 是先占据 Core 会话队列位置，轮到它时才 `take` 最新的 Hub 队头，不提前冻结用户仍可编辑的输入。证据：[Gateway onQueue](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/gateway/service.ts#L154)、[take](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/prompt-queue.ts#L296)。

1. **消息入库事实**：`HubStore.sendMessage()` 持有数据库事务调用 `sendMessageInTransaction()`；按 `author_id + client_msg_id` 查询已有消息，验证会话、引用、附件与目标后写 message、attachment links、recipient deliveries 和 event。事件在提交后发出。证据：[sendMessage](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/store.ts#L1053)、[duplicate lookup](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/store.ts#L1095)、[目标投递](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/store.ts#L1226)、[emitCommitted](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/store.ts#L1296)。
2. **可变队列事实**：`HubPromptQueue.mutate()` 使用 requestId/payload hash 和 revision，edit/reorder/pause/cancel 与 dispatch fence 共用事务。`take()` 将输入标记 dispatched；ACK 丢失仍保持 fence，由原投递 replay 恢复，不再次取下一条。能力受 worker/engine、direct single-Bot conversation 等条件限制。证据：[mutate](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/prompt-queue.ts#L79)、[managed eligibility](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/prompt-queue.ts#L266)、[take](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/prompt-queue.ts#L294)。
3. **worker 接线事实**：Gateway 在取输入前调用 `bridge.canStartQueuedTurn()` 检查未决 native stop/执行 fence；ENOSPC 可先等待存储恢复；queue task 只保留执行顺序，正文仍来自 Hub 最新队头。证据：[onQueue](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/gateway/service.ts#L154)、[Bridge queued-turn gate](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/bridge.ts#L1017)。
4. **执行事实**：Bridge 先授权，再在逻辑 conversation 锁中 resolve session、调用 engine、处理 session event 并 rebind；原生 session 锁与 ownership 包住 recovery，turn pool 按每次 attempt 获取容量。证据：[handleAuthorizedMessage](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/bridge.ts#L554)、[sendUserMessage/rebind](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/bridge.ts#L700)。
5. **收据事实**：Gateway 的 journal 在发送前写入；同请求 reconnect replay。`GatewayReceipts` 在操作前写 `running`，完成后写结果；新进程遇到未完成 operation 返回 `operation_interrupted`，不会默认重做命令或 approval。只有明确 provider-idempotent 的通知可选择有界重试。证据：[enqueue/outbox](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/gateway/transport.ts#L473)、[perform](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/gateway/receipts.ts#L47)。
6. **完成事实**：Hub `delivery.ack` 与 `delivery.fail` 更新投递、queue、Agent Bus、group 协作状态再安排下一轮。投递 ACK、run 完成、原生 task/child 完成分别有各自数据；不能把单一 HTTP/WebSocket response 当作 engine 完成。证据：[delivery ack/fail](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/server.ts#L2574)、[Codex exact turn completion](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/codex/app-server-adapter.ts#L2605)。

## 4. 并发、锁与资源作用域

| 层次 | 代码事实 | 容量与边界 | 证据 |
|---|---|---|---|
| Core 会话队列 | `ChatQueue` 以 key 维护 Promise tail、pending task IDs、generation 和 pause | 同 key 串行；不同 key 可并行；进程内派生队列，不能承担 durable business truth | [enqueue/cancel](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/chat-queue.ts#L36)。 |
| Bridge 逻辑与 session 锁 | 会话 resolve → turn → rebind 在同一临界区；另锁实际 session 并保留 ownership | 解决 chat/cron 与同 native session 的竞态；作用域锁和原生 CLI 的 writer lock 不等价 | [scopeLockId](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/bridge.ts#L570)、[session ownership](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/bridge.ts#L700)、[turn-lock](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/turn-lock.ts)。 |
| FileTurnPool | 文件 mutex 内计算 live leases，写 PID/更新时间/会话 metadata，heartbeat 续约 | `TAROBOT_MAX_CONCURRENT_TURNS` 优先，兼容旧 env；未设置、0/off/none/disabled 等禁用池；共享同一路径才共享容量 | [resolveMaxConcurrentTurns](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/core/engine-factory.ts#L521)、[装配](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/core/engine-factory.ts#L759)、[run/renew/tryAcquire](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/turn-pool.ts#L119)。 |
| Pool 异常 | 不可信、损坏或 unsafe path 拒绝池化 turn并保留文件 | live 判定包含更新时间窗口和 PID alive；这是 admission lease，不是 task physical-stop proof | [TurnPoolStateError](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/turn-pool.ts#L70)、[isLeaseAlive](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/turn-pool.ts#L358)。 |
| 本地 Bus HTTP | loopback listener、bearer secret、peer/depth 校验、256 KiB body、8 个活跃 talks | HTTP 并发上限只控制 bus handler；断连 abort 不能撤销已经产生的原生副作用 | [bus-server](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/bus/bus-server.ts#L58)、[bus protocol](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/docs/bus-protocol.md)。 |
| Superagent dispatch | 每 Host `maxConcurrent`，分支并行；在线、授权、engine、health、quota/capacity、load/preference 共同决定候选 | remote uncertain-start 仍计入 pending/occupied；没有变成 distributed lock 或跨 Host shared DB | [dispatch slots](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/dispatch.ts#L807)、[remote reserve](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/dispatch.ts#L910)、[evaluateNodeForEngine](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/dispatch-planner.ts#L65)。 |
| Team work 图并行 | root 与 ready downstream 使用 `Promise.all`；`activeNodes`、execution count、edge rounds 限制重复/循环 | 协议最多 32 nodes / 96 edges；review edge `maxRounds` 1–5；图 runner 没有统一 `maxParallel` 字段，上游 native/dispatch 容量需分别理解 | [schema](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/client-protocol/teamwork.ts#L10)、[runNode](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork-runner.ts#L585)、[ready/downstream](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork-runner.ts#L720)。 |

**设计推断**：Fleet 可以复用这种“串行 scope + 明确容量 owner”的分层思路，但不应将可选全机文件池或图的 Promise 并行直接替代原 Node lease、workflow budget、parent-child capability 与 physical-stop authority。

## 5. 协作与任务编排：五类机制分别研究

### 5.1 定向 Bot 消息与跨 Host 通信

**代码事实**：`BotMessages` 的 source/target identity、passport、request memo、grant 和审计使用 Hub 存储。Host auth 对 passport/reply 签名，PrivateNetwork 验证 network authority manifest、活跃 peer/revocation。加入私网并不自动得到某 Bot 的方向授权。证据：[BotMessages grant](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/bot-messages.ts#L230)、[allowed](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/bot-messages.ts#L404)、[签名方法](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/auth.ts#L90)、[requireMessagePeerInTransaction](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/private-network.ts#L268)、[verifyMembership](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/private-network.ts#L286)。

**代码事实**：授权方向是 `(sourceHost public key, sourceBot, targetBot)`；本机与跨机都有 revision、owner proof 和撤销。App Team work 的签名 handoff 在接收方创建 message/delivery 的事务里再次验证每个 incoming edge 与 target membership。证据：[cross-host grants update](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/bot-messages.ts#L379)、[Team work admission recheck](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/bot-messages.ts#L516)。反向问上游 Bot 是另一方向，需要单独授权：[Team work 设计的执行边界](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/docs/teamwork-design.md)。

**代码事实**：`botMessageInputClientId()` 从 sourceKey/sourceBot/requestId 派生输入 identity；传输模块与协作状态模块分开。证据：[稳定输入 ID](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/bot-messages.ts#L40)、[bot-message-transport](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/bot-message-transport.ts)。这支持保持原 request 身份的恢复，不表示所有外部工具都是 exactly-once。

### 5.2 群组与跨 Host group

**代码事实**：Hub 消息事务冻结本地 targets 与远端 group recipient keys，另记 `group_remote_questions`；`GroupCrossHost` 处理签名远端成员、问题与迟到回复。它属于共享会话/群组协作模型，不是 Legacy Agent Bus 的 workflow 定义。证据：[group recipients / remote questions](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/store.ts#L1226)、[group-cross-host](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/group-cross-host.ts)。

**设计推断**：Fleet 的 group UI、delegation 与 DAG step 应共享来源可见与方向授权的思路，但群组内出现一个回答不能自动满足 DAG leaf 的固定 artifact/receipt 合同。

### 5.3 Legacy Agent Bus：Host 管理的 coordinator workflow

**代码事实**：`HubAgentBuses.start()` 在事务里检查 workspace revision、active run、所有 participant、coordinator worker capability；保存定义快照与 queued run，并在同事务将 coordinator 输入加入普通 message/delivery queue。所有 participant 经 `managedBot()` 限定为本 Host 的 managed Bot，record chat 必须是 owner 的 direct single-Bot chat。证据：[start](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/agent-bus.ts#L131)、[managedBot/checkParticipant](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/agent-bus.ts#L417)。

**代码事实**：Gateway `observeAgentBusRun()` 不新建 scheduler；包装现有运行 context/delegate，报告 run/stage，检查目标属于该 run，先持久完成报告再 ACK 原输入。`handleCrewCoreWorkflow()` 有研究、分析、写作、review 与有界修订；不能把它概括为任意通用 DAG。证据：[observeAgentBusRun](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/gateway/agent-bus.ts#L37)、[terminal report](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/gateway/agent-bus.ts#L151)、[crew](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/core/shared/crew-workflow.ts#L246)、[review loop](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/core/shared/crew-workflow.ts#L716)。

**代码事实**：pending/undispatched 可在 queue 事务取消；coordinator ACK 但无终结 report 会结为 interrupted / `agent_bus_result_unconfirmed`，不会宣告 workflow 成功。证据：[stop](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/agent-bus.ts#L156)、[settleInTransaction](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/agent-bus.ts#L500)。

### 5.4 Superagent / dispatch：工单、路由与 uncertain remote start

**代码事实**：`HubDispatch` 与 remote dispatch 已由 HubServer 装配。`dispatch_tickets`、`dispatch_requests`、`remote_dispatch_tickets` 持久化 ticket/request/attempt/目标信息，接收端 remote uniqueness 绑定 source key、source Bot 与 remote request ID。证据：[server 装配](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/server.ts#L521)、[DB tables](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/database.ts#L667)、[remote module](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/dispatch-remote.ts)。

**代码事实**：路由先排除 disabled/offline/unauthorized/manual-only/engine 不可用，再按 quota/health、preference、slot ratio、CPU/free memory/latency 评分。`force` 能跳过特定 health/quota 检查，不消除其余身份和容量条件。证据：[evaluateNodeForEngine](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/dispatch-planner.ts#L65)。

**代码事实**：跨 Host start 请求在发 RPC 前保留 durable uncertain marker；相同 remote request identity 才能重试，pause/cancel 意图保存在 marker 内。read-only 404 不能清掉 uncertain start；status/stop 与 same-request replay 用于对账，未知执行占据容量。证据：[remote reservation](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/dispatch.ts#L910)、[pause/cancel intent](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/dispatch.ts#L1480)、[reconcile](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/dispatch.ts#L1558)、[404 语义](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/dispatch.ts#L1719)。

**设计推断**：这为 Fleet 的 lost ACK/no-start/stop intent 测试提供成熟参考，但它的 ticket 状态不能作为 Fleet 的 authenticated terminal receipt 或 usage settlement 证明。

### 5.5 新 Team work：App 与 Hub 两个运行 owner

| 项目 | 当前代码事实 | 证据 |
|---|---|---|
| 图合同 | node 绑定 Host/Bot/conversation；handoff/broadcast/merge/review_loop；merge `all`/`any`；manual/watch；question policy | [teamwork schema](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/client-protocol/teamwork.ts#L40)。 |
| 持久化 | `teamwork_workflows` 保存 owner/revision/config；`teamwork_runs` 保存 run JSON、status、headless、retry claim；同 workflow 排他 active run | [DB](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/database.ts#L696)、[admitRun](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork.ts#L173)、[requireNoActiveRun](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork.ts#L286)。 |
| Hub manual runner | `HubTeamworkRunner.start()` 先 admit，然后注册 AbortController 并执行图；已接 CLI/REST，App 关闭不结束 Hub 进程中的 runner | [start](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork-runner.ts#L98)、[REST](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/server.ts#L4662)、[CLI](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/host-cli/teamwork.ts)。 |
| App runtime | App-global manager 管理 orchestrator/session，不随 canvas unmount 丢失；终态 snapshot 有 IndexedDB outbox，重连按匹配 owner replay | [runtime-manager](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/client/src/teamwork/runtime-manager.ts#L35)、[run-outbox](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/client/src/teamwork/run-outbox.ts#L39)、[storage](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/client/src/teamwork/storage.ts)。 |
| 分支执行 | incoming deliveries、edge rounds、activeNodes、pending merge 集合；root 与 ready downstream 并行；review approved 文本能提前退出有界 review | [executeRun/runNode](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork-runner.ts#L585)、[downstream readiness](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork-runner.ts#L720)。 |
| 精确结果关联 | local runner 查询指定 Bot、conversation、`reply_to=本节点 input message`，并检查 delivery outcome、active scoped cards 和 pending approval | [runLocalNodeTurn](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork-runner.ts#L186)、[poll SQL](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork-runner.ts#L226)。 |
| 附件 | same Host conversation copy；跨 Host 用签名 BotMessages download/create/chunk/complete，检查 offset/size/hash | [importRemoteReplyFile](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork-runner.ts#L143)、[cross-host transfer](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork-runner.ts#L328)。 |
| headless 跨机限制 | 远端节点必须有单一 local source Bot；多个 incoming local source 不同则拒绝；远端 reply attachment 再转发给另一远端目前拒绝 | [cross_host_source_bot_required / unsupported forwarding](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork-runner.ts#L649)。 |
| 自动问答 | 仅 exact TeamworkTurn input 附加 policy；不由正文 marker 授权；headless 本机将 upstream_resolve 规范为 auto_resolve，含歧义/开放问题仍交 owner；跨机 headless 不借本机自动权限 | [turn policy](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork-runner.ts#L630)、[外部 message 过滤](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/server.ts#L1195)、[设计说明](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/docs/teamwork-design.md)、[相关断言](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/teamwork-protocol-and-questions.test.ts#L159)。 |
| stop | durable run status 改 stopped，abort 图 controller；不向每个 accepted Bot turn 发送物理停止证明 | [stopRun](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork.ts#L236)、[runner stop](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork-runner.ts#L115)。 |
| restart | startup/shutdown 令 headless running run 失败；在途节点/边标 `teamwork_hub_interrupted` | [interruptHeadlessRuns](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork.ts#L295)、[server startup](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/server.ts#L918)、[shutdown](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/server.ts#L1013)。 |
| snapshot 顺序 | sequence/retry claim/status fence 拒绝旧 snapshot 复活 stopped/completed run；failed node retry 单独 CAS claim | [claimRetry](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork.ts#L210)、[saveRun](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork.ts#L254)。 |
| 记录留存 | detail view 与 retention 分离；active 保留，finished 最近 50；保留 ID 相同但 goal 改变冲突 | [admit idempotency](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork.ts#L176)、[writeRun prune](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork.ts#L326)、[设计恢复章节](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/docs/teamwork-design.md)。 |

**边界事实**：Hub manual run 可越过 App 关闭，但不能越过 Hub 重启自动续跑；App Watch 离开画布可继续，但 App session 结束后不再转发离线消息。可保存 run history/snapshot 不等于已建立 durable execution checkpoint。证据：[设计的 Execution and recovery / boundaries](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/docs/teamwork-design.md)、[headless interrupt](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork.ts#L295)。

## 6. 引擎配置、会话与隔离

**代码事实**：`createAdapter()` 按 engine/capability 选择 Codex app-server 或 process、Claude streaming、Kimi ACP、DeepSeek supervised harness、Antigravity ACP/process、Pi RPC、OMP RPC/custom ACP。`CodexAdapter` 保留可选 steer、native input、history、task、side-session 等接口，UI 不应假定各 engine 等效。证据：[factory](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/core/engine-factory.ts#L534)、[adapter contract](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/codex/adapter.ts#L639)。

**代码事实**：Codex app-server 通过 RPC 管理 thread/turn，并以响应/事件 identity 区分 turn-start、steer、complete、child 生命周期。失败说明内也区分 engine 拒绝响应与传输未应答。证据：[CodexAppServerReplyError 说明](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/codex/app-server-adapter.ts#L173)、[pending turn identity](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/codex/app-server-adapter.ts#L326)、[turn/completed](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/codex/app-server-adapter.ts#L2605)。

**代码事实**：Bot state/workspace 可独立，但原生 auth/config home 可能共享；factory 处理 Claude 配置迁移与各 engine 环境。原生 thread writer lock 被其他 App 持有时，诊断读取 lsof/ps，不删除 lock 文件或误称重启 Bot 可解除外部 holder。证据：[engine environment](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/core/engine-factory.ts#L467)、[Claude migration](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/core/engine-factory.ts#L416)、[thread-writer-lock](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/codex/thread-writer-lock.ts#L1)。

**设计推断**：这是 Bot logical isolation，不是 OS sandbox；本轮没有找到可支持“所有 Bot 默认具备 cgroup/namespace/网络隔离”的证据。Fleet 的 Linux fixed-test qualification 仍需自己的可核验进程域/来源/凭据证明。

**代码事实**：Hub defaults 是 `127.0.0.1`、private listener、8788 与 worker port 8789；public listener 明确要求 TLS，legacy single relay 与 relays 配置互斥。证据：[hubConfigSchema](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/config.ts#L23)。配置端口本身不证明部署时监听地址或安全验收。

## 7. 持久化、故障恢复与备份

| 故障/状态 | 持久事实与恢复动作 | 代码证据 | 不能推导 |
|---|---|---|---|
| Hub DB 写入 | SQLite WAL、foreign keys、FULL synchronous、busy timeout；`BEGIN IMMEDIATE`，serial tail，COMMIT/ROLLBACK | [open pragmas](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/database.ts#L48)、[transaction](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/database.ts#L292) | 多 Host shared database、共识、自动 runtime failover。 |
| Bot 文件写入 | JsonStore temp 写、fsync、rename、directory sync，schema downgrade guard、私有权限 | [JsonStore.read/write](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/state/json-store.ts#L30) | 多个 JSON 与 SQLite 之间自动形成原子事务；caller 仍需 mutex/ownership。 |
| Gateway socket 丢失 | 原 journal request ID 重连 replay；queue take 已 fence 的输入走原收据恢复 | [replay](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/gateway/transport.ts#L267)、[takeQueued](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/gateway/transport.ts#L445) | engine task 可安全重跑。 |
| operation 进程崩溃 | `running` receipt 返回 `operation_interrupted`，默认不重新调用副作用 | [GatewayReceipts.perform](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/gateway/receipts.ts#L47) | “没收到结果”表示原操作未执行。 |
| engine transient error | 只有 `EngineRetryableError` 的 confirmed native retry receipt 可进入 recovery；10 分钟窗口/退避；保留同会话，continue 使用续作说明并避免重做完成工作；retry 前重读 budget/config | [recoverEngineTurn](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/engine-recovery.ts#L58)、[Bridge retry](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/runtime/bridge.ts#L700)、[beforeRetry](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/core/engine-factory.ts#L764) | 任意 timeout/断连可 blind retry；模型遵守续作提示等于外部副作用 exactly-once。 |
| Bot worker crash | Hub 持有 fork child；异常 exit 退避重启，近期多次失败改慢探测；有 PID 的 IPC error 不释放仍活 child ownership | [fork](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/bot-manager.ts#L574)、[exit/backoff](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/bot-manager.ts#L608) | 所有 native child 已物理停止或所有 tool side effect已回滚。 |
| Team work Hub crash | headless running→failed，原 message/节点信息用于 owner 检查，未自动续调度 | [interruptHeadlessRuns](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/teamwork.ts#L295) | durable checkpoint/resume。 |
| remote dispatch ACK 不明 | durable uncertain start/stop intent；same-request reconciliation；原 slot保持占用 | [uncertain reserve](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/dispatch.ts#L910)、[reconcile](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/dispatch.ts#L1558) | 404 或 lease 时间证明 no-start。 |
| App cache / delta gap | 文档定义 IndexedDB message/cursor 同事务；snapshot staging、outbox/draft 保留，wrong base不推进 cursor | [client architecture](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/docs/client/architecture.md)、[storage](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/client/src/storage.ts) | 本轮真实断网/移动平台测试通过。 |
| 多 relay 路径 | 每 tunnel独立；相同 Hub pinned identity、消息 ID、游标与 upload receipts 保持 | [RelayTunnels](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/relay/tunnels.ts#L42)、[连接实现](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/client/src/connection.ts)、[client architecture](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/docs/client/architecture.md) | Hub进程、执行工作区或数据库 replica failover。 |

**代码事实**：`backupHubState()` 是离线快照：获取 Host 和 Bot instance locks，工具不会向 live service 发停止请求，也不能强抢仍由 live service 持有的锁；通过只读 DB `VACUUM INTO` 一致快照，逐文件 hash/size manifest，检查 DB integrity、Bot key 与附件。`engineStateIsExternal:true`、externalPaths/unmanagedBots 明确标注外部依赖。证据：[manifest schema](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/state-backup.ts#L26)、[backup](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/state-backup.ts#L184)。

**代码事实**：`restoreHubState()` 只允许 manifest 原路径，校验 payload、逐文件 copy/hash、state与attachments，使用 `restore.incomplete.json` 防止部分恢复被启动，失败树保留/隔离后处理。证据：[restore](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/src/hub/state-backup.ts#L246)。恢复限制是保存原生 session/workspace identity 的设计取舍，不能当成“任意路径或任意机器恢复”。

**设计推断**：Fleet 备份可以借鉴“一致 DB + manifest + external dependencies + fail-closed restore”，但其 fixed-test backup还需要 cross-owner/generation/command/outbox/source bundle/terminal/settlement闭包；仅文件 hash 与 SQLite quick_check 不能证明这些 execution authority。

## 8. 测试与运行入口：有哪些证据，未证明什么

| 覆盖面 | 已阅读测试中的具体断言 | 文件与定位 |
|---|---|---|
| 队列并发/重启 | edit 对 claim竞态、CAS、lost mutation ACK、Gateway running receipt恢复不重跑、pending order/cancel保留 | [hub-prompt-queue.test.ts](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/hub-prompt-queue.test.ts#L89)、[claim race](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/hub-prompt-queue.test.ts#L192)、[Gateway restart](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/hub-prompt-queue.test.ts#L372)。 |
| Legacy Agent Bus | managed participant/CAS、原子 start、coordinator输入身份、completed snapshot保留、缺 terminal report interrupted | [hub-agent-bus.test.ts](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/hub-agent-bus.test.ts#L252)、[start](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/hub-agent-bus.test.ts#L295)、[unconfirmed](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/hub-agent-bus.test.ts#L502)。 |
| Team work 协议与运行 | graph validation、正文不能授自动问答、exact Bot/input replies、draft 后 runtime limit应失败、Hub-to-Hub签名/附件、diamond merge/review round | [policy](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/teamwork-protocol-and-questions.test.ts#L159)、[reply identity](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/teamwork-protocol-and-questions.test.ts#L332)、[cross-host](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/teamwork-protocol-and-questions.test.ts#L644)、[diamond](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/teamwork-protocol-and-questions.test.ts#L848)。 |
| Team work snapshots/retry | startup/shutdown headless中断而保留 App执行；单 active run；two-device retry claim；旧 snapshot不能复活 stopped | [teamwork-run-snapshots.test.ts](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/teamwork-run-snapshots.test.ts#L48)、[headless](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/teamwork-run-snapshots.test.ts#L80)、[retry claim](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/teamwork-run-snapshots.test.ts#L192)。 |
| App recovery outbox | 只对匹配 reconnected owner replay；保留最新 terminal snapshot和 retry claim；Hub确认 stopped后撤旧写 | [teamwork-client-run-recovery.test.ts](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/teamwork-client-run-recovery.test.ts#L94)。 |
| remote dispatch | 两个 TLS Hub fixture、并行与artifact summary、grant不能升级dispatch、remote stop race、offline/配额/身份校验 | [hub-dispatch-cross-host.test.ts](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/hub-dispatch-cross-host.test.ts#L368)、[no escalation](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/hub-dispatch-cross-host.test.ts#L836)、[stop races](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/hub-dispatch-cross-host.test.ts#L1046)。 |
| turn pool | 长任务 heartbeat 保持 cap、abort清 wait metric、历史 lease兼容、私有权限、危险目录拒绝 | [turn-pool.test.ts](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/turn-pool.test.ts#L135)、[unsafe path](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/tests/turn-pool.test.ts#L327)。 |

**代码配置事实**：根 `npm test` 是 `vitest run`，posttest另跑 Node test；CI `source` job做 build、translation、`npm test -- --maxWorkers=2 --testTimeout=15000`、client build、standalone production packaging。CI另有隔离 native fixtures；client脚本列出 Playwright、Electron、native/mobile build。证据：[package scripts](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/package.json)、[CI](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/.github/workflows/ci.yml)、[Vitest exclusions](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/vitest.config.ts)、[client scripts](https://github.com/cloveric/tarobird/blob/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b/client/package.json)。

上述命令是上游定义的验证入口，本轮没有执行，没有查询或声称该 SHA 的 CI结果。两 TLS Hub测试仍是本地 fixture，不能证明真实 VPS、Tailscale、App Store、Windows发行或生产 SLA。

## 9. 对 Fleet 开发文档的可采纳对照

以下均为**设计推断/建议**，不自动改变 Fleet 当前 gate 或实现状态。

| 上游已见模式 | 可用于 Fleet 的设计问题 | Fleet应保留的 authority边界 |
|---|---|---|
| Hub editable queue 与 claim共事务、request/revision保留 | Q queue/promotion、lost ACK、用户编辑与派发竞态 | 原 item/Command/outbox和 operation token；未知执行不创第二命令。 |
| Adapter可选 native control 与 exact session/turn identity | N engine steering、interrupt、restart/history/fork | 各 provider实际 capability；expected turn、worker generation、account binding和 authenticated terminal evidence。 |
| 定向 grant + 接收方事务重验 | G delegation、跨 Node/Host handoff | actor/source context、目标 capability、父子预算、lease和撤销；私网可达性不授权执行。 |
| Team work App/Hub owner分开；Watch与headless restart区别 | C 多会话 canvas、后台编排、恢复产品语义 | 明确 run owner与生命周期；不能隐藏第二 scheduler或把snapshot当checkpoint。 |
| Legacy Bus coordinator快照与独立 stage report | D schema-2 workflow UI/trace | graph 定义、原 Task/Command、source pins、artifact publication和terminal/settlement事实分别保留。 |
| uncertain remote start保持slot与stop intent | Node claim/dispatch/recovery/stop | no-start和physical-stop必须由原execution authority证明；expiry/404不释放未知占用。 |
| DB快照、hash manifest、原路径restore与external依赖 | fixed-test backup闭包与原子恢复 | 历史generation/source bundle、authenticated receipt、budget/capability/lease完整性；restore后冻结/quarantine。 |
| 多路径只变transport，稳定message/cursor/upload IDs | O通知/断线与传输恢复体验 | 不改变execution host、resource owner或原request identity；不blind replay非幂等业务。 |

后续阅读应从本研究的固定源码链接定位，再核验 Fleet 原有 authority owner。架构相似、测试用例存在、README feature声明、截图演示和模型自述都不能相互替代。

## 10. 本轮记录与维护规则

- 2026-12-05：完成固定 SHA 目录、配置、Core/Gateway/Hub链路、并发、BotMessages/Legacy Bus/dispatch/Team work、持久化和恢复的源码研究；79文件 Git blob identity验证通过。
- 本文仅新增研究材料，未修改生产代码、安装依赖、启动上游产品或提交 Git。
- 更新上游结论时先冻结新SHA，再逐项核验代码与测试；旧固定链接保留为历史来源。尤其优先复查 Team work owner/checkpoint/stop、跨Hostgrant、dispatch uncertain state和引擎原生control合同。
