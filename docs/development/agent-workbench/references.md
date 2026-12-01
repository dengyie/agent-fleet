# 源码证据、研究范围与设计来源

> 维护于 2026-12-01。入口：[开发文档](README.md)。

## 基线与方法

- Fleet：[`a5011274f98e5ae149867c5dcf57113b15a96ee7`](https://github.com/dengyie/agent-fleet/tree/a5011274f98e5ae149867c5dcf57113b15a96ee7)。读取本机 Git 对象生成的独立源码快照，未以主目录旧 `f159108` 作为本轮能力基线。
- tarobird：[`516fea92dcda2930f8271ab8b03a65c98b900728`](https://github.com/cloveric/tarobird/tree/516fea92dcda2930f8271ab8b03a65c98b900728)。通过公开树与选定源文件研究实现、协议、文档、测试，不下载完整大仓库。
- 版本查询时两个仓库 main 均指向上述 SHA。未来实施前重新确认基线，冻结新 SHA 并检查本设计接点是否变化。
- 本文的“已有”指源码接通且有相应测试／文档证据；真实部署与模型验收另列。没有运行 tarobird 全套依赖、真实 Agent 或移动客户端。

## 对照证据

| ID | 已核验结论 | Fleet 固定引用 | tarobird 固定引用 |
|---|---|---|---|
| E01 | Fleet busy 时移除直接追加权限；上游有可变待发队列 | [session_access.py](https://github.com/dengyie/agent-fleet/blob/a5011274f98e5ae149867c5dcf57113b15a96ee7/hub/domain/session_access.py#L59) | [prompt-queue.ts](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/hub/prompt-queue.ts#L72) |
| E02 | 原消息 token 已绑定操作者、会话、正文与原 command | [session_service.py](https://github.com/dengyie/agent-fleet/blob/a5011274f98e5ae149867c5dcf57113b15a96ee7/hub/application/session_service.py#L833) | [queue protocol](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/client-protocol/prompt-queue.ts) |
| E03 | 多 CLI resume；Agy 已有 ACP；上游支持原生持续控制 | [native_resume.py](https://github.com/dengyie/agent-fleet/blob/a5011274f98e5ae149867c5dcf57113b15a96ee7/tools/adapters/native_resume.py#L76)、[agy_runtime.py](https://github.com/dengyie/agent-fleet/blob/a5011274f98e5ae149867c5dcf57113b15a96ee7/tools/providers/agy_runtime.py#L253) | [adapter.ts](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/codex/adapter.ts#L572)、[engine-factory.ts](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/core/engine-factory.ts) |
| E04 | Fleet 单 Workflow 最多 8 步且严格线性 | [contract.py](https://github.com/dengyie/agent-fleet/blob/a5011274f98e5ae149867c5dcf57113b15a96ee7/fleet_core/workflow/contract.py#L297)、[coordinator](https://github.com/dengyie/agent-fleet/blob/a5011274f98e5ae149867c5dcf57113b15a96ee7/hub/application/workflow_coordinator.py#L255) | [Agent Bus protocol](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/client-protocol/agent-bus.ts) |
| E05 | Agent Bus 仍要求本 Host 管理的 Bot | 同 E04，Fleet 已有跨节点执行底座 | [managedBot gate](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/hub/agent-bus.ts#L417) |
| E06 | 两边都有路由；上游增加原生额度与负载评分 | [capability_router.py](https://github.com/dengyie/agent-fleet/blob/a5011274f98e5ae149867c5dcf57113b15a96ee7/hub/application/capability_router.py#L104) | [dispatch-planner.ts](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/hub/dispatch-planner.ts#L65) |
| E07 | 上游实际已装配跨 Host dispatch，README 滞后 | 不据上游宣传改写 Fleet 现状 | [dispatch.ts](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/hub/dispatch.ts#L825)、[server.ts](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/hub/server.ts#L477) |
| E08 | Fleet 主助手已有跨 VM 会话工具；上游有定向授权 | [agent_session_service.py](https://github.com/dengyie/agent-fleet/blob/a5011274f98e5ae149867c5dcf57113b15a96ee7/hub/application/agent_session_service.py#L36) | [bot-message-grants.ts](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/client-protocol/bot-message-grants.ts#L24) |
| E09 | Fleet 是单 tab 恢复 journal；上游跨中断保存 cache/cursor/draft/outbox | [service.js](https://github.com/dengyie/agent-fleet/blob/a5011274f98e5ae149867c5dcf57113b15a96ee7/frontend/assets/views/agent-chat/service.js#L76) | [client architecture](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/docs/client/architecture.md#L39) |
| E10 | 上游通用多窗格；Fleet Muse 已有并排，不应说全项目没有 | [Muse workspace](../../platform/muse-workspace.md) | [ADHD board](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/docs/client/adhd-board-2026-10-17.md#L29) |
| E11 | Fleet 有 command-bound 工作区结果；上游批注基于工具编辑回执，shell 捕获可能不全 | [native API](https://github.com/dengyie/agent-fleet/blob/a5011274f98e5ae149867c5dcf57113b15a96ee7/docs/native-session-api.md#L620) | [run diff](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/docs/client/run-diff-2026-10-20.md#L15) |
| E12 | Fleet 交付区分 execution/validation/acceptance | [workflow_evidence.py](https://github.com/dengyie/agent-fleet/blob/a5011274f98e5ae149867c5dcf57113b15a96ee7/hub/domain/workflow_evidence.py#L88) | 参考工单流程，保留 Fleet 更明确的证据状态 |
| E13 | 上游通知发送前复验已读、静音、撤销和偏好 | [Fleet 通知提案](../../testing/browser-notification-proposal.md)，仍不能当通用 push 已实现 | [push worker](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/hub/push/worker.ts#L14) |
| E14 | 同库 command 事务已有可复用模式 | [Supervisor enqueue](https://github.com/dengyie/agent-fleet/blob/a5011274f98e5ae149867c5dcf57113b15a96ee7/hub/application/supervisor_service.py#L248)、[provider repository](https://github.com/dengyie/agent-fleet/blob/a5011274f98e5ae149867c5dcf57113b15a96ee7/hub/infrastructure/provider_account_repository.py#L71) | 采用本仓成熟链路独立实现 |

## 本轮已有验证记录

在 Fleet 固定快照执行过：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_agent_capability_layers.py \
  tests/test_session_access_consistency.py \
  tests/test_workflow_contract.py \
  tests/test_capability_router.py \
  tests/test_workflow_coordinator.py -q -p no:cacheprovider
```

结果：`255 passed in 6.30s`。这支持当前权限、线性流程与路由判断，不代表新增队列实现、全套回归、跨平台运行或上线验收。本轮文档的链接、编码与知识库治理检查单独记录在交付说明中。

## 研究限制与许可

未对 tarobird 性能、所有安全路径、全部平台和实际用户体验做全面审计。其大文件数量、功能数量或 README 宣传均不能直接作为实现质量排序依据。后续实施只复用已解释清楚的不变量，独立设计测试。

tarobird `package.json` 标注 [AGPL-3.0-only](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/package.json#L6)，Fleet [MIT](../../../LICENSE)。本规格记录产品行为、边界和独立方案；不包含上游实现移植。许可评估与实现验收是不同工作，不能用“参考项目”绕过源码复用义务。
