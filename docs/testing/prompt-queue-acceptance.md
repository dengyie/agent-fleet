# Prompt Queue P0 验收记录

> 2026-12-02 · `codex/agent-workbench-prompt-queue`

本文记录本分支 P0 持久消息队列的可复核证据。队列 gate 默认关闭；本文不表示已部署生产或已验证真实供应商节点。

## 已验证结果

当前工作树的专项及受影响回归在 macOS 本地完成（2026-12-02 更新）：

```text
prompt_queue_*.py + operator_session + workbench_frontend + frontend_xss: 223 passed in 64.64s
prompt_queue_node + continuation_results + native_continuation + review_runner_control + round7_client_release: 160 passed in 13.32s
git diff --check, Python compileall, Node syntax checks: passed
```

前端真实浏览器验证使用本机 Chrome，覆盖 1440px 和 390px；此前截图保留在 `/tmp/fleet-prompt-queue/queue-1440.png` 与 `/tmp/fleet-prompt-queue/queue-390.png`。真实 Hub+SQLite 恢复场景中，刷新恢复只执行原 submission/mutation 的只读 lookup，业务 POST 为零。浏览器 smoke 使用显式 `FLEET_BROWSER_EXECUTABLE=/Applications/Google Chrome.app/Contents/MacOS/Google Chrome`；缺少该可执行文件时不能把测试结果当作通过。

上述 223 项使用 `FLEET_PLAYWRIGHT_MODULE` 指向本机已安装 Playwright，并设置 `FLEET_BROWSER_CHANNEL=chrome` 与上述 Chrome 路径；没有下载浏览器。命令为 `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_prompt_queue_*.py tests/test_operator_session.py tests/test_workbench_frontend.py tests/test_frontend_xss.py -q -p no:cacheprovider`。其中 W1 前端回归用于确认共用 shell 的兼容性，不表示 W1 或后续工作包已经整体完成。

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
| Q-A24 | 账号切换、401/退出/LRU/settings 清理、跨 tab 旧 writer、失败清理后 reload、双 tab 旧 clear 迟到 | 通过真实 Chrome/IndexedDB；三风险先红后绿 |
| Q-A25 | 1440/390、Unicode 2000 字符、键盘操作 | 通过 |
| Q-A26 | gate off、dispatch off、生命周期启动/停止 | 通过 |
| Q-A27 | AGY ACP writer 锁、账号 generation、结束/reap 边界 | 通过本地协议 fixture |
| Q-A28 | `tests/fixtures/prompt_queue_benchmark.py` 及 EXPLAIN | 通过测量；见下节 |

## 性能与查询证据

基准脚本在临时 SQLite 中建立 1000 个 session、10000 条 pending，使用真实 AEAD、Ed25519 SupervisorService 签名和 production dispatcher；没有连接模型或用户节点。macOS arm64、Python 3.14.8、SQLite 3.53.4 的一次测量结果保存在 `/tmp/fleet-prompt-queue/benchmark.json`：保存 64 个样本、8 个 writer 的 p95 为 93.698ms（最大 157.596ms）；完整 tick 31 个样本、每次最多 32 session 的 p95 为 94.960ms（最大 126.844ms），共创建 992 条命令。查询计划命中 `idx_prompt_queue_dispatch`、`idx_prompt_queue_pending`、`idx_prompt_queue_expiry`。

这是存储、签名与 dispatcher 的微基准：读取侧身份、任务账号准入和空闲证据由可信 fixture scope 提供，不包含真实 Task/account store 的额外读取、浏览器网络或原生引擎时延。先把 64 条 item 标为 cancelled、保留 tombstone，以腾出全局容量供定时保存；没有删除 ledger。结果仅说明该机器此负载下的核心路径，不能替代包含真实准入的端到端性能或跨平台承诺。

## 支持范围和未覆盖范围

当前可证明的 queue family 仅是带显式账号绑定、精确 workspace/native binding、writer 互斥和逐轮结束证据的受管 AGY ACP 任务。Codex、Claude、Pi、desktop/adoption 以及没有原账号冻结证明的节点继续显示 unsupported。节点证据使用本地 AGY ACP 子进程和协议 fixture；没有真实供应商网络试点、Windows 运行时、Linux/生产节点或线上部署证据，因此不能标记 L3/L4 支持。

前端目前以 4 秒有界 snapshot polling 为主，历史视图最多加载 100 条。带稳定 `account.id` 时，IndexedDB 按 API origin/account/session 隔离；只有 edge/token operator 身份时不猜测 actor，使用页面内存恢复，刷新后不能保证本地正文持久恢复，但原操作仍可由服务端 token/request lookup 找回。

账号正文清理由 shell 身份生命周期负责，覆盖已从路由 LRU 移除和从未挂载的 session。持久 lifetime token 与独立清理回执使旧标签页失效；清理未证实时，刷新后保持 memory-only；旧 clear 不能删除新 lifetime 正文。没有 lifetime token 的升级前本地记录不再回读。localStorage 与 IndexedDB 不构成单一原子存储；两者同时拒写且随后在新文档完全恢复时，纯客户端无法保证持久撤销证据，因此该极端情况不作为已证明支持。清理回执当前保留，不自动回收。

## Gate 与回滚

`prompt_queue_enabled=False`、`prompt_queue_dispatch_enabled=False`、interval `1.0`、batch `32` 是默认值。关闭 dispatch 仍可读取和核对已存在 command，不会新增 promotion。停止发布时应先关闭 promotion、保留 unknown/completion ledger，再按现有 Supervisor 数据库回滚流程处理；本分支没有执行生产变更。
