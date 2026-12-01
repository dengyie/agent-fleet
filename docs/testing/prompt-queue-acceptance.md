# Prompt Queue P0 验收记录

> 2026-12-01 · `codex/agent-workbench-prompt-queue`

本文记录本分支 P0 持久消息队列的可复核证据。队列 gate 默认关闭；本文不表示已部署生产或已验证真实供应商节点。

## 已验证结果

专项及受影响回归在 macOS 本地完成：

```text
prompt_queue_contract/repository/service/http/dispatcher/lane: 409 passed + 45 subtests
node/control/session/schema/client regression: 427 passed + 45 subtests
prompt_queue_node: 15 tests passed
frontend queue/contracts/package/layout/xss: 173 passed + 2 subtests
combined queue and affected regression: 414 passed, 4 skipped, 7 subtests
```

前端真实浏览器验证使用 Chromium/Chrome，覆盖 1440px 和 390px；截图保留在 `/tmp/fleet-prompt-queue/queue-1440.png` 与 `/tmp/fleet-prompt-queue/queue-390.png`。真实 Hub+SQLite 恢复场景中，刷新恢复只执行原 submission/mutation 的只读 lookup，业务 POST 为零。

## Q-A 映射

| ID | 证据 | 结果 |
|---|---|---|
| Q-A01 | `tests/test_prompt_queue_repository.py` 并发同 token | 通过 |
| Q-A02 | repository/HTTP actor、session、正文冲突 | 通过 |
| Q-A03 | repository 原 token 在编辑后找回 | 通过 |
| Q-A04 | mutation CAS、稳定拒绝回执 | 通过 |
| Q-A05 | `tests/test_prompt_queue_dispatcher.py` promotion 与 mutation 竞争 | 通过 |
| Q-A06 | command insert 后故障同库回滚 | 通过 |
| Q-A07 | dispatcher 重建对象、原 command lookup | 通过 |
| Q-A08 | 双 dispatcher SQLite 原子竞争 | 通过 |
| Q-A09 | `tests/test_prompt_queue_lane.py` direct/main lane 互斥；`answer_native_request` 独立 | 通过 |
| Q-A10 | busy 可保存，idle 后才 promotion | 通过 |
| Q-A11 | `appended` 不释放槽；receipt 与 completion 分离 | 通过 |
| Q-A12 | `tests/test_prompt_queue_node.py` 上传响应丢失重传原结果 | 通过 |
| Q-A13 | TTL/dispatch 状态与 unknown 屏障 | 通过 |
| Q-A14 | machine、attempt、workspace、账号、native revision 变化 fail-closed | 通过 |
| Q-A15 | 权限撤销、terminate/quarantine 屏障 | 通过 |
| Q-A16 | paused、blocked、unknown 队头规则与键盘重排 | 通过 |
| Q-A17 | failure/rejected review barrier 与显式确认 | 通过 |
| Q-A18 | invented boot、旧 `finished_at`、文本声称完成不能解锁 | 通过 |
| Q-A19 | 24 小时过期、容量与编辑规则 | 通过 |
| Q-A20 | AEAD/AAD/key 损坏不返回正文 | 通过 |
| Q-A21 | unknown/partial/nullable PK/schema/index 探针 | 通过 |
| Q-A22 | 旧节点、desktop/adoption、未绑定会话 unsupported；legacy direct 兼容 | 通过 |
| Q-A23 | 503/刷新/断网只读恢复与离线草稿 | 通过 |
| Q-A24 | 账号切换、401 清理、迟到 IndexedDB 写入 | 通过 |
| Q-A25 | 1440/390、Unicode 2000 字符、键盘操作 | 通过 |
| Q-A26 | gate off、dispatch off、生命周期启动/停止 | 通过 |
| Q-A27 | AGY ACP writer 锁、账号 generation、结束/reap 边界 | 通过本地协议 fixture |
| Q-A28 | `tests/fixtures/prompt_queue_benchmark.py` 及 EXPLAIN | 通过测量；见下节 |

## 性能与查询证据

基准脚本在临时 SQLite 中建立 1000 个 session、10000 条 pending，使用真实 AEAD、Ed25519 SupervisorService 签名和 production dispatcher；没有连接模型或用户节点。macOS arm64、Python 3.14.8、SQLite 3.53.4 的一次测量结果保存在 `/tmp/fleet-prompt-queue/benchmark.json`：保存 64 个样本、8 个 writer 的 p95 为 118.84ms（最大 151.015ms）；完整 tick 31 个样本、每次最多 32 session 的 p95 为 114.055ms（最大 116.671ms）。查询计划命中 `idx_prompt_queue_dispatch`、`idx_prompt_queue_pending`、`idx_prompt_queue_expiry`。这些是本机测量，不是跨平台性能承诺。

## 支持范围和未覆盖范围

当前可证明的 queue family 仅是带显式账号绑定、精确 workspace/native binding、writer 互斥和逐轮结束证据的受管 AGY ACP 任务。Codex、Claude、Pi、desktop/adoption 以及没有原账号冻结证明的节点继续显示 unsupported。节点证据使用本地 AGY ACP 子进程和协议 fixture；没有真实供应商网络试点、Windows 运行时、Linux/生产节点或线上部署证据，因此不能标记 L3/L4 支持。

前端目前以 4 秒有界 snapshot polling 为主，历史视图最多加载 100 条。带稳定 `account.id` 时，IndexedDB 按 API origin/account/session 隔离；只有 edge/token operator 身份时不猜测 actor，使用页面内存恢复，刷新后不能保证本地正文持久恢复，但原操作仍可由服务端 token/request lookup 找回。

## Gate 与回滚

`prompt_queue_enabled=False`、`prompt_queue_dispatch_enabled=False`、interval `1.0`、batch `32` 是默认值。关闭 dispatch 仍可读取和核对已存在 command，不会新增 promotion。停止发布时应先关闭 promotion、保留 unknown/completion ledger，再按现有 Supervisor 数据库回滚流程处理；本分支没有执行生产变更。
