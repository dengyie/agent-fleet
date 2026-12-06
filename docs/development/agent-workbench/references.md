# 源码证据、研究范围与设计来源

> 维护日期：2026-12-06（Asia/Singapore）。最新状态见下方总控阶段总结；旧日期标题、计划文件名和测试结果保留为历史证据，不代表当前工作树或生产状态。入口：[开发文档](README.md)。

<a id="2026-12-06-root-stage-summary"></a>
<a id="2026-12-05-root-stage-summary"></a>

## 2026-12-06 总控阶段总结（Asia/Singapore；功能分支 HEAD 52220824，P0 正向 terminal handoff 已通过，完整故障矩阵仍进行中）

**当前仍处于跨模块生命周期集成阶段，尚未达到发布候选。** Q/W/N/R/C/D/G/S/O 均有 L1/L2 本地合同、服务或浏览器 fixture 证据。D 固定测试已有可信准入、一次执行、authenticated receipt、coordinator 正向 terminal handoff、产物发布、reader-24 settlement 和 capability/writer lease release 的通过证据；这不等于完整 failure/recovery matrix、真实 Linux physical-stop/provider-zero、L3 或 L4 已完成。

### 本次状态核对取得的新证据

本节区分 root 独立验证与子 agent 报告。结果分别对应各次命令执行时的共享工作树；后续并行编辑需要自己的验收，选择有交集，不累计为全仓通过数。

| 选择与执行者 | 结果 | 可以确认的范围 |
|---|---|---|
| Node 无 provider 重启重传 + reader-24 settlement | **28 passed in 65.40s** | 12 项重传与 16 项结算用例；原 Journal 证据重传、一次执行、缺失/损坏/凭据漂移拒绝；publication barrier 下同原 writer 预算/占用释放、exact replay、故障回滚 |
| 原 coordinator authority + authenticated Node/provider（四文件） | **39 passed, 1 deselected in 42.21s** | 原 app 持久资格装配、首次派发、真实固定 pytest 进程、认证回执、重复 tick 不再执行；该历史选择不包含最新 terminal/stale-claim recheck |
| 原 coordinator 认证终态 + Journal restart | **36 passed in 67.00s** | receipt 到达后由 coordinator 完成 report/JUnit publication、schema-2 step/workflow terminal projection、reader-24 settlement、释放和重启幂等 |
| Root terminal authority + authenticated coordinator stale-claim 复核 | **13 passed in 39.71s** | 历史 stale-claim 复核；共享 clock 在取得 ArtifactStore barrier 和 writer 后重新 fence |
| Root terminal authority 全文件，含 artifact retry/replay 修复 | **5 passed in 16.00s** | 历史 artifact retry/replay 复核；stale 两项、publication/settlement 回滚重试两项、direct replay 一项 |
| AF-3 fresh 五文件（settlement/control/receipt restart/authenticated Node） | **109 passed in 266.27s** | 含 reader-24 settlement 35 项；已验证 terminal proof snapshot/digest 持久化、`verify_released_in_writer()`、相同/不同物理资源下一 workflow admission 与篡改拒绝 |
| terminal lifecycle focused selection | **7 passed in 23.05s** | registration replacement/revocation、cancelling completion、generation/revision fences 与 no-second-execution recovery |
| terminal authority + coordinator + settlement core eight-file selection | **158 passed in 368.99s** | stale claim、artifact retry/replay、inbox state changes/observation、registration/store binding、failed-pytest terminal validation 与 authenticated handoff；选择有交集，不累计 |
| 子 agent AF-3 migration/validator/backup/reader-24 四文件 checkpoint | **65 passed in 89.00s** | reader-24 显式迁移与 rollback、冻结恢复、历史 credential/qualification 绑定；当前 admission 仍独立校验有效凭据，未获得 live Linux 证据 |
| DAG join coordinator 专项 | **17 passed in 4.17s** | 原 `WorkflowDagExecutionReader`、coordinator、preparation reader/writer 的 diamond join、sibling held、registration/policy 漂移、lease/ancestor/root-budget race、replay 与事务 rollback；不代表多步执行或 settlement |
| DAG join + preparation/budget 相邻回归 | **142 passed in 31.43s** | join 专项与准备、writer、预算 precheck 的拒绝/回滚合同；选择有交集，不累计 |
| Linux live-probe wrapper 专项 | **11 passed in 0.10s** | 固定 selector、宿主环境清理、standalone 入口、evidence report no-follow/0600、真实 cgroup v2/controller 交集与 `cgroup.kill` 写权限、缺依赖 fail closed；未在本机取得 live Linux qualification |
| Linux live-probe standalone/静态检查 | **通过** | `env -u PYTHONPATH python3 tools/dev/linux_fixed_test_live_probe.py --help` exit 0；wrapper compileall、UTF-8/no-BOM、scoped diff check 通过 |
| 子 agent 跨包/browser/static-release（16 文件） | **402 passed, 2 subtests passed in 123.56s** | Q/W/N/R/C/G/S/O 选定本地服务、HTTP、SQLite、浏览器和静态发布合同；非全仓及 L3/L4 证据 |
| delivery/barrier/settlement/closure/witness/authenticated Node 相邻回归 | **147 passed in 371.59s** | publication barrier owner、原 writer settlement、closure backup、witness HTTP/validator 和 Node authority 回归 |
| `git diff --check` | **exit 0** | 当时工作树的格式检查；不代表全仓测试通过 |

此前 root 选择的精确命令（各自的结果保留，不表示已覆盖后续 artifact 修复）：

```bash
PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider   tests/test_workflow_fixed_test_receipt_restart.py   tests/test_workflow_fixed_test_reader24_settlement.py --tb=short
PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider   tests/test_workflow_fixed_test_coordinator_authenticated.py   tests/test_workflow_fixed_test_receipt_restart.py --tb=short
PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider   tests/test_workflow_fixed_test_delivery_authority.py   tests/test_workflow_fixed_test_delivery_barrier_owner.py   tests/test_workflow_fixed_test_settlement_writer.py   tests/test_workflow_fixed_test_reader24_settlement.py   tests/test_workflow_fixed_test_published_closure_backup.py   tests/test_workflow_fixed_test_execution_witness_http.py   tests/test_workflow_fixed_test_execution_witness_validator.py   tests/test_workflow_fixed_test_authenticated_node.py --tb=short
```

AF-3 四文件 checkpoint 的精确选择（执行者 `/root/af3_settlement_authority`；65 项，不与其它选择累加）：

```bash
PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_workflow_fixed_test_execution_witness_migration.py \
  tests/test_workflow_fixed_test_execution_witness_validator.py \
  tests/test_workflow_fixed_test_published_closure_backup.py \
  tests/test_workflow_fixed_test_reader24_authority.py --tb=short
```

本轮子 agent `/root/execution_witness_producer` 的 16 文件精确命令如下，结果为 **402 passed, 2 subtests passed in 123.56s**：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests \
FLEET_PLAYWRIGHT_MODULE=/opt/homebrew/lib/node_modules/@playwright/mcp/node_modules/playwright \
python3 -m pytest -q -p no:cacheprovider \
  tests/test_prompt_queue_dispatcher.py \
  tests/test_workbench_service.py \
  tests/test_workbench_browser.py \
  tests/test_runtime_input_binding_reader.py \
  tests/test_native_control_http.py \
  tests/test_review_comments.py \
  tests/test_result_review_frontend.py \
  tests/test_collaboration_workbench.py \
  tests/test_collaboration_frontend.py \
  tests/test_delegation_cancel_fanout.py \
  tests/test_engine_health_frontend.py \
  tests/test_notification_workbench_integration.py \
  tests/test_workbench_notifications_frontend.py \
  tests/test_workbench_notifications_ui.py \
  tests/test_verify_frontend_release.py \
  tests/test_release_layout.py --tb=short -rs
```

该选择使用本机既有 Playwright 模块，没有下载依赖。浏览器运行本地 fixture；release 测试验证静态合同与布局，不执行生产发布。先前由同一子 agent 运行的跨平台/browser/release-verifier 七文件为 **368 passed in 44.42s**；两次选择不相加，均不证明真实 Windows NTFS、Linux namespace/cgroup、外部账号或手机后台到达。

前一批 root 记录还包括：reader-24 全历史 validator/migration **54 passed in 70.99s**，closure/transfer backup、artifact recovery、migration/offline 联合 **96 passed in 120.15s**，witness HTTP **51 passed in 109.62s**。这些是各自选中范围的记录，本次没有重跑全部矩阵。

子 agent 本次报告另有：重启重传专项 **12 passed in 24.89s**；authenticated Node + witness HTTP + provider integration **60 passed in 114.24s**；reader-24 authority + settlement **19 passed in 43.52s**；随后 settlement reader/writer/closure + reader24 authority/settlement 五文件完整选择 **64 passed in 90.84s**。各次测试有交集，不能相加为全仓通过数；本次也未重跑完整浏览器、跨平台或全仓矩阵。

### 最近实际推进了什么

1. **原 coordinator 可以完成可信派发和认证回执。** 持久 qualification repository、原 Workflow/Command repository、签名密钥、registration/Node 及 reader-24 在装配时精确校验。L2 中已经由原 app/coordinator 派发，Node 真正执行固定 pytest，并通过认证 HTTP 上传回执。重复 tick 不产生第二个 Command 或第二次 pytest。
2. **reader-24 历史验证已经补齐。** 采用每页 128 条的 rowid keyset 扫描，不以固定总行数截断；验证 witness 与 Command、Context、Result、Closure、Credential、Qualification 历史绑定。备份恢复保持 frozen/quarantined/unknown，不能因为有历史证据自动恢复执行。
3. **重启后可从原 Journal 精确重传。** closure 原始字节、摘要、大小及 lineage 与 terminal result/witness 在同一事务持久化。provider 缺失的新 runtime 可读取这些证据上传；旧记录缺完整证据、字节损坏、凭据轮换仍保持 pending。该切片不重新执行 pytest。重启后重建非空 provider 的路径也已验证：新 provider 的 `_request`、`_claim`、`_execution_witness_producer` 均为空，仍精确重传原 NodeJournal receipt，不重复执行 pytest。
4. **P0 coordinator terminal handoff 的正向 L2 路径已通过。** terminal adapter 在 ArtifactStore snapshot barrier 内准备 report/JUnit manifest，随后进入原 Workflow writer，以 schema-2 reader/projector 更新 step/workflow 终态并调用 reader-24 settlement。terminal authority 当前 9 项，覆盖 stale claim、artifact retry/replay、inbox state changes/observation、registration/store binding 和 failed-pytest terminal validation；完整 8 文件核心回归为 158 passed。该 fixture 也不证明真实 Linux physical-stop/provider-zero authority。
5. **Linux controller adapter 已接到精确 retained controller。** controller/root/FD、profile/limits、boot/namespace、slot 和 closure identity 都复验。已有本地 fixture 回归；live observation/provider factory 仍默认关闭，尚无真实 Linux qualification。

### 当前真正的阻塞点

P0 正向终态及 terminal authority 当前 9 项验证已通过；AF-3 fresh 五文件为 109 passed in 266.27s（含 reader-24 settlement 35 项），terminal proof snapshot/digest 持久化、`verify_released_in_writer()`、相同/不同资源下一 workflow admission 与篡改拒绝均有验证；lifecycle 选择为 7 passed。完整 failure/recovery matrix、authenticated no-start/physical-stop、真实 Linux、多步 DAG 并发/汇合、N/G 真实执行及 L3/L4 仍未闭合。

多步 DAG 的具体开放点已经定位：preparation candidate、writer 的 `_no_execution` 与 persisted preparation footprint 均拒绝现有 root reservation；因此带真实 admission/settlement 历史的 join 还不能准备。原 coordinator 也会优先恢复 active dispatch 并返回，尚未开放 sibling 并发 admission。现有纯图 diamond/ready 与 sibling fixture 成功不能代证这两条执行路径；join 专项已补齐原 reader/coordinator 的 fail-closed 行为测试（17 项专项，相关回归 142 项），但仍不代表多步并发执行。

本分支缺少同版本完整 CI、production snapshot/restore、release/rollback 的 L4 证据；其它 main 版本的发布不能代证。历史磁盘数字不作为当前容量结论。Linux probe 需要专用节点、delegated cgroup FD 和固定 runtime；macOS skip 不算 Linux qualification，即使独立 probe 通过也还需 authenticated Hub/Node 全链。

### 九个工作包的阶段

| 包 | 已形成的本地成果 | 交付前主要剩余项 |
|---|---|---|
| Q 持久队列 | 持久化、幂等、共享执行槽、派发/恢复、UI | 真实引擎结束边界、跨平台试点、发布回滚 |
| W 工作台 | Profiles、多源 inbox、多窗格、草稿/回执恢复、Muse 接入 | 真实账号/source、设备恢复；Muse catalog 仍 partial |
| N 原生控制 | 协议、mailbox/lane、Codex binding reader、队列回退/UI | 原 launcher、真实账号/引擎/OS；公开 live input 仍 unsupported |
| R 结果审查 | 不可变结果、可信 diff/hunk、加密批注、原子回送/UI | 真实模型反馈与生产验收 |
| C 线性协作 | 固定模板、原 Run/Task delivery、root 注册、HTTP/UI | 真实独立评审、固定测试真实环境验收和模型语义效果 |
| D DAG/固定测试 | 建图/准备、可信派发/Node pytest/authenticated receipt、重启重传、reader-24 结算、正向 coordinator terminal handoff、artifact retry/replay | 扩大 terminal authority/observation 故障矩阵、P1 stop/no-start release、真实 Linux、多步并发汇合 |
| G 受控委派 | 有向授权、预算预留、父取消扇出与有界恢复 worker | 硬预算真实执行、持久用量结算、工具/native 投递 |
| S 选机 | 健康/额度被动观测、准入要求、解释 UI | 实际 runtime 占用、真实账号额度、目标 OS 验收 |
| O 通知 | subscription/outbox、发送账本、worker、设置和浏览器恢复 | 真实 Push provider、手机后台到达、发布回滚 |

### 分支、分工与下一阶段出口

- 功能分支为 `codex/tarobird-deep-development`，HEAD `52220824`；本轮文档、integration slices、DAG join 合同和 Linux probe wrapper 已作为阶段 checkpoint 提交；未推送、未合并、未发布。
- 主 worktree `<primary-worktree>` 的 `main` 本次核对干净；本轮未提交、推送、合并、部署或开启生产 gate。
- Root 负责总控审查、集成验收与文档；coordinator/output/terminal projection 的集成审查已完成。AF-3 fresh 五文件复验为 109 passed in 266.27s，另有迁移/validator/backup/reader-24 四文件 65 passed；witness agent 已交付 provider-None 与 reconstructed-provider restart replay；terminal lifecycle 专项为 7 passed，完整 8 文件核心回归为 158 passed。AF-4 Codex binding reader 和 AF-5 父取消恢复保留既有 L1/L2 验证边界。当前子 agent 分别负责 DAG join coordinator 行为矩阵与 Linux probe 边界。
- 下一里程碑：在专用 Linux 节点取得真实 delegated cgroup、固定 runtime、namespace/network/seccomp、取消/停止与 authenticated Hub/Node 全链证据；随后设计多步原 writer 准入和可信 no-start/physical-stop release。join 的 root budget/lease/ancestor/registration 拒绝合同、Linux probe 固定测试集、环境、报告与 delegated FD 校验已有本地证据；inbox state_changes/dispatch observation、同一 ArtifactStore、registration digest、publication failure/rollback、stale claim 和 retry/replay 也已有本地通过证据。
- 随后扩大多步 DAG 与 N/G，取得真实 Linux/引擎/账号/设备的 L3；通过原 CI/receiver、完整可恢复快照与 rollback 取得 L4，才评估生产启用。

长期目标保持 active。阶段判断依据验收出口，不用文件数或有交集的测试数量推算完成百分比。

## 2026-12-06 历史 HTTP 矩阵快照（已被上方生命周期复核替代）

> 以下记录保留当时的失败和工作分工；其中 Node 三项失败、reader-24 validator 未完成、原 coordinator 无法首次派发、settlement 固定拒绝等描述已被上方最新证据更新。

**当前处于跨模块集成阶段，真实环境验收尚在准备，未达到发布候选。** 九个工作包已有分阶段实现和本地证据；HTTP witness 矩阵和备份分类已收口，但完整执行、停止、结算与资源释放仍未贯通。execution-witness 已形成 Node 侧 producer、Hub wire 校验、reader-24 原子写入与历史 qualification 绑定；reader-24 离线 leaf validator 的完整历史分页/语义清点、真实 Linux qualification、原事务结算和 release 仍未闭合。

### 本轮阶段复核结果（2026-12-06）

本轮先保留失败证据，再修复 `CommandDeliveryService._translate()` 的 domain 错误映射：witness/closure/qualification 的冲突、缺失与不可用代码现在返回 HTTP 409；存储、schema 和 SQL 不可用代码仍返回 503。修复后 fresh HTTP 矩阵为 **51 passed in 112.51s**，相邻 node route/reconciliation 为 **22 passed in 1.73s**。

execution-witness 与备份切片的独立证据如下：

- reader-23 legacy receipt provenance：**48 passed in 82.25s**；reader-23/reader-24 正向 witness、direct writer 和 missing-node-witness 组合：**10 passed in 22.00s**。
- schema-2 closure/transfer 分类、offline validator、artifact recovery 与 reader-24 migration：**69 passed in 53.08s**；孤立 closure、篡改 manifest、closure/transfer 双重绑定仍 fail closed。
- reader-24 migration、dispatch、capability dispatch 和 Linux live probe contract：**60 passed in 64.14s**；live probe 仍只做只读前置检查。
- authenticated Node/provider 三文件：**39 passed, 3 failed in 25.78s**。失败是成功上传、closure mismatch 重试和上传失败保留 outbox 的 Node transport 计数，服务端已正确返回 409，但 Node 端仍把这些回执算作 `receipts=0`。
- 原 coordinator 一次执行、authenticated stop/no-start release、schema-2 zero-settlement 三个正向探针：**3 failed in 2.00s**。分别仍停在 `step=ready / graph=running`、`dag_fixed_test_control_unavailable` 和 `dag_fixed_test_settlement_unavailable`。

上述选择有交集，不能相加为全仓通过数。`git diff --check`、受影响模块 `py_compile` 和 storage/schema 映射保留检查通过；当前仍未提交、推送、合并、部署或开启生产 gate。

### 分支与已提交成果

- 功能分支：`codex/tarobird-deep-development`，HEAD `52220824`；阶段增量已提交，未推送、未合并、未发布。
- `bc756809`：具体 fixed-test provider 与 Journal 结果绑定。
- `d9abdc64`：reader-23 资格 schema/迁移/备份、原事务准入和派发复验、closure envelope/SQL/backup 修复。
- `dbbda732`：管理员资格注册/替换/撤销、当前凭据 Node observation 及认证 HTTP 接口。
- 本轮复核主 worktree `main` 的 `git status --short` 为空。本轮没有提交、推送、合并、部署或开启生产 gate。

### 九个工作包

| 包 | 已形成的本地成果 | 交付前主要剩余项 |
|---|---|---|
| Q 持久队列 | 持久化、幂等、共享执行槽、派发/恢复、UI | 真实引擎结束边界、跨平台试点、发布回滚 |
| W 工作台 | Profiles、多源 inbox、多窗格、草稿/回执恢复、Muse 接入 | 真实账号/source、设备恢复；Muse catalog 仍 partial |
| N 原生控制 | N1–N9 协议、mailbox/lane、Codex binding reader、队列回退/UI | 原 launcher、真实账号/引擎/OS；公开 live input 仍 unsupported |
| R 结果审查 | 不可变结果、可信 diff/hunk、加密批注、原子回送/UI | 真实模型反馈与生产验收 |
| C 线性协作 | 固定模板、原 Run/Task delivery、root 注册、HTTP/UI | 真实独立评审、固定测试执行和语义效果 |
| D DAG/固定测试 | 建图/准备/只读 UI、首派发构件、资格管理、具体 provider | 修复回执集成、真实 Linux 隔离/停止、结算/释放、并发汇合 |
| G 受控委派 | 有向授权、预算预留、父取消扇出与有界恢复 worker | 硬预算真实执行、持久用量结算、工具/native 投递 |
| S 选机 | 健康/额度被动观测、准入要求、解释 UI | 实际 runtime 占用、真实账号额度、目标 OS 验收 |
| O 通知 | subscription/outbox、发送账本、worker、设置和浏览器恢复 | 真实 Push provider、手机后台到达、发布回滚 |

现有证据主要为 L1（合同/SQLite）和 L2（本地服务、进程、浏览器 fixture）。L3（真实引擎/账号/OS）和 L4（生产发布/回滚）尚未闭合；不以用例数量推算整体完成百分比。

### 正在集成的切片与已确认缺口

1. Linux 精确 runtime 文件挂载、alias 与 ELF 可达依赖清点已在工作树实现；不是待从零实现，也不构成真实 Linux qualification。
2. schema-2 capability guard 的原 app composition **已经注入签名公钥**。前次“未装配”描述过期。
3. NodeRuntime provider factory、NodeClient closure/witness 上传、执行前 witness producer 与 NodeJournal 原子持久化已有实现。Hub witness HTTP/service/repository 已接通 reader-24 正向写入、credential commitment 和严格 domain 错误映射；reader-23 legacy provenance、reader-24 HTTP 矩阵和 closure/transfer backup 分类已有 fresh 通过证据。reader-24 leaf `validate_snapshot()` 仍只有有限行扫描和基础 receipt/provenance 检查，尚未完成 keyset 分页、原 Command/Context/Result/Closure/Qualification/Credential 的完整历史绑定；Node transport 的 3 项回归仍失败。
4. control 已新增同原事务只读 authority slice，尚未提供可信未启动/物理停止后的释放路径。settlement writer 仍拒绝正向结算；不能用缺失 receipt、进程退出或空 usage 证明停止和零消耗。
5. 三项既有正向验收仍失败：原 coordinator 停在 `step=ready / graph=running`，15 项派发/执行/回执/结算/释放计数均为 0；control 为 `dag_fixed_test_control_unavailable`；settlement 为 `dag_fixed_test_settlement_reader21_required` → `dag_fixed_test_settlement_unavailable`。HTTP 层现在能正确把 witness/closure domain 冲突报告为 409，但这不等于 Node 回执消费、物理停止、provider-zero、结算或 release 已实现；不能通过放宽校验消除失败。

### 本轮总控实际验证

| 选择 | 本轮结果 | 能证明的范围 |
|---|---|---|
| Linux inventory/alias/files + W/R/C/S/Q/O/N/runner 服务抽样（11 文件） | **387 passed in 9.32s** | 当前选中本地边界与服务回归通过；未重跑完整浏览器/跨平台/全仓矩阵 |
| witness/authenticated Node/provider integration | **39 passed, 3 failed in 25.78s** | HTTP domain mapping 已修复；Node transport 仍有 3 项回归 |
| 原 coordinator/control/settlement 三项正向探针 | **3 failed in 2.00s** | 完整 dispatch/runner/receipt、停止释放与原 writer zero-settlement 尚未接通 |
| NodeJournal/Hub receipt provenance | **48 passed in 82.25s**（legacy provenance）；reader-23/24/direct-writer 组合另 **10 passed in 22.00s** | legacy compatibility 与 reader-24 正向写入已通过；Node transport 仍保留 3 项回归 |
| `git diff --check` | exit 0 | 格式检查通过，不替代功能验证 |
| reader-24 migration / dispatch / capability / live-probe contract | **60 passed in 64.14s** | migration、dispatch 和只读 live-probe 合同通过；真实 Linux 仍缺 bubblewrap、pytest 和 delegated cgroup 资格 |
| witness HTTP/auth test matrix | **51 passed in 112.51s** | strict wire、credential commitment、registration/observation binding、replay、rollback 与 domain 409 映射通过；不代表 Node transport、真实 Linux、结算或 release |
| closure/transfer backup and offline validator | **69 passed in 53.08s** | authenticated closure artifact 与 transfer 严格分类、plain/encrypted recovery 边界通过；leaf historical binding validator 仍需加强 |

精确命令：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider --tb=short \
  tests/test_linux_runtime_inventory.py tests/test_linux_sandbox_runtime_aliases.py \
  tests/test_linux_sandbox_runtime_files.py tests/test_workbench_service.py \
  tests/test_review_comments.py tests/test_collaboration_workbench.py \
  tests/test_engine_health_routing.py tests/test_prompt_queue_dispatcher.py \
  tests/test_notification_bootstrap_schema.py tests/test_native_control_http.py \
  tests/test_runner_config.py
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider --tb=short \
  tests/test_dag_fixed_test_execution_witness.py \
  tests/test_workflow_fixed_test_authenticated_node.py \
  tests/test_workflow_fixed_test_node_provider_integration.py \
  tests/test_workflow_dag_fixed_test_integration.py::test_registered_dag_test_runs_once_through_original_coordinator_and_node \
  tests/test_workflow_fixed_test_control_authority.py::test_authenticated_stop_or_no_start_releases_only_after_authority_closure \
  tests/test_workflow_fixed_test_settlement_authority.py::test_schema2_terminal_receipt_settles_zero_on_original_writer
```

本轮修复前的历史失败是 authenticated Node 成功上传、closure 修正后重试、上传失败恢复和 provider integration 成功上传；当时 HTTP domain 冲突被错误翻译为 503。修复后 51 项 HTTP 矩阵已完整通过，Node/provider 仍有 3 项客户端回执计数回归（服务端返回 409 后 Node 仍报告 `receipts=0`）。此前 36 项 snapshot 的 **5 failed、26 setup errors、5 passed** 以及子 agent 的 **99 passed、37 failed** 均保留为历史证据，不与本轮结果相加；前次 42/136 项通过也只属于接入 witness wire 前的历史快照。各组选择有交集，不累计。

子 agent 相邻选择的完整命令（执行者 `/root/authenticated_node_chain`）：

```bash
python3 -m pytest -q tests/test_node_journal_receipt_provenance.py \
  tests/test_workflow_fixed_test_receipt_provenance.py \
  tests/test_node_journal_dag_binding.py tests/test_node_journal_command_binding.py \
  tests/test_remote_workflow_test_node.py --tb=short
```

### Linux 与子 agent 检查点

Linux agent 本轮只读 SSH 检查 exit 0：Linux 6.1 x86_64、Python 3.11.2、cgroup v2 controllers、unshare/mount/libseccomp 存在；系统 Python 缺 pytest，未找到 bwrap，delegated cgroup 尚未确认。这只是系统环境检查，没有重新验证先前便携运行时。未安装依赖、改远端文件、建 cgroup 或运行 sandbox。真实隔离、固定 pytest、取消/物理停止、重启恢复与全链路验收均未取得证据。

认证/control agent 已停在无编辑检查点，报告 control 选择 7 passed、1 genuine RED；它只完成只读 authority slice，没有 release。witness agent 已收束 receipt writer：legacy provenance 48 passed，reader-24 正向/兼容组合 10 passed；leaf `validate_snapshot()` 的全历史 bounded/keyset 与完整 semantic binding 仍未完成。backup agent 的 closure/transfer、artifact recovery、migration 联合 69 passed；NodeClient 临时调试输出已清理。root 负责跨包集成、回归、文档和后续验收。

### 下一阶段出口

1. 完成 reader-24 leaf 的 keyset 分页和 Command/Context/Result/Closure/Qualification/Credential 历史绑定；修复 Node transport 的 3 项回执计数/重试回归，并继续验证 reader-23/24 兼容与 exact replay。
2. 在专用 Linux 环境取得 cgroup/namespace/network/seccomp、固定 recipe、取消与停止的真实证据。
3. 由原 Workflow writer 消费可信停止/零模型消耗证据，原子完成 child/root 预算、capability、writer lease、输出与终态投影；验证重试、崩溃和重复结算。
4. 完成原 coordinator 一次执行→回执→结算→释放，再扩大至多步 DAG 并发/汇合、N/G 真实执行及其余包 L3。
5. 通过既有 CI/receiver、完整快照与回滚流程取得 L4 交付证据。

下一里程碑是**一条固定测试从可信准入到结算释放的完整生命周期**。长期目标保持未完成；本次是状态复核，不是发布或完成声明。

## 2026-12-05 历史总控快照（已被 12-06 复核替代）

> 以下保留前次记录，其中 capability composition、Hub witness wire、认证 Node 测试及 ELF 后续任务的时态已经过期。当前事实只以本文顶部 2026-12-06 复核为准。

**当时判断：跨模块集成与真实环境验收阶段，尚未达到发布候选。** 源码对照、开发规格和九个工作包的本地基础实现已有记录；当前主线是把固定测试的准入、派发、Node 执行、回执、结算及资源释放接成一条可恢复链路。代码量和通过用例数量不能折算为整体完成百分比。

### 分支与交付状态

- 开发分支：`codex/tarobird-deep-development`；工作树：`<feature-worktree>`。
- 最新提交 `dbbda732` 已包含资格管理 HTTP/service/blueprint、app/config 装配和认证测试；前序 `d9abdc64` 包含 reader-23 资格 authority、原事务准入/派发重验及 envelope/备份恢复修复；`bc756809` 包含具体 fixed-test provider。
- **待审查提交的工作树切片：** Linux 文件挂载及 ELF inventory、schema-2 capability guard、NodeRuntime/NodeClient 接线、执行前 retained witness producer、NodeJournal witness 持久化及相应测试。Hub execution-witness wire、reader-24、control authority、settlement writer 本轮均未新增生产接线；不能把这些改动表述为已发布。
- 本次检查主 worktree `git status --short` 为空。功能分支仍未推送、合并、部署，新执行 gate 保持关闭。本次阶段复核没有生产操作。

### 九个工作包的阶段位置

| 工作包 | 已形成的本地成果 | 交付前剩余事项 |
|---|---|---|
| Q 持久消息队列 | 持久化、幂等、共享执行槽、原派发事务、恢复和 UI | 真实引擎结束边界、跨平台试点、发布回滚 |
| W 工作台 | Profiles、多源 inbox、多窗格、草稿/回执恢复、Muse 接入 | 真实账号/source、生产浏览器恢复；Muse catalog 仍 partial |
| N 原生控制 | N1–N9 协议、mailbox/lane、Codex binding reader、显式队列回退和 UI | 原 launcher、真实账号/引擎/OS；公开 live input 仍 unsupported |
| R 结果审查 | 不可变结果、可信 diff/hunk、加密批注、原子回送和恢复 UI | 真实模型反馈及生产验收 |
| C 线性协作 | 固定模板、原 Run/Task delivery、root 注册、HTTP/UI | 真实独立评审、固定测试和语义效果验收 |
| D DAG / 固定测试 | 建图、历史准备、只读 UI、首派发构件、资格管理、具体 provider；正在集成 Node 与 witness | 认证 Node 全链、真实 Linux 隔离/停止、结算/释放、多步并发与汇合 |
| G 受控委派 | 有向授权、预算预留、父取消扇出、有界恢复 worker | 硬预算下真实执行、持久用量结算、工具与 native 投递 |
| S 选机 | 健康/额度被动观测、准入要求、解释 UI | 真实 runtime 占用、账号额度和目标 OS 验收 |
| O 通知 | subscription/outbox、发送账本、worker、设置、浏览器恢复 | 真实 Push provider、手机后台到达、生产备份与发布 |

Q/W/R/C/S/O 的既有本地结果沿用对应提交的历史证据，本次没有重跑这些包的全量矩阵。L1 为合同/数据库测试，L2 为本地服务/进程/浏览器集成；L3 为指定真实引擎/账号/OS 验收，L4 为生产发布和回滚。目前不能把 L1/L2 提升为 L3/L4。

### 相比上一 checkpoint 的实质变化

1. **资格管理已提交。** 管理员注册、替换、撤销，以及 Node 当前凭据观察经过真实 Flask app/认证路径验证；独立选择 61 项通过。
2. **Linux 精确文件挂载和 ELF inventory 已形成可审查切片。** 文件摘要使用 `pread`，不移动共享 FD offset；核对硬链接及并发修改；目标使用 exclusive/no-follow 创建，并检查父目录。ELF inventory 支持受限 interpreter/动态依赖分析，禁止调用外部 loader/`ldd`。当前 inventory/alias/file 选择 117 项通过，仍不是 live Linux qualification。
3. **schema-2 capability guard 已有独立实现，装配未接通。** 针对 `run_id=None` 的 fixed-test 命令，在原 writer 内复验原签名命令、来源回执、资格、当前凭据、预算和 held lease。缺公钥时继续拒绝；原 app composition 尚未注入该公钥。
4. **执行 witness 从事后计数改为执行前保留。** 原 first claim/fence 内创建 producer，同一个对象覆盖真实 fixed recipe capture、原 controller closure 和最终结果绑定；NodeJournal 在终态事务内保存 witness。认证 Node/provider 重点链路当前 42 项通过，provenance/receipt/NodeJournal 相邻回归 136 项通过。Hub strict execution-witness parser/service/repository 接线、reader-24、备份兼容和结算消费尚未接通；现有 L2 controller fixture 不构成真实 Linux 停机证据。
5. **control 与 settlement 仍 fail closed。** control 选择为 7 项通过、1 项 intentional RED（`dag_fixed_test_control_unavailable`）；settlement/reader/closure/lineage/writer 选择为 98 项通过、1 项 intentional RED（`dag_fixed_test_settlement_reader21_required` → `dag_fixed_test_settlement_unavailable`）。当前没有可信 authenticated no-start、retained physical-stop/provider-zero 消费者、child/root budget projection、capability/lease release 或生产 gate。
6. **远端 Linux 仍停在 runtime inventory。** 上次远端证据为 portable prefix 中未被引用的 `libtcl9.0.so` 含构建期 `DT_RUNPATH=/tools/deps/lib`，触发拒绝。下一步限定实际可达 interpreter/extension 依赖图；不能把该目录加入白名单。尚未完成 delegated cgroup、namespace/network/seccomp、固定 pytest、取消和物理停止的真实验收。本次未重跑远端探针。

### 本次总控独立验证

以下为当前工作树的实际运行结果。选择之间可能重叠，不累计为全仓测试总数。

| 选择 | 结果 | 判断 |
|---|---|---|
| 资格 composition / HTTP / authority | **61 passed** | 资格认证管理的本地集成通过 |
| ELF inventory / runtime aliases / runtime files | **117 passed in 0.89s** | 本地依赖解析和挂载边界通过；非真实 Linux qualification |
| schema-2 guard + legacy capability dispatch | **131 passed** | 新 guard 与旧派发联合通过；原 app composition尚未接线 |
| witness / provider / authenticated Node | **42 passed in 25.24s** | 固定测试 provider、NodeJournal witness、closure/receipt 与认证 Node 重点链路通过 |
| provenance / receipt / NodeJournal 相邻回归 | **136 passed in 64.39s** | 严格 provenance、closure artifact、重试和 replay 边界通过 |
| control authority | **7 passed, 1 intentional RED** | 缺少 authenticated no-start/physical-stop authority，保持占用 |
| settlement / reader / closure / lineage / writer | **98 passed, 1 intentional RED** | 缺少 reader-24 witness 与可信 stop/provider-zero 消费者，保持 fail closed |
| 原 coordinator 正向完整链 | **1 failed** | `step=ready`、`graph=running`；dispatch/runner/receipt/settlement/release 均为 0 |

本轮没有修改 Hub wire、service、repository 或 reader-24；因此不存在半接通路径、默默丢弃 witness 或破坏原认证 Node 链的问题。Node witness 的 source artifact receipt digest 与 Hub closure wire 当前使用的 terminal journal receipt digest 仍需分字段接入；credential digest 也必须来自认证时的原始 bearer commitment，不能使用 salted fingerprint。

三个核心失败的具体事实：

- 原 coordinator 全链：`step=ready`、`graph=running`；派发、pytest、认证终态回执、结算、释放计数全部为 0。
- 认证停止/未启动后释放：`dag_fixed_test_control_unavailable`；control 仍是 fail-closed placeholder。queued、缺失 NodeJournal 或 transport 状态未被当作 authenticated no-start。
- 原事务结算：`dag_fixed_test_settlement_reader21_required` → `dag_fixed_test_settlement_unavailable`；正向 settlement 未实现。没有 child/root budget、capability、writer lease 的成功原子投影或 release。

前次 58 文件扩大选择 `1824 passed, 3 failed, 3 skipped` 只属于当时快照，本轮没有重跑，不代表新增代码的扩大回归结果。

实际命令（后三项正向 probe 的完整名称见紧接下方的历史记录）：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_workflow_fixed_test_qualification_composition.py \
  tests/test_workflow_fixed_test_qualification_http.py \
  tests/test_workflow_fixed_test_qualification_authority.py --tb=short
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_linux_runtime_inventory.py tests/test_linux_sandbox_runtime_aliases.py \
  tests/test_linux_sandbox_runtime_files.py --tb=short
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_workflow_fixed_test_capability_dispatch.py \
  tests/test_capability_dispatch.py --tb=short
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_dag_fixed_test_execution_witness.py tests/test_workflow_fixed_test_provider.py \
  tests/test_workflow_fixed_test_node_provider_integration.py \
  tests/test_workflow_fixed_test_authenticated_node.py \
  tests/test_node_journal_receipt_provenance.py --tb=short
```

### 下一阶段任务与验收出口

1. **认证派发与 Node 链：** root 审查 guard 后接原 composition；认证 Node agent 复验原准入/派发 → Flask poll → 固定 pytest → exact closure/receipt、凭据轮换、上传失败与一次执行重放。另修复上述 12 项 provenance 测试前提，保持严格成功结果校验。
2. **真实 Linux 环境：** inventory agent 修复可达 ELF 根集合；root 在任务专用环境核验运行时、cgroup/namespace/network/seccomp、取消/停止/关闭。成功条件必须是实际执行与停止证据。
3. **witness 到结算：** witness agent 的 Node 生产/持久化切片已冻结待审；root 统一 Hub wire、当前凭据绑定、原 receipt writer、reader/schema/backup 合同，然后实现预算、capability、writer lease 与 output 同事务结算及停止后释放。
4. **完整 coordinator / 多步 DAG：** 上述三条闭合后，让现有正向探针由真实来源转绿，再验证多步并发、汇合、取消和恢复。
5. **其余工作包与发布：** 完成 N/G 真实执行，以及 Q/W/R/C/S/O 的 L3 指定环境证据；按现有 CI/receiver 和可恢复快照完成 L4 发布/回滚。

下一里程碑是“一条固定测试从可信准入到结算释放的完整生命周期”。长期开发目标继续有效；当前仍有功能缺口、集成失败和真实环境验收工作，不能标记完成。

### 前次总控快照（HEAD d9abdc64，以下保留历史证据）

**阶段判断：主要子系统已有本地实现，当前处于跨模块集成与验收阶段，尚未达到发布候选条件。** L0 源码对照与开发规格已落盘；L1 合同、L2 本地服务/数据库/浏览器集成有分包证据；L3 真实引擎/账号/OS 和 L4 生产发布/回滚仍未闭合。不使用代码量或测试通过率推算整体完成百分比。

本次核对分支为 `codex/tarobird-deep-development`，HEAD `d9abdc64`。主 worktree `<primary-worktree>` 的 `git status --short` 为空；前次快照有 **23 个 tracked 修改和 8 个新增未跟踪文件**，后续增加了 runtime file 行为测试及执行见证模块草稿，工作树仍在并行开发。改动主要为资格 HTTP/主装配、Node receipt/provider 接线、Linux runtime 和文档。本次没有提交、推送、合并、部署或开启生产 gate；以下是工作树验收快照，不是已发布版本。

### 用户阶段复核补充（2026-12-05）

本次专门复核当前开发阶段，未重跑耗时约 20 分钟的 58 文件扩大回归。下列新结果与其历史结果分别保留，不合并计算通过率：

- 资格 composition、HTTP、authority 三文件：**61 passed**；同一条命令中的新增 `test_linux_sandbox_runtime_files.py` 为 **6 failed**，整条命令结果为 **61 passed, 6 failed in 15.58s，exit 1**。六项失败分别覆盖文件摘要重复读取、硬链接拒绝、并发修改检测、目录链接约束、文件挂载目标独占创建和父目录符号链接拒绝；当前缺少 `_runtime_content_digest()` 与 `_prepare_runtime_target()` 实现，属于进行中的功能缺口。
- 原 coordinator/Node 完整执行、认证停止后释放、原事务结算三个验收探针单独复跑：**3 failed in 1.53s，exit 1**。仍分别停于 `ready`、`dag_fixed_test_control_unavailable`、`dag_fixed_test_settlement_unavailable`；尚无正向完成或释放证据。
- Linux 远端清点已有新增事实：系统 Python 扫描整个 `/usr` 时被 `/usr/bin/awk → /etc/alternatives/awk` 拒绝；便携 Python 配合整个 `/usr/lib` 时被 GCC plugin 越界链接拒绝。仅清点现有便携 Python 前缀成功，**5,380 entries**。因此后续限定便携 Python 前缀并精确保留 ELF 依赖文件，不能扩大宿主目录白名单。此项仍只是 runtime inventory，未完成真实隔离、固定测试或停止验收。原始证据与实现边界见 [Linux controller 计划](../../superpowers/plans/2026-12-05-linux-fixed-test-controller.md#bounded-portable-runtime-and-exact-elf-mounts-2026-12-05-continuation)。
- `fleet_core/workflow/dag_fixed_test_execution_witness.py` 已有未提交草稿；尚未由总控验收，不计作可信停止/provider-zero 或结算完成。

当前三个活动子 agent 分别负责认证 Node 全链路、停止与零模型调用见证、资格 HTTP 审阅及 ELF 依赖清点；总控负责 Linux controller/keeper 接线、跨包接口与回归、提交及交付文档。完整目标仍是九个工作包的真实环境与发布闭环，下一可验收里程碑是一个固定测试从准入、派发、认证 Node 执行、回执、结算到释放的完整生命周期。

本次两条复核命令：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_workflow_fixed_test_qualification_composition.py \
  tests/test_workflow_fixed_test_qualification_http.py \
  tests/test_workflow_fixed_test_qualification_authority.py \
  tests/test_linux_sandbox_runtime_files.py --tb=short
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_workflow_dag_fixed_test_integration.py::test_registered_dag_test_runs_once_through_original_coordinator_and_node \
  tests/test_workflow_fixed_test_control_authority.py::test_authenticated_stop_or_no_start_releases_only_after_authority_closure \
  tests/test_workflow_fixed_test_settlement_authority.py::test_schema2_terminal_receipt_settles_zero_on_original_writer --tb=short
```

### 各工作包状态

| 包 | 已有本地成果 | 当前尚需完成 |
|---|---|---|
| Q 持久消息队列 | 持久化、幂等、共享执行槽、原派发事务、恢复与 UI | 真实引擎结束边界、跨平台试点和发布回滚 |
| W 工作台 | Profiles、四源 inbox、多窗格、草稿/回执恢复、Muse 接入；Task metadata reader 修复已提交 | 真实账号/source 与生产浏览器恢复；Muse catalog 保持 partial |
| N 原生控制 | N1–N9 协议、mailbox/lane、Codex binding reader、回退队列和 UI | 原 launcher 与真实账号/引擎/OS 接入；公开 live input 仍 unsupported |
| R 结果审查 | 不可变结果、可信 hunk、加密批注、原子回送和恢复 UI | 真实模型反馈与生产验收 |
| C 线性协作 | 固定模板、原 Run/Task delivery、root 注册、Workflow HTTP/UI | 真实独立评审/固定测试执行与语义效果；线性 UI 不证明 DAG 并发 |
| D DAG / 固定测试 | 建图/历史准备、只读 UI、原子首派发构件、原协调器恢复、concrete provider、reader-23 资格和同事务准入 | authenticated Node 全链路、真实 Linux 隔离与停止、provider-zero 见证、原子结算、多步并发/汇合 |
| G 受控委派 | 有向授权、预算预留、取消扇出、默认关闭的有界恢复 worker | 硬预算下真实执行、持久用量结算、工具与 native 投递 |
| S 选机 | 健康/额度被动观测、准入要求、解释 UI | 真实 runtime 占用、账号额度及目标 OS 验收 |
| O 通知 | 加密 subscription/outbox、发送账本、worker、设置、浏览器恢复和启动检查 | 真实 Push provider、手机后台到达、备份/发布；provider 接受不等于设备收到 |

### 本轮新增的实质进展

1. **已提交 `d9abdc64`：** reader-23 schema/migration/备份恢复、可信 registration/observation repository、原 admission/dispatch writer 同事务复核，以及 schema-2 issuer envelope → authenticated receipt → SQL reader → offline backup/restore 修复。`bc756809` 的 concrete provider 和 Journal handoff 仍为前序提交。
2. **资格 HTTP 已有真实认证测试，尚未提交：** 原 `create_app`、operator auth、Node enrollment/current credential、reader-23 migration、ArtifactStore 与两个 blueprint 均进入测试；覆盖 register/replace/scoped revoke/observe、凭据轮换、owner/workspace 隔离、严格 JSON/Origin 和 gate-off。path/body registration ID 错配在写事务前拒绝。注册/替换的 artifact barrier 持有到 writer 提交；注册后的长期 artifact retention/GC 引用保护尚未加入。
3. **Node L2 接线和 exact closure 上传已实现，尚未提交：** NodeRuntime factory 复用原 journal/receiver/fence；固定 pytest 子进程、capture、terminal replay 和 receipt outbox 有用例；NodeClient 从 provider 读取 Journal 绑定的 closure bytes/digest/size 并随回执上传。上传失败保持 outbox 与占用。当前 `LocalHubTransport` 直接调用 repository，且 fixture 替代 capability guard/prepare 和 controller，不能据此声称真实 Flask/current credential/production DAG 已闭环。
4. **Linux runtime alias 本地修复已有 fixture 证据，远端复验暴露下一层运行时范围缺口：** canonical runtime roots 与 `/lib`、`/lib64` lexical symlink 分离，先收集 alias 再统一 hash；别名纳入 provenance/keeper 配置。后续远端探针确认 alias 阻点之后仍有整个 `/usr` 或 `/usr/lib` 的越界链接；限定便携前缀清点通过，精确 ELF 文件挂载正在实现，详见上方补充。仍无真实 namespace/cgroup/seccomp/physical-stop 成功证据。
5. **结算尚未实现正向授权：** AF-3 已明确 retained-controller closure、独立 provider-zero 见证、authenticated receipt 持久化与原事务 lineage reader 的接入合同。代码仍返回 `dag_fixed_test_settlement_unavailable`，没有 child/root budget、capability、writer lease 的成功原子结算。

### 总控本轮验证

测试选择有交集，不相加；本轮没有重跑全部 Q/W/N/R/C/G/S/O 或完整前端/浏览器矩阵。

| 范围 | 实际结果 | 边界 |
|---|---|---|
| 资格 composition + HTTP + Node provider 三文件 | 清理前 **42 passed in 9.34s**；静态清理后 **42 passed in 25.54s** | HTTP 使用真实 app/auth；Node controller/transport 仍为 fixture |
| Linux alias/controller/keeper/adapter 四文件 | **161 passed in 3.54s** | 本地 fixture；不含 live Linux qualification |
| 扩大的 fixed-test 58 文件选择 | **1824 passed, 3 failed, 3 skipped in 1220.23s；exit 1** | 合同、dispatch/recovery、qualification、receipt/closure、backup、settlement；不是全仓回归 |
| 新增 7 个 Python 文件完整 Ruff | **All checks passed** | 不代表包含历史文件的扩大 Ruff 全绿 |
| 改动文本编码与编译 | **31 个文本 UTF-8/no-BOM、20 个 Python 内存编译通过** | `git diff --check` 通过；二进制数据库不参加编码检查 |

最初扩大 Ruff 对 18 个文件报告 63 条诊断；与同路径 HEAD 对照发现既有历史诊断，也有本轮新增未使用导入，不能全部归为历史问题。总控已清理新 Node 集成测试的未用导入、对应 import 排序和等价 subprocess 参数。清理后同一 18 文件选择仍有 **40 条诊断**，均能按文件/规则/消息匹配到 HEAD（同路径 HEAD 原有 41 条）；本轮无新增未匹配诊断。扩大 Ruff 仍非全绿，新增七文件单独完整检查为通过。

扩大回归的三个失败已按源码确认：

| 失败用例 | 实际观察 | 对开发阶段的含义 |
|---|---|---|
| `test_workflow_dag_fixed_test_integration.py::test_registered_dag_test_runs_once_through_original_coordinator_and_node` | `step=ready`、`graph=running`；dispatch/runner/command/authenticated terminal receipt/settlement/release 计数均为 0 | 原 coordinator + Node 的完整正向链尚未接通；已有 L2 provider 成功不能覆盖它 |
| `test_workflow_fixed_test_control_authority.py::test_authenticated_stop_or_no_start_releases_only_after_authority_closure` | `dag_fixed_test_control_unavailable` | `WorkflowFixedTestControl` 仍是固定拒绝 placeholder，认证 no-start/stop 后释放未实现 |
| `test_workflow_fixed_test_settlement_authority.py::test_schema2_terminal_receipt_settles_zero_on_original_writer` | `dag_fixed_test_settlement_reader21_required` → `dag_fixed_test_settlement_unavailable` | 当前 probe 没有原认证 authority 数据；同事务正向结算也未实现 |

这三项在代码中被标为正向 RED 探针，实际 pytest 仍为失败，不能剔除后称为完成。后两个旧探针使用空业务库/DTO 前提；后续必须建立原认证操作产生的正向 fixture，并保留缺失权威的拒绝负例，不能让 DTO、空 usage 或测试 marker 获得释放/结算权限。AF-3 的已有 23 项负向/连接约束测试证明拒绝边界，不证明结算已交付。三个 skip 不计为通过。

本轮三文件集成与 Linux 四文件实际命令：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_workflow_fixed_test_qualification_composition.py \
  tests/test_workflow_fixed_test_qualification_http.py \
  tests/test_workflow_fixed_test_node_provider_integration.py --tb=short
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_linux_sandbox_runtime_aliases.py \
  tests/test_linux_sandbox_controller.py \
  tests/test_linux_sandbox_keeper.py \
  tests/test_linux_sandbox_controller_adapter.py --tb=short
```

本轮曾误用不存在的 `tests/test_linux_sandbox_keeper_exec.py`，该命令 exit 4、没有执行测试；随后使用真实 `tests/test_linux_sandbox_keeper.py` 完成上表四文件验证。首次全目录 UTF-8 扫描误把 `state/fleet.db` 当文本；已改为只检查本轮 tracked/untracked 文本，并独立检查返回结果。这两次检查失误不计为测试通过或业务故障。

### 下一阶段顺序与交付条件

1. 收口扩大回归中的失败与未提交切片，保留真实缺口测试；提交经过验证的资格 HTTP、Node 接线及 Linux alias 变化。
2. 从真实 prepared DAG source receipt 经 reader-23 authority、原 admission/dispatch writer、capability guard 到 Flask poll/receipt，完成 current credential 与 exact closure 的同一条 Node 正向链。
3. 在任务专用 Linux 环境验证 runtime inventory、delegated cgroup、namespace/network/seccomp、固定 recipe、取消、物理停止与完整关闭；为原 fixed-test control 实现认证 no-start/stop 后释放及不确定状态恢复。
4. 实现可信停止/provider-zero 见证产生与回执持久化，在原事务执行预算、capability、lease 结算，再接原 coordinator 终态与多步 DAG。
5. 完成 N/G 真实执行和其余包 L3 验收后，按已有 CI/receiver 流程完成 L4 发布与回滚验证。

源码中 `hub/composition/workflows.py` 的 `dag_fixed_test_production_authority_unavailable`、`tools/platform/workflow_sandbox_qualification.py` 的 `_supported_controller()` 拒绝和 settlement unavailable 仍在。它们对应尚缺的能力与证据，不是可直接删除的发布开关。下一里程碑是一条可恢复、可认证、可结算的固定测试闭环；长期目标仍在执行中。

### 前一阶段快照（HEAD bc756809，以下为历史记录）

当前处于核心执行链集成阶段。TaroBird 固定源码研究、开发规格、Q/W/N/R/C/D/G/S/O 工作包拆分已落盘，多数子系统已有本地 L1/L2 实现。主要剩余工作是 D 的可信资格、原 Node 执行接入、物理停止与用量来源、原子结算，以及 N/G 和各工作包的真实环境验收。完整目标尚未完成。

本次总控核对的分支为 `codex/tarobird-deep-development`，HEAD 为 `bc756809`。Concrete provider 与 Journal handoff 已提交；reader-23 qualification、同事务准入、HTTP 装配、原 NodeRuntime 接入、envelope/backup 修复和文档更新仍在共享工作树中集成，尚未形成下一次提交。主 worktree 未被本轮修改；本功能分支尚无生产部署或新 gate 启用证据。

| 工作包 | 已有本地成果 | 下一验收边界 |
|---|---|---|
| Q 消息队列 | 持久队列、去重、原派发事务、恢复与共享执行通道 | 真实节点与引擎结束边界、跨平台试点、发布回滚 |
| W 工作台 | Profiles、收件箱、多窗格、草稿及回执恢复、Muse 接入；metadata reader 修复已提交 | 真实账号/source、生产浏览器与恢复验证 |
| N 原生控制 | N1–N9 合同、协议适配、账号绑定 reader、回退队列和界面 | 原 launcher、真实账号/引擎/OS；公开 live input 仍 unsupported |
| R 结果审查 / C 线性协作 | 不可变结果、批注回送、固定协作模板、原交付链与 UI | 真实模型行为、独立审查效果和生产验收 |
| D DAG / 固定测试 | 建图、历史输入准备、只读操作界面、首派发构件、原协调器恢复；concrete provider 已提交，资格注册/备份/同事务准入已有本地验证 | 资格 HTTP 认证验收 → 原 NodeRuntime/认证回执 → 可信停止与用量来源 → 原子结算 → 多步并发与汇合 |
| G 委派 | 有向授权、预算预留、取消扇出及有界恢复 worker | 硬预算下真实执行、用量结算、工具与 native 投递 |
| S 选机 / O 通知 | 健康额度观测与解释、通知账本/outbox、设置和浏览器恢复 | 真实占用/额度、Push provider、手机后台到达及发布回滚 |

最新四项已提交进展：`be9c1de7` 修复审计包装下的 Task metadata 读取；`da45081a` 完成资格 observation 的来源、身份、撤销和时间边界校验；`371f4dc9` 将 fixed-test Command binding 恢复接回原 coordinator；`bc756809` 接通 concrete retained provider 的固定测试执行与 Journal 结果持久化。资格 observation 始终 `execution_authorized=False`；恢复保留原 Command 和未知占用，不产生重复派发。

当前集成进展及验证归属：

- Concrete provider 已提交首次 claim、固定来源提取、固定 recipe 执行、capture 校验、closure publication、Journal lineage 与结果恢复的本地路径。先前 `journal_fixed_test_lineage_result_conflict` 已在 provider 专项范围内通过复验；总控另修复了无可选 lineage 时漏验成功结果的问题。完整 NodeRuntime/coordinator 成功仍须独立验收。
- Reader-23 已接入显式备份迁移、原 repository 入口、旧 reader 拒绝、catalog 检查及 frozen restore。迁移/备份测试已覆盖真实 Node enrollment、凭据认证、管理员 registration、observation、Artifact 证据、明文/加密恢复、历史凭据轮换/撤销、两处迁移故障回滚，以及带 schema-2 Command 的冻结恢复与只读 history。资格 repository 已实现注册/替换/撤销、当前凭据与 scope 校验和同事务只读查询。
- 原 admission 和 dispatch writer 现已在原事务复核持久 registration、当前凭据、issuer、boot、有效期和固定 policy；reader-23 拒绝仅有 DTO 的准入。覆盖撤销/轮换、签名派发前后变更、并发至多一条 Command、失败回滚及撤销后既有 Command 的只读恢复。该切片已验证，尚未提交。
- Schema-2 issuer envelope 已接通原 authenticated receipt → SQL reader → backup/restore；完整 envelope 的 artifact ID、digest、size 与真实 ArtifactStore 绑定，恢复后 issuer 篡改并重算摘要也会拒绝。总控七模块联合回归 **163 passed**。此处只完成来源记录与存储校验，物理停止、provider-zero 与原子结算仍待实现。
- NodeRuntime factory 已把 concrete provider 接入原 journal/receiver/fence；本地固定 pytest、terminal replay 不重跑及 missing-history lookup-only 已有验证。但当前 `LocalHubTransport` 直接调用 repository，测试绕过 capability guard，尚无真实 Flask/current credential 路径，`NodeClient._upload_receipt()` 尚未发送 exact closure publication。完整认证闭环未完成；旧 v1 runner 人工 RED 已改为 no-provider 拒绝负例。
- 资格 HTTP service、operator/Node blueprints 和默认关闭的 gate 已写入工作树，总控已接主 Workflow/route composition。真实 `create_app` 验证默认关闭不建资格 schema、未迁移拒绝、frozen 拒绝及复用原 repository/ArtifactStore；完整管理员注册 → 真实 Node 认证观测矩阵仍待补齐，源码审查还发现 observation path/body registration ID 未绑定，不能将接口存在测试计为 HTTP 验收。

最近总控独立验证（临时 fixture，无生产数据写入；各选择可能重叠，不相加）：

| 验证范围 | 实际结果 | 证据边界 |
|---|---|---|
| Provider、Node first claim、receipt provenance | **142 passed in 74.06s** | `bc756809` 提交前验证；包含真实固定 pytest 子进程，但 controller 为本地 fixture |
| DAG fixed-test 合同、legacy remote-test 合同与 Node | **298 passed, 3 skipped in 13.27s** | 相邻兼容证据；skip 不算通过 |
| 准备迁移、fixed-test schema、reader21 backup、history reader | **325 passed in 299.63s** | 本次收取完整运行结果，覆盖 reader-23 前后兼容与历史读取 |
| Qualification migration 与 populated backup/restore | **31 passed in 18.45s** | 本次重跑，含 10 项迁移和 21 项备份/恢复测试 |
| Qualification repository authority | **23 passed in 7.55s** | 本次总控独立重跑；注册/撤销/凭据/事务/只读边界 |
| Durable admission、atomic admission、dispatch writer/reader/recovery | **299 passed in 371.07s** | 原事务准入与相邻回归；之后新增/调整用例由下行专项覆盖 |
| Durable qualification admission 最新专项 | **23 passed in 30.53s** | 撤销/过期/并发/回滚/恢复；不证明生产执行 |
| Qualification migration/backup/authority + receipt/closure/offline backup/lineage | **163 passed in 193.77s** | 本次收取完整运行结果；不包含 admission/dispatch 选择 |
| Config、Workflow HTTP、qualification admission/composition | **96 passed in 28.95s** | 主 composition 接线后相邻兼容；完整新资格 HTTP 认证矩阵尚缺 |
| 最新 composition + Node/provider plumbing | **23 passed in 2.77s** | 18 项配置/真实 app 装配和 5 项 Node 选择；Node transport/controller 仍为 fixture |

七模块联合实际命令：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_workflow_fixed_test_qualification_integration.py \
  tests/test_workflow_fixed_test_qualification_backup.py \
  tests/test_workflow_fixed_test_qualification_authority.py \
  tests/test_workflow_fixed_test_receipt_provenance.py \
  tests/test_workflow_fixed_test_closure_sql_reader.py \
  tests/test_workflow_fixed_test_backup_offline_validator.py \
  tests/test_workflow_fixed_test_settlement_lineage.py --tb=short
```

本次迁移与备份实际命令：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_workflow_fixed_test_qualification_integration.py \
  tests/test_workflow_fixed_test_qualification_backup.py --tb=short
```

兼容与 history 实际命令：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_workflow_dag_preparation_migration.py \
  tests/test_workflow_fixed_test_schema.py \
  tests/test_workflow_fixed_test_reader21_backup_authority.py \
  tests/test_workflow_fixed_test_history_reader.py --tb=short
```

Authority 实际命令：`PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider tests/test_workflow_fixed_test_qualification_authority.py --tb=short`。

之前的 provider/空资格迁移 **35 passed**、三模块兼容 **264 passed** 和 provider/qualification/lineage **80 passed, 1 failed** 均为较早快照，当前范围以上表为准；原 coordinator recovery **415 passed in 408.16s** 保留为此前独立证据。旧宽矩阵的三项派发/恢复正向失败正在 NodeRuntime 接入任务中重新核对，不据当前专项通过推断整个仓库全绿。真实 Linux 主机只完成只读能力探测，尚未完成隔离域、cgroup、seccomp 和固定 recipe 的联合试点。

当前分工：AF-1 继续原 NodeRuntime/provider 的真实认证闭环；AF-3 的 envelope/receipt/SQL/backup 切片已冻结待提交，结算任务尚未完成；QWO 子 agent 负责资格 repository 与 HTTP service/blueprints，HTTP 仍待完整交审。总控负责 reader-23 迁移与兼容、原事务准入、主 app 装配、跨包审查、独立回归和文档同步。

下一里程碑按依赖推进：收口资格 HTTP 认证与当前未提交切片 → NodeClient exact closure publication 上传及真实认证 NodeRuntime 闭环 → 同事务预算/权限/lease/output 结算 → 原 coordinator 正向闭环。随后完成多步 DAG、G 真实执行、N 真实原生控制，以及各包 L3 指定 OS/账号验收和 L4 CI/receiver 发布回滚。当前源码仍保留 `dag_fixed_test_production_authority_unavailable`、`_supported_controller() == False` 和 `dag_fixed_test_settlement_unavailable`，故尚未达到生产放行条件。

<a id="2026-12-05-branch-evidence"></a>

## 2026-12-05 分支状态与验证归属

核对执行者为审计子 agent `/root/qwo_cross_package_audit`。本机核对时间为 `2026-12-05 16:24:04 +08`，分支 `codex/tarobird-deep-development`，HEAD 为 `5cd94abe445cbcbcfad24b3e191901139361d7ba`（提交时间 `2026-12-05T15:11:11+08:00`）。以下将该提交与其后的共享工作树分开；测试只证明各命令执行时的状态，工作树没有冻结。

| 范围 | Git 状态 | 已有边界与未完成项 |
|---|---|---|
| reader-22 closure persistence、AF-2 record-only caller、AF-4 Codex binding adapter、AF-5 Task cancel recovery | 已提交于 `5cd94abe` | reader-22 保存 authenticated association；AF-2 记录 retained lifecycle；AF-4 必须显式注入原 source；AF-5 恢复持久取消意图。历史测试记录保留在下文，不称为本次总控 fresh。 |
| AF-1 qualification observation | 未提交：`fleet_core/workflow/qualification_observation.py`、`tests/test_workflow_fixed_test_qualification_observation.py` | 已有 caller-owned source port、不可变 observation、scope/time/revocation/exact identity 检查；`execution_authorized=False`。没有 trusted registration store、真实 qualification authority 或 production consumer；本次文档收尾未验收该切片测试。 |
| AF-3 settlement lineage observation/record | 未提交：`hub/infrastructure/workflow_fixed_test_settlement_lineage.py`、`tests/test_workflow_fixed_test_settlement_lineage.py` | 已有 physical-stop/provider-zero lineage 的形状、digest、exact identity 与 record-only observation；`physical_stop_authority=False`、`provider_zero_authority=False`、`settlement_authorized=False`、`occupancy_retained=True`。没有原 writer settlement、真实 provider-zero/physical-stop issuer 或 durable settlement ledger。 |
| 本次 W 只读 metadata 修复 | 已提交于 `be9c1de7`：`hub/infrastructure/task_repository.py`、两项专项测试及旧 binding 断言修正 | root 独立 W 八模块 fresh **305 passed in 8.58s**；Ruff 安全规则（含 F401）、compile、UTF-8/no-BOM 与 `git diff --check` 已通过；根因与边界见 [W 修复记录](#2026-12-05-w-metadata-reader-fix)。 |

`reader-22 setup errors` 的旧结果属于历史审计：此前 134 passed、7 setup errors；共享工作区后来接入 `admitted_backup` fixture 后，reader-22 选择为 100 passed。两者不能合并为一个“总控 fresh”结果。旧 reader-22 setup 缺口已解决，但它不等于 settlement、provider 或 production authority 已完成。

## 基线与方法

- Fleet：[`a5011274f98e5ae149867c5dcf57113b15a96ee7`](https://github.com/dengyie/agent-fleet/tree/a5011274f98e5ae149867c5dcf57113b15a96ee7)。读取本机 Git 对象生成的独立源码快照，未以主目录旧 `f159108` 作为本轮能力基线。
- tarobird：[`3b9a62a04b87b6ea011a4563467da6dbad3e8b4b`](https://github.com/cloveric/tarobird/tree/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b)（历史基线 [`516fea92dcda2930f8271ab8b03a65c98b900728`](https://github.com/cloveric/tarobird/tree/516fea92dcda2930f8271ab8b03a65c98b900728) 保留）。固定 SHA 研究见 [TaroBird 架构研究](research/tarobird-architecture.md)；通过公开树与选定源文件研究实现、协议、文档、测试，不下载完整大仓库。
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
| E15 | Codex app-server 的 `turn/steer` 必须绑定 `expectedTurnId`；`turn/interrupt` 空对象只确认 RPC 成功，不是完成证据；线协议省略 `jsonrpc` 字段 | 本计划 N3 接入需保持 ACP validator 不变，并等待精确 `turn/completed`/writer-child 证据 | [官方 app-server 文档](https://learn.chatgpt.com/docs/app-server) § Protocol、Initialization、Steer an active turn、Interrupt a turn |

## N3 Codex app-server 协议证据（2026-12-02）

- 本机已安装 `codex-cli 0.160.0`；未下载或安装新 CLI。使用其生成 JSON Schema，目录 `/tmp/agent-fleet-codex-schema-0160-n3`，共 440 个 schema、约 4.29 MB。
- `TurnSteerParams.json` SHA-256：`99f7fdff8b090065b68f36420b70870b5eafed048c024b308230aaa02f15d891`；required 包含 `expectedTurnId`、`input`、`threadId`。
- `TurnInterruptParams.json` SHA-256：`6dff382dae73d1dbc58406ed045605f647e7a49660e2540fbd2c6c24d60c5f2b`；required 包含 `threadId`、`turnId`。
- 官方文档说明 app-server stdio 为逐行 JSON-RPC 2.0，但线上省略 `jsonrpc:"2.0"`；每条连接先 `initialize`，收到响应后发 `initialized`；`turn/steer` 需提交 `expectedTurnId`，成功 response 返回接受的 `turnId`；`turn/interrupt` 成功返回 `{}`，真正中断要等对应 `turn/completed` 且 status 为 `interrupted`。
- 该证据支持 N3 codec/fixture 的协议合同，不证明 Fleet 已装配 Codex worker、真实账号绑定、可靠结束检测、真实模型行为或公开 runtime gate。真实 family 验收仍按 N10 的 L3 要求单独完成。

## 研究基线历史验证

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

## 实现阶段证据与限制（2026-12-02）

研究基线 SHA 保持不变。后续实现 checkpoint 为 W1 `0bdfc3d`、W2 后端 `a6a9449`、W3 后端 `efbbb72`、W4a `04aa071`、W4c 只读回执后端 `1a63a27`、W2/W3/W4 前端与 Workflow 深链 `454954b`、N1 `7f889b5`、N2 `00f2eb1`、N3 codec `5ebafde`；这些是功能分支提交，不是生产发布证明。实施入口及剩余 checklist 见 [W1–W5](../../superpowers/plans/2026-12-02-agent-workbench.md)、[W2](../../superpowers/plans/2026-12-02-agent-profiles.md)、[N1–N10](../../superpowers/plans/2026-12-02-native-control.md) 和 [交付表](delivery.md#交付登记表)。

W3 后端在 `efbbb72` 的总控历史回归命令：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workbench_inbox.py tests/test_workbench_inbox_repository.py \
  tests/test_workbench_inbox_service.py tests/test_workbench_inbox_migration.py \
  tests/test_workbench_inbox_http.py tests/test_native_session_inbox.py \
  tests/test_platform_run_inbox.py tests/test_prompt_queue_inbox.py tests/test_workflow_inbox.py \
  tests/test_platform_schema_concurrency.py tests/test_platform_backup.py \
  tests/test_platform_backup_encrypted.py tests/test_auto_deploy.py \
  tests/test_session_query_api.py tests/test_session_access_consistency.py tests/test_session_interactions.py \
  tests/test_workflow_http.py tests/test_workflow_coordinator.py \
  tests/test_prompt_queue_service.py tests/test_prompt_queue_repository.py \
  tests/test_platform_conversation.py tests/test_platform_conversation_history.py \
  -q -p no:cacheprovider --tb=short
```

历史结果 `613 passed, 1 skipped, 3 subtests passed in 22.81s`。范围包括四源 metadata-only inbox、occurrence/resolution 身份、当前 source 授权、显式独立 marker 迁移、备份／恢复和旧权威 API 回归。不能把这次历史结果当作后续 receipt／前端未提交改动的 fresh 全绿证明；skip 不计作通过。

W4b 本地真实 Chrome 1440/390px 四窗格验证使用 fake clock 推进十分钟，非十分钟 walltime 或真实模型负载。记录为 155 次 transcript reads、218 次 metadata reads、2 timers、0 POST；活动窗格最多 500 events／106500 bytes，源累计 6080 条，后台窗格各 40 条。证据位于 `/tmp/agent-fleet-workbench-panes-evidence/stream-ten-minute-{1440,390}.json` 和 `layout-four-panes-{1440,390}.png`；兼容截图位于 `/tmp/agent-fleet-workbench-compat-evidence/`。临时目录不是持久 release artifact。

W4c 本地恢复验证使用正式 `create_app` services/blueprints、隔离数据库和真实 Chrome。每个 viewport 的原 platform POST 已提交并返回 202，浏览器通过 `route.fetch()` 后 abort 丢弃响应；remount/resume 只 GET 原 receipt，每 viewport 总 POST 仍为 1，两个 viewport 最终共 2 runs／2 user messages，浏览器 errors 为空。证据位于 `/tmp/agent-fleet-workbench-receipts-evidence/lost-post-recovered-{1440,390}.png` 和 `receipt-requests-{1440,390}.json`。GET URL 仅携带 typed ref、protocol、token digest，无原 token／body／raw source ID。总控随后完成 fresh 联合回归（见下表），后端与前端已分别 checkpoint `1a63a27`／`454954b`；发布验收仍未完成。

四协议独立核对 proof：platform turn／queue submission 使用 UTF-8 text SHA-256；native message 使用原文的 Python `ensure_ascii=True` compact JSON digest；queue mutation 使用 actor、原 session、request/revision/action 的 canonical digest。rich platform payload、无稳定账号的 mutation recovery 保持 unsupported。N2/N3 仅有 crash-safe 原语和独立 codec／literal peer；未接 Fleet runtime、未证明真实账号绑定、未执行真实模型。当前生产完整 snapshot 的空间阻塞仍成立，没有生产部署证据。

总控随后对 readonly/admission 边界执行：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_prompt_queue_inbox.py tests/test_native_session_inbox.py \
  tests/test_workbench_receipts.py tests/test_workbench_receipts_http.py \
  tests/test_agy_session_admission.py tests/test_provider_account_binding.py \
  -q -p no:cacheprovider
```

结果 `179 passed in 4.70s`；覆盖 receipt/inbox 原 authority 链路所有 SQLite 连接 `mode=ro` 的护栏及原 admission 行为。随后总控修复 inbox JS/CSS release whitelist 接线，并回报下列 fresh 结果。不同命令的覆盖面不同，计数不能相加为去重测试总数；skip 单列。

| 总控 fresh 验证范围 | 实际结果 | 边界 |
|---|---|---|
| Full frontend integration：receipts／journal／panes／browser／workbench／contracts／release／inbox／deeplink／profiles | `236 passed, 2 subtests, 0 failed in 102.24s`，session `6578` | 验证后的前端接线 checkpoint `454954b` |
| Backend focused | `726 passed, 1 skipped, 3 subtests in 29.74s` | focused 后端与旧 authority 回归；不称全仓库全平台测试 |
| Readonly authority | `13 passed in 1.01s` | 严格只读恢复／inbox authority 护栏；无生产数据库操作 |
| Inbox shell union | `47 passed in 12.68s` | 每个 viewport 27 requests／1 read-marker POST／1 open GET／0 errors；gate-off 0 inbox requests |
| Final inbox shell＋XSS | `8 passed in 7.20s` | 真实 shell inbox integration 与前端 XSS 最后回归 |

以上 fresh 结果由总控执行并回传；W4c 后端与 readonly authority 护栏已提交 `1a63a27 feat(workbench): verify original receipts through read-only source authority`（21 文件／1632 行新增）；W2/W3 frontend、W4b+c 前端和 Workflow 深链已提交 `454954b feat(workbench): integrate profile panes inbox and verified recovery`（46 文件／4480 行新增）。W5 M1–M6 已集成在当前分支，测试证据与限制记录在本节后续的 W5 小节；它未证明真实 Muse 账号、L3/L4 或生产发布。W4a/N3 维持各自已记录 commit 与 L1/L2 边界；这些 fixture 不证明真实模型或生产发布。

Session 6578 的 frontend integration 实际命令使用已安装 Playwright：

```sh
FLEET_PLAYWRIGHT_MODULE=/opt/homebrew/lib/node_modules/@playwright/mcp/node_modules/playwright \
FLEET_WORKBENCH_EVIDENCE=/tmp/agent-fleet-workbench-compat-evidence \
FLEET_WORKBENCH_PANES_EVIDENCE=/tmp/agent-fleet-workbench-panes-evidence \
FLEET_WORKBENCH_RECEIPTS_EVIDENCE=/tmp/agent-fleet-workbench-receipts-evidence \
FLEET_WORKBENCH_INBOX_EVIDENCE=/tmp/agent-fleet-workbench-inbox-evidence \
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workbench_receipts_frontend.py tests/test_workbench_journal.py \
  tests/test_workbench_panes.py tests/test_workbench_browser.py \
  tests/test_workbench_frontend.py tests/test_frontend_contracts.py \
  tests/test_release_layout.py tests/test_workbench_inbox_frontend.py \
  tests/test_workflow_deeplink.py tests/test_workbench_http.py \
  tests/test_agent_profiles_frontend.py tests/test_agent_profiles_browser.py \
  tests/test_agent_profile_shell.py -q -p no:cacheprovider --tb=short
```

该次四类浏览器 evidence 目录分别为 `/tmp/agent-fleet-workbench-compat-evidence`、`/tmp/agent-fleet-workbench-panes-evidence`、`/tmp/agent-fleet-workbench-receipts-evidence`、`/tmp/agent-fleet-workbench-inbox-evidence`，均为本地临时 fixture 产物。Readonly authority 单文件实际命令为 `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workbench_readonly_authority.py -q -p no:cacheprovider --tb=short`。

Backend focused 实际命令：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workbench_inbox.py tests/test_workbench_inbox_repository.py \
  tests/test_workbench_inbox_service.py tests/test_workbench_inbox_migration.py \
  tests/test_workbench_inbox_http.py tests/test_native_session_inbox.py \
  tests/test_platform_run_inbox.py tests/test_prompt_queue_inbox.py tests/test_workflow_inbox.py \
  tests/test_platform_schema_concurrency.py tests/test_platform_backup.py \
  tests/test_platform_backup_encrypted.py tests/test_auto_deploy.py \
  tests/test_session_query_api.py tests/test_session_access_consistency.py tests/test_session_interactions.py \
  tests/test_workflow_http.py tests/test_workflow_coordinator.py \
  tests/test_prompt_queue_service.py tests/test_prompt_queue_repository.py \
  tests/test_platform_conversation.py tests/test_platform_conversation_history.py \
  tests/test_workbench_receipts.py tests/test_workbench_receipts_http.py \
  tests/test_agy_session_admission.py tests/test_provider_account_binding.py \
  -q -p no:cacheprovider --tb=short
```

Inbox shell union 实际命令：

```sh
FLEET_PLAYWRIGHT_MODULE=/opt/homebrew/lib/node_modules/@playwright/mcp/node_modules/playwright \
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workbench_inbox_frontend.py tests/test_workbench_inbox_http.py \
  tests/test_workbench_http.py tests/test_workbench_inbox_integration.py \
  -q -p no:cacheprovider --tb=short
```

最后 inbox shell＋XSS 回归使用相同已安装 Playwright，命令为 `FLEET_PLAYWRIGHT_MODULE=/opt/homebrew/lib/node_modules/@playwright/mcp/node_modules/playwright PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workbench_inbox_integration.py tests/test_frontend_xss.py -q -p no:cacheprovider --tb=short`，结果 `8 passed in 7.20s`。

### W5 Muse M1–M6 本地集成证据（2026-12-02）

W5 已在当前功能分支集成 domain/opaque account-revision binding、平台有界 catalog、一次请求/字节上限、单页 history/approval、沿用原 Muse claim/fingerprint 的 mutation proof、全连接 `mode=ro`/`query_only` receipt recovery、四窗格 source adapter、独立 route/migration gates、exact owner allowlist、release marker/packaging 与安全回归。frontend/security/integration checkpoint 为 `c369ca6`，backend 基础为 `3c0ddf1` / `7aef681`；登记于 [交付表](delivery.md#交付登记表)。

- Backend W5 focused suites：当前精确命令 `319 passed in 6.32s`。范围和完整命令如下；此前有不同计数的历史记录但没有可恢复 argv，不作为本次 checkpoint 的范围证据，也不相加为总数。
- Frontend / real Chrome / production composition / Muse compatibility union：当前精确命令 `253 passed, 2 subtests passed in 104.16s`；旧 Muse 三文件兼容回归 `92 passed, 1 skipped in 3.50s`。浏览器分别在 1440px 与 390px 使用真实 Flask `create_app` composition、隔离 SQLite 与本地注入 source；丢失已提交 POST 响应后 reload 只 GET 原 receipt，业务 POST 仍为 1，浏览器和 Python 独立核对 proof；账号撤销后的迟到 history response 不回灌。临时证据在 `/tmp/agent-fleet-w5-production-chrome-reviewed-20261202/{1440,390,accounts-1440,accounts-390}/`。
- 安全复查发现并修复三项边界：排除非 public source/card visibility；按 Flask ASCII-escaped JSON wire bytes 执行 512 KiB 限额；接受并规范化 canonical decimal sequence 字符串。安全子集 `23 passed`。统一 workbench pane cap 为四窗，关窗不取消；catalog 由于 Muse 上游无已证实分页始终是 `partial`。
- 以上只达到本地 L1/L2 验证，测试未登录真实 Muse、未调用真实账号或模型、不触碰生产数据库，不证明 L3/L4。Source 与 migration gates 默认关闭。平台 catalog/binding 与私有 Muse receipt/proof 使用各自 schema marker、备份单元和事务，明确不承诺跨库原子性；私有 receipt recovery 不调用上游、status/audit、lease、key initializer 或 schema writer。
- M2 迁移逻辑位于实际 `platform_db_workbench_muse.py` / 原 Muse proof migration / composition 接点，没有另造 standalone migration 模块。M5 新 production Chrome 场景证明两账号同 upstream ID 的 history/draft 隔离、原 import service 将 A@1 更新为 A@2、旧 catalog/open/history 返回 409、旧 history 晚到不回灌、新 ref 无旧 draft 且 B@1 不变；独立 SQLite 核对三个 immutable binding。仅 catalog cooldown 用既有 clock 注入推进 31 秒，证据显式标为模拟时间；不是实际等待或真实账号验收。

本轮 W5 core 命令（session `35883`，`319 passed in 6.32s`）：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workbench_muse_domain.py tests/test_workbench_muse_repository.py \
  tests/test_workbench_muse_upstream.py tests/test_workbench_muse_service.py \
  tests/test_workbench_muse_mutations.py tests/test_workbench_muse_receipts.py \
  tests/test_workbench_muse_receipt_migration.py tests/test_workbench_muse_http.py \
  tests/test_workbench_muse_composition.py tests/test_workbench_muse_security.py \
  tests/test_workbench_muse_integration.py tests/test_workbench_muse_release.py \
  -q -p no:cacheprovider --tb=short
```

本轮 frontend/Chrome/compatibility 命令（session `58814`，`253 passed, 2 subtests passed in 104.16s`）：

```sh
FLEET_PLAYWRIGHT_MODULE=/opt/homebrew/lib/node_modules/@playwright/mcp/node_modules/playwright \
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workbench_muse_frontend.py tests/test_workbench_muse_browser_integration.py \
  tests/test_workbench_frontend.py tests/test_workbench_panes.py tests/test_workbench_journal.py \
  tests/test_workbench_receipts_frontend.py tests/test_muse_workspace.py \
  tests/test_frontend_contracts.py tests/test_release_layout.py \
  -q -p no:cacheprovider --tb=short
```

独立旧 Muse 兼容命令为 `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_muse_native.py tests/test_muse_workspace.py tests/test_muse_startup.py -q -p no:cacheprovider --tb=short`，结果 `92 passed, 1 skipped in 3.50s`。skip 独立列出，不计为通过。

### N2/N3 当前进程所有权约束

N2 的 `RuntimeBindingRegistry`、`SessionInputLane`、`RuntimeInputMailbox` 及 Supervisor control lock 均校验当前 `ProcessIdentity`，因此不能把 owner-bound registry/lane/mailbox 跨进程传递给另一 Fleet worker。N3 `CodexAppServerWorker` 必须是 Supervisor 同进程 owner host；由它启动的 Codex app-server stdio child 只承载 JSON-RPC。若未来要隔离 owner host，需单独设计经过认证的 IPC 和 owner proxy，本轮 N3 不实现该路径。N2/N3 正在进行的 checkpoint 状态见 [交付表](delivery.md#交付登记表)；不得从 codec 或 local child fixture 推导公开 live-input 支持。

N2 shared writer seam 已提交 `aa72757`；N3 owned-runtime attachment 已提交 `fbbab82`。总控本轮在最终 staged-completed fence 和真实 delayed peer 修正后执行（session `36456`）：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_runtime_input_contract.py tests/test_runtime_input_mailbox.py \
  tests/test_native_input_lane.py tests/test_runtime_input_supervisor.py \
  tests/test_prompt_queue_node.py tests/test_continuation_results.py \
  tests/test_native_continuation.py tests/test_prompt_queue_lane.py \
  tests/test_codex_app_server_runtime.py tests/test_codex_app_server_codec.py \
  -q -p no:cacheprovider --tb=short
```

结果 `775 passed in 26.06s`。新增 seam 的 13 例覆盖 default-off 无 I/O、精确 queue writer 竞争、真实 continuation admission、原 account/workspace、epoch/disk 撤销、staged 后自然完成不再派发、unknown/interrupt 未证实完成时保留 writer、RPC waiter 锁外执行。8 个新/改 N3 与 seam 文件 Ruff 通过；共享 `tools/providers/runtime_input.py` 保留 4 项原有 Ruff findings，校对 HEAD 证明没有新增 findings（本次 import ordering 已修正）。十个精确 N2/N3 文件通过 AST、UTF-8/no BOM 与 `git diff --check`。fixture 不提供真实 account probe、thread/turn bootstrap、launcher/capture 或公开 gate。

### N5 Pi 1.1.0 安装包协议证据（2026-12-02）

本机 `/opt/homebrew/bin/pi` 指向 `/opt/homebrew/lib/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js`；只运行 `pi --version`/`--help`，版本 `1.1.0`，未启动 RPC 模型回合。以下 SHA-256 均由安装包文件读取计算：

| 安装包相对路径 | SHA-256 |
|---|---|
| `package.json` | `c662a36f8bc47843393a60dc8616a34dfcc8376e8fcc96dbc2f1020c60e38e2a` |
| `docs/rpc.md` | `37a03d180115460a0a275022f4aeabef1e5345458df6a9b6e8a6de18474de720` |
| `docs/rpc-commands.md` | `4deeee367852f4633ef594bc079f9e9fb14640a4e3ba8a69b7c89b6f54740838` |
| `dist/modes/rpc/rpc-mode.js` | `631697cd35928fc827f4a423538c43ff227b8cbf63c2a2f11060616f55eba6db` |
| `dist/modes/rpc/rpc-types.d.ts` | `68b6dc2e47a3969c09c961a40d0462473407b6786f3bd02715fa035e816e2af1` |
| `dist/core/agent-session.js` | `0ba5c847b4fd2fd838f71ea84885b9f3a4f15d9bf4b5493e2e88a41d1507e20b` |

`rpc-mode.js` 对每个输入行异步调用 `handleInputLine`，`steer` 类型无 `expectedTurn`，`agent-session.js` 的 queued user input 还会 await input handlers；Fleet owner 的读 event/write pipe 串行不能消除 native child 内跨 turn 竞态。`agent_end` 仅 low-level run，自动工作 settled 需 `agent_settled`；`abort` 等待 idle 但不清 queued steer，随包文档明确后续可继续。因此 N5 当前 slice 只实现独立 codec/probe，enable allowlist 为空、exact-turn eligibility false、adapter 零 native write；不以 `success:true` 或只读 `get_state` 伪造 exact receipt/停止证明。

## 研究限制与许可

未对 tarobird 性能、所有安全路径、全部平台和实际用户体验做全面审计。其大文件数量、功能数量或 README 宣传均不能直接作为实现质量排序依据。后续实施只复用已解释清楚的不变量，独立设计测试。

tarobird `package.json` 标注 [AGPL-3.0-only](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/package.json#L6)，Fleet [MIT](../../../LICENSE)。本规格记录产品行为、边界和独立方案；不包含上游实现移植。许可评估与实现验收是不同工作，不能用“参考项目”绕过源码复用义务。

### N4–N7 后续基础 checkpoint（2026-12-02）

- Claude unsupported facade `fc94379`：总控精确命令 `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_claude_stream_runtime.py tests/test_native_continuation.py tests/test_session_probe.py tests/test_runtime_input_contract.py -q -p no:cacheprovider --tb=short`，`287 passed, 101 subtests passed in 1.08s`。无 transport 或写入。
- Pi codec/probe `525e33f` 与 ACP 原 runtime readonly facade `15f0bfa`：总控精确命令如下，`514 passed in 21.45s`（session `42709`）。Pi allowlist 空、exact turn false；ACP permission/cancel 不表示 steer/interrupt 完成。

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_pi_rpc_runtime.py tests/test_agy_runtime_input.py \
  tests/test_runtime_input_contract.py tests/test_runtime_input_mailbox.py \
  tests/test_native_input_lane.py tests/test_runtime_input_supervisor.py \
  tests/test_agy_acp.py tests/test_acp_transport_bounds.py \
  tests/test_acp_lifecycle_races.py tests/test_acp_interactions.py \
  tests/test_native_continuation.py tests/test_native_delivery_receipts.py \
  -q -p no:cacheprovider --tb=short \
  -W error::pytest.PytestUnhandledThreadExceptionWarning
```

- Short-lived permit contract `eea95f7`：固定 2 秒上限、原 command expiry、半开有效期、canonical authority revision、Ed25519 严格签名和 mandatory expected scope。新增专属 `39 passed in 0.11s`；复现并修复 Python str 子类 equality 污染，补充同步 expected 的签名篡改与 foreign key 负例。它是纯合同，无 route、签发入口、replay ledger 或跨进程原子撤权保证。
- N7 ledger 基础 `bdba40b` 已由 `31eba45` 补齐 service、permit/audit、queue 双向 lane 与 arrival-order：完整 proof 先到只保存证据，accepted/unknown first outcome 到达后才可释放；rejected 保守保留 barrier；late transport unknown 不重建已释放 lane。当前证据使用下节联合命令，不再用基础 repository 的历史计数代表完整集成。
- N3-A bootstrap codec `c7b7ca9`：总控 `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_codex_app_server_codec.py tests/test_codex_app_server_bootstrap.py -q -p no:cacheprovider --tb=short`，`440 passed in 10.89s`。固定 account/read（refreshToken=false）、thread/start/resume、turn/start，无 arbitrary config/历史覆写；auth mode observation 不是账号证明。

Codex 0.160.0 的 Account union 没有稳定 canonical account/workspace ID：apiKey 仅 type，chatgpt 为 type/email/planType；即使 account/read 成功，也不能把 caller expected digest 当作独立身份依据。完整支持仍依赖可信 original credential provenance、owned process 和 capture/Hub integration；所有公开 live-input gate 保持关闭。

### N3 capture 与 owned RPC pipe 证据（2026-12-02）

`3b94423` 以固定 notification allowlist 映射 sanitized capture；`a44ed8d` 使用原 `GroupOps.create_rpc/claim_rpc/close_rpc` 的一次性 pipe lease，保持同一 `ProcessIdentity`、POSIX session／Windows suspended Job 边界。stderr 不进入协议，stdout 不被普通 pump 抢读，foreign/lookalike handle 拒绝。主控执行：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_codex_app_server_capture.py tests/test_session_capture_sources.py \
  tests/test_review_node_runner_capture.py tests/test_codex_app_server_codec.py \
  tests/test_codex_app_server_runtime.py tests/test_codex_app_server_bootstrap.py \
  tests/test_session_redaction.py -q -p no:cacheprovider --tb=short \
  -W error::pytest.PytestUnhandledThreadExceptionWarning
```

结果 `665 passed in 14.22s`。原始 process pipe 与 bootstrap 联合为：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_codex_rpc_owned_process.py tests/test_codex_app_server_bootstrap.py \
  tests/test_codex_app_server_codec.py tests/test_codex_app_server_runtime.py \
  tests/test_runtime_input_supervisor.py tests/test_supervisor_process.py \
  tests/test_round5_windows_process.py -q -p no:cacheprovider --tb=short
```

结果 `597 passed, 3 skipped, 6 subtests passed in 22.26s`。skip 是平台边界，不当作通过；这些测试没有真实账号／模型调用，不等于 production launcher。

### N7/N8 原授权与节点控制集成证据（2026-12-02）

Checkpoint `31eba45` 同时包含活动 action 的两端 gate、Hub source authority、同库 outbox/lane、2 秒 Ed25519 permit、严格 machine/operator 路由和同 owner 节点 handler，避免只提升 action 集合而遗漏派发护栏。主控 fresh：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_runtime_input_service.py tests/test_runtime_input_issuer.py \
  tests/test_runtime_input_repository.py tests/test_runtime_input_lane.py \
  tests/test_prompt_queue_repository.py tests/test_prompt_queue_lane.py \
  tests/test_prompt_queue_authority.py tests/test_supervisor_control.py \
  tests/test_native_control_http.py -q -p no:cacheprovider --tb=short \
  -W error::pytest.PytestUnhandledThreadExceptionWarning
```

结果 `403 passed in 110.22s`；单独 HTTP `92 passed in 46.10s`。旧 HTTP／账号边界联合：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_native_control_http.py tests/test_node_command_control.py \
  tests/test_native_session_api.py tests/test_session_access_consistency.py \
  tests/test_adoption_control_http.py tests/test_provider_account_control.py \
  -q -p no:cacheprovider --tb=short
```

结果 `223 passed, 5 skipped in 38.22s`。节点与旧 continuation/control 联合：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_native_input_control.py tests/test_runtime_input_contract.py \
  tests/test_runtime_input_supervisor.py tests/test_supervisor_control.py \
  tests/test_supervisor_process.py tests/test_codex_app_server_runtime.py \
  tests/test_control_client_cli.py tests/test_provider_account_control.py \
  tests/test_task_cancel_supervisor.py -q -p no:cacheprovider --tb=short \
  -W error::pytest.PytestUnhandledThreadExceptionWarning
```

结果 `438 passed, 2 skipped, 6 subtests passed in 86.80s`。以上套件有交集，不能相加作为唯一测试数。独立审查未确认可复现 P1/P2；其 focused 81 项仅为补充证据。所有新增／修改文本通过 UTF-8/no BOM、Python AST 和 `git diff --check`。

能力边界：单未决 lane 同时禁止新 steer/interrupt；rejected 也保守锁住，显式 fallback 后续 checkpoint 为 `eec27ba`。生产 composition 不安装 account/workspace binding reader，不能用机器 observation 自证账号。节点 observation/completion publisher 与 N9 UI 已分别 checkpoint `fa39f58`/`06b41a2`；fixture 不等于 live runtime、真实 family/OS 或生产发布。permit 明确是最多 2 秒远端撤权租期，不提供跨进程原子撤权承诺。


### N9、转队列、节点发布与结果审查（2026-12-02）

以下均为隔离数据库、literal 协议进程与本地 Chrome 的 L1/L2 证据，不使用真实模型或用户账号，不代表生产发布。测试组存在交集，计数不相加。

- N9 基础 `79a2f74`：strict capability/receipt、origin/account/session/operation journal、unknown/accepted writer fence、四窗格复用原 reader。主控 native/identity16项通过；旧 identity fixture 修复 navigation timeOrigin 改变不等于 DOM ready 的测试竞争。
- 原子 fallback `eec27ba`：唯一 `pqi_ri_<ri hex>`、新 token、当前原 binding 与独立 queue authority、原 AEAD body 验证、原库 queue+audit+exact rejected-lane release 一个事务；普通 queue fresh submit 被任意 unresolved runtime lane 阻止，known token recovery 保持可读。
- 节点 publisher `fa39f58`：同 original owner 的 bounded observation 与 completion proof；只追加证据、不覆盖 first outcome；gate off 只重传已有 metadata。每 poll 最多32候选且按检查数推进；损坏 outcome/proof 和坏 owner 逐项隔离。另修复 mailbox proof cursor 使用切片后长度导致首条 rejected 永久遮挡后续 accepted 的问题，两处 starvation 都先 RED 后 GREEN。
- Fallback UI `06b41a2`：journal 在 POST 前冻结 parent request/新 token，原子 reservation 防双 tab；reload/timeout仅专用 lookup，404只显式同 token retry。能力的同值刷新不撤销原 frozen write，也不在写入持久化时抢先 lookup。1440/390截图 `/tmp/native-fallback-{chat,workbench}-{1440,390}.png` 已检查，输入/状态在可达布局内；临时截图不是 release artifact。

主控 fallback backend：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_runtime_input_contract.py tests/test_runtime_input_issuer.py \
  tests/test_runtime_input_lane.py tests/test_runtime_input_mailbox.py \
  tests/test_runtime_input_permit.py tests/test_runtime_input_repository.py \
  tests/test_runtime_input_service.py tests/test_runtime_input_supervisor.py \
  tests/test_prompt_queue_repository.py tests/test_prompt_queue_lane.py \
  tests/test_prompt_queue_authority.py tests/test_prompt_queue_dispatcher.py \
  tests/test_prompt_queue_integration.py tests/test_prompt_queue_service.py \
  tests/test_prompt_queue_http.py tests/test_runtime_input_queue_fallback.py \
  tests/test_runtime_input_queue_fallback_http.py tests/test_native_control_http.py \
  -q -p no:cacheprovider --tb=short
```

`673 passed in 13.88s`。主控 node publisher：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_native_input_publication.py tests/test_native_input_control.py \
  tests/test_runtime_input_supervisor.py tests/test_runtime_input_contract.py \
  tests/test_codex_app_server_runtime.py tests/test_codex_app_server_codec.py \
  tests/test_codex_rpc_owned_process.py -q -p no:cacheprovider --tb=short
```

`648 passed, 1 skipped in 21.19s`。skip 是平台边界。主控 frontend focused：

```sh
FLEET_PLAYWRIGHT_MODULE=/opt/homebrew/lib/node_modules/@playwright/mcp/node_modules/playwright \
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_native_control_fallback_frontend.py tests/test_native_control_frontend.py \
  tests/test_prompt_queue_frontend.py tests/test_prompt_queue_identity_lifecycle.py \
  -q -p no:cacheprovider --tb=short
```

`46 passed in 39.23s`。前端 agent 独立完整14文件联合 `295 passed in 257.84s`，使用已安装 runtime 的 Playwright；日志 `/tmp/agent-fleet-fallback-final-regression-fresh.log`，冻结14文件 SHA-256逐个核对、UTF8/BOM、JS语法和diff检查。中途被Ctrl-C的旧run不计作验证结果。

R1 `fa74be4` + `9f905d3` 提供纯可信 parser 和 immutable digests；79 cases，主控与旧 continuation results 联合148通过（5.70s）；独立只读审查未发现已证实 P1/P2。R2 与 R3 HTTP/装配 `b1ad2e6` 包括 strict comment DTO、immutable AEAD revision、50未发容量、member全局唯一、同库queue关联、source/current actor复验、显式备份迁移与只读恢复。HTTP先 missing-module RED，装配15项 RED后转 GREEN。主控最终：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_review_comments.py tests/test_review_comment_http.py \
  tests/test_review_comment_composition.py tests/test_result_review.py \
  tests/test_continuation_results.py tests/test_prompt_queue_repository.py \
  tests/test_prompt_queue_authority.py tests/test_prompt_queue_lane.py \
  tests/test_native_control_http.py tests/test_runtime_input_queue_fallback_http.py \
  -q -p no:cacheprovider --tb=short
```

`425 passed in 12.07s`。三层验证同时保留：原结果 store immutable read、当前 source access、Supervisor 原 command metadata；没有跨两个 SQLite 的原子承诺。R3 UI与浏览器后续已于 `e4a4410` / `fac395e` checkpoint，见下文；`result_review_enabled`/`result_review_migrations_enabled` 默认 false。

后续保留维护 checkpoint `ec3d05d` 增加显式 `purge_expired_bodies(limit=50)`：只清除超过7天的 revision 密文，保留 comment、revision、operation、delivery、queue 与审计关联；无密钥也可维护。单批严格限制1–256条，列表与 lookup 不执行维护写。11个缺失方法 RED 转 GREEN 后，主控执行：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_review_comments.py tests/test_review_comment_http.py \
  tests/test_review_comment_composition.py tests/test_result_review.py \
  tests/test_continuation_results.py tests/test_prompt_queue_repository.py \
  tests/test_prompt_queue_authority.py tests/test_prompt_queue_lane.py \
  -q -p no:cacheprovider --tb=short
```

结果 `321 passed in 10.03s`。此组包含新增11项，前述425项仍是当时 checkpoint 的历史结果；两组不相加。CI规则 Ruff、Python AST、UTF-8/no BOM 与 diff 检查通过。

### R3、C、S 与 O 的实施证据（2026-12-02）

当前维护分支 `codex/agent-workbench-prompt-queue` 的切片checkpoint：R3 `e4a4410` / `fac395e`；C1 `8445ce3`、C2 `bd559e0`、C3与S4 root `3e6ebde`；S1 `7aa756f`、S2 `bcacd9d`、S3 `1b951bf`；O1 `3e99ab3`、O2 `446db9a`、O3 `b7fe425`。各组测试有交集，计数不能相加。原tarobird研究基线与AGPL独立实现边界没有改变。

- R3总控完整307passed270.26s（`/tmp/agent-fleet-r3-post-hardening-regression.log`），1440/390结果审查截图已检查。`fac395e`移除R3 index误含的C3 client import和release entry，同时保留工作树C3；隔离快照171passed/2subtests，另2个packager最初因临时git库缺HEAD失败，给临时库创建baseline后2passed2.06s，并非产品失败。
- C2总控原Run／Task／fixedpytest＋coordinator/control/input回归380passed60.84s（`/tmp/agent-fleet-c2-root-fresh.log`）。真实进程使用deterministic provider与DirectoryBackend，不是用户模型或sandbox上线验收；native findings／plan只做结构校验。结果hash在原writer再次核对、receipt-first lostresponse、unknown只显式reconcile都有负测。精确命令见[C计划](../../superpowers/plans/2026-12-02-collaboration-workbench.md#c2-fixed-execution-checkpoint--2026-12-02)。
- C3/S4总控完整前后端＋release **457passed，2subtests，64.63s**（`/tmp/agent-fleet-c3-s4-checkpoint-fresh.log`）；C3 token lookup有界VM预算补丁后84passed1.58s。Chrome使用已安装 `<playwright-runtime>` 与channel chrome；`/tmp/collaboration-shell-{1440,390}.png`总控已检查。浏览器backend响应为deterministicfixture，实际执行由C2原Run测试覆盖。
- S3总控accounts＋schema＋原workflow/provider联合286passed14.93s（`/tmp/agent-fleet-s3-root-fresh.log`）。S4 node POST来自原credential，GET来自原registeredroute和explicitfamily，report不能授权账户；四开关独立defaultfalse。S4 checkpoint时尚未接原Workflow health admission；后续S5a接线和独立证据见下一节。node currentfacts与operator UI继续实施，不能声称S整体完成。
- O2总控domain／repo／inbox／backup **154passed3.56s**（`/tmp/agent-fleet-o2-checkpoint-fresh.log`），O3总控service／worker／原observer／backup **289passed10.20s**（`/tmp/agent-fleet-o3-root-fresh.log`）。已覆盖MAX revisions、坏密文有界耗尽、lease、partial分页、read/revoke/mute/quiet/TTL竞态与gone/rebind；只用fake transport。精确命令与负测见[O计划](../../superpowers/plans/2026-12-02-durable-notifications.md)。

临时日志／截图不是发布制品；仓库测试与计划保留可复现命令。正式环境仍被完整production snapshot空间问题阻塞，无新的快照成功／解除证据，gate全部保持关闭。后续C正式root、D/G基础切片、S5a和O4的精确提交与证据见下一节；D并行执行、G硬预算／结算／公开投递、S node/UI与O5继续开发，不将阶段checkpoint记作长期任务结束。

### C root、D/G 基础、S5a 与 O4 的后续证据（2026-12-02）

| 切片与提交 | 总控独立验证 | 实际交付与限制 |
|---|---|---|
| C trusted root `6fd3883` | root composition focused 3passed1.28s；原交付／Workflow／D/G/O联合592passed22.11s | 显式可信 preset 展开到原 catalog／executor／target，原 worker 发布 exact artifact 与 evidence；deterministic provider fixture，不是用户模型或生产 sandbox |
| D2a `a19e64f` | migration／v1／backup／health联合334passed15.62s | 完整 platform＋artifact pre-DDL 备份、rowid／原对象保全、strict reader17；迁移不授予DAG创建和调度 |
| D3a `8abbcdb` | 原合同兼容＋projection／resolver415passed、30subtests11.49s | 所有 current output 与 producer generation／state核对，ready≤32只是图提案；无完整delivery facts则明确unavailable |
| G2a `1ef4268` | 原Task／profile／Q/N／合同联合1011passed9.83s | 原Task writer内finite hold、trace累计与child／receipt原子提交；原lease32候选游标。无执行硬预算与actual usage结算 |
| G2b `f0a5b21` | 上述G矩阵＋原auth／Run／source1150passed21.79s | 每call原runner认证与当前Task lease来源，提交前复验、同writer savepoint回滚；无public tool／route／native投递 |
| S5a `03782b2` | 原health／workflow／capability／input／account联合413passed13.40s | 原准入先过滤，health再缩小；账号fence先于platform writer，pin失败回滚原预算／输入outbox。节点与UI待完成 |
| O4a `3ed28de` | transport／notification／inbox／backup368passed10.46s | RFC ciphertext／JWT与独立解密、TLS验证和固定DNS peer、10秒total deadline；所有网络fixture |
| O4b `c36d5e9` | HTTP／composition／原inbox／release／backup586passed、3skipped、2subtests35.30s | 三gate独立关闭；trusted actor与原claim／source复验，正式callback先leases再最多1send；O5与真实设备未验收 |

D1 `dc0b900` 和G1 `8e0ad80` 的纯合同命令、各表中完整 fresh 命令与失败先行证据保留在 [D计划](../../superpowers/plans/2026-12-02-workflow-dag.md)、[G计划](../../superpowers/plans/2026-12-02-agent-delegations.md)、[C计划](../../superpowers/plans/2026-12-02-collaboration-workbench.md)、[S计划](../../superpowers/plans/2026-12-02-engine-health.md)、[O计划](../../superpowers/plans/2026-12-02-durable-notifications.md)。总控重新计算冻结SHA，并执行CI Ruff、Python3.10 AST和UTF-8/no-BOM检查；本机Python运行不冒充真实3.10 CI。O4b三项skip为旧Chrome/release测试缺 `FLEET_PLAYWRIGHT_MODULE`；后续浏览器使用上文已安装runtime，skip不计为通过。重叠矩阵计数不能相加。

本节记录的是上述早期 checkpoint 的边界；S 节点 metadata／解释 UI、O5a/O5b 和 Q/D/G 后续进展由下一节替代。D 原 writer 并行执行与 generation 失效、G 硬预算执行／持久结算／公开工具与 native 投递、N 原账户来源／launcher／真实 family/OS 仍待实施或验收。完整 production snapshot 空间阻塞没有新的解除证据；这些 checkpoint 均未生产部署。

### 2026-12-03 后续切片证据

以下提交均已在当前功能分支核对存在。每行只对应当时实际运行的命令；有交集的矩阵不能相加，也不表示整个仓库、真实供应商或生产环境验收。各计划保留 RED→GREEN、精确文件范围、命令与总控复核记录。

| 切片与提交 | 总控独立验证 | 已交付范围与明确限制 |
|---|---|---|
| S5b node `ed044e4` | `571 passed in 26.12s`；零 skip；[精确命令](../../superpowers/plans/2026-12-02-engine-health.md#s5b-fresh-verification--2026-12-02) | 显式 AGY 注册、只读 pinned metadata、原 node credential、每轮一账号和15秒总 deadline；quota／health unknown、capacity=0。macOS 上 fake WinAPI 测试不证明 Windows/NTFS 行为，无 provider／OAuth／quota 探测 |
| S 解释 UI `0059198` | `456 passed, 2 subtests passed in 44.88s`；[精确命令](../../superpowers/plans/2026-12-02-engine-health-explanation.md#independent-root-verification--2026-12-03) | 原 collaboration 步骤显式 GET；每个1440/390 viewport 8次解释 GET、0业务 POST，mount／resume 不自动查询；literal hostile markup、迟到响应与无横向溢出。截图已检查，无真实账号／额度证明 |
| O5a `3bf1c47` | `208 passed, 2 subtests passed in 48.73s`；[精确命令](../../superpowers/plans/2026-12-02-durable-notifications.md#o5a-browser-contracts-durable-recovery-and-pure-worker--2026-12-03) | 严格浏览器合同、原 token GET 恢复、跨 tab IndexedDB reservation 与通用 module worker；journal 只留 kind／device／token／revision／digest／time 和 metadata receipt，不存订阅 endpoint／key 或偏好编辑正文。不凭 pending／not_found／unavailable 证明原 POST 未提交 |
| O5b `e9b7bd5` | 29模块 `660 passed, 2 subtests passed in 185.83s`；零 skip；[总控集成记录](../../superpowers/plans/2026-12-03-workbench-notification-ui.md#root-integrated-acceptance--2026-12-03) | 原 Hub／cookie／SQLite／client／Workbench、1440/390 Chrome、原 worker URL 发布验证和 module 激活；预期 operator 先验防静默账号替换。权限为注入，未建立真实 PushSubscription、发送真实 provider 或验收手机后台到达 |
| Q／G3a1 `244d228` | 44模块 `1503 passed in 94.62s`；零 skip；[命令范围与记录](../../superpowers/plans/2026-12-03-delegation-queue-foundation.md#root-integration-verification--2026-12-03) | 原 rejected N fallback 的精确 permit、同 Task handle metadata 与 S→T source fence 直到原 Supervisor 事务关闭；无新 schema／route／scheduler，不启用 native G 或物理硬预算 |
| D2b `6b2c9c0` | 89模块 `2616 passed, 30 subtests passed in 454.63s`；零 skip／失败；[总控范围记录](../../superpowers/plans/2026-12-02-workflow-dag.md#d2b-implementation-evidence-and-remaining-boundary-2026-12-03) | 原库1–32节点持久创建／token恢复、reader18、v1-only调度／inbox、plain／encrypted backup与保留闭包；call-local SchemaCatalog 保留严格 inspector。无 DAG dispatch、reserve 或 coordinator |
| D2b exact-definition repair `134ac36` | root先复现6项 RED；修复后7模块 `261 passed in 19.78s`；[修复记录](../../superpowers/plans/2026-12-02-workflow-dag.md) | 建图前改用原 `validated_dag_definition`，拒绝 bool／float／str subclass／缺失 frozen slot。上一行扩大矩阵是该修复前的结果，未声称在此提交后重新执行 |
| D2b compact-output namespace repair `ef7f11dd` | root先复现2项 RED；修复后与 D2d1 联合九模块 `670 passed in 11.22s`、零 skip／失败；[独立修复记录](../../superpowers/plans/2026-12-02-workflow-dag.md#d2b-compact-output-namespace-repair--2026-12-03) | compact snapshot 的候选查询不依赖 `case_sensitive_like`；大小写 output 前缀别名不再被解析为合法输出，也不能靠过滤隐藏损坏行。该范围未重跑原89模块扩大矩阵 |
| D2d1 `c76429a0` | 九模块 `670 passed in 11.22s`、零 skip／失败；与上一行共用同一次矩阵，10个相关 Python 文件完整 Ruff 通过；[总控集成记录](../../superpowers/plans/2026-12-03-dag-execution-facts.md#root-integration-review--2026-12-03) | 原事务有界 facts／完整预算历史、code envelope 预读与原 D3a 纯 bridge；该 checkpoint 的 reader仅接受完整 inspector 验证的reader18；后续 `d7be799c` 显式增加经完整验证的reader19。无 admission、pin／root reserve／outbox／lease 写入，DAG执行 gate保持关闭 |
| D2e generation control（当前功能分支） | 历史范围：早期 Root control/repository/DAG 三模块 `92 passed in 6.89s`，后续同三模块 worker 复验 `109 passed in 7.21s`；准备仓库／集成子集 `65 passed in 17.81s`。范围有交集，不相加；[后续验证记录](../../superpowers/plans/2026-12-03-dag-generation-control.md#worker-follow-up-verification-record--2026-12-03) | 独立 `dag_control_enabled=False` 默认 gate；schema2 retry/invalidate 仅创建 selected + `dag_descendants` 新 generation，保留 sibling/历史、冻结 receipt replay/conflict 并对 active/unknown/held/isolation/cancelling fail closed。只做 control/history，不授予 dispatch、admission、provider、writer lease、usage settlement 或生产执行 |
| G2c `0034e37` | 20模块 `1162 passed in 37.00s`；零 skip／失败；[精确命令与总控记录](../../superpowers/plans/2026-12-03-delegation-execution-budget.md#root-integration-verification--2026-12-03) | 纯 exact attempt／三维预算／结算决策和原 Task 固定拒绝 G child 执行。生产实现目录为空；G held 不释放、不发 lease，普通 Task／历史证据不变。无 durable evidence writer、原子结算或公共／native 投递 |
| D2c1 `3d82b84` | `467 passed, 30 subtests passed in 15.77s`；零 skip／失败；[精确命令与 missing-slot 修复](../../superpowers/plans/2026-12-03-dag-isolation-registry.md#cross-review-missing-slot-repair--2026-12-03) | 纯 canonical root／ancestor／target identity、alias／overlap／uncomparable 与 frozen slot 复验；52项隔离测试包含于矩阵。无 I/O、持久注册、迁移、live probe、backend qualification 或 writer permit |
| Fixed-test pure proof / codec / usage reader（2026-12-04） | Root 精确六模块 fresh 选择：**560 passed, 3 skipped in 32.81s**；另一次 provider-admission safety 回归 **186 passed in 51.64s**。另有 proof **98 passed**、codec **81 passed**、DAG contract + codec **298 passed, 3 skipped**、reader **67 passed**、reader/safety/DAG-contract **334 passed, 3 skipped** 等专题选择；矩阵有交集，不相加 | 精确命令如下文 V1 记录；schema-2 request 显式含 `node_id`；proof/codec 为纯合同，未接 authenticated receipt writer、NodeJournal、Usage projector 或 DAG execution。usage reader 对所有输入始终返回 `None`，marker 不产生 zero settlement。无 live Linux qualification 或生产发布 |

O5b 首先通过真实 HTTP RED 证明只检查 `?v=` 可误收 SPA HTML；发布验证现在同时要求原 worker URL 的 exact bytes、JavaScript MIME、nosniff、无缓存和无 redirect。原 pane 恢复曾被 capability GET 阻塞1804ms，独立恢复修复后，在该 GET 继续挂起时 desktop／mobile pane 分别20／22ms恢复。这些是本地固定 fixture 证据，不是生产时延承诺。相关可重放测试为 `tests/test_notification_static.py`、`tests/test_verify_frontend_release.py` 和 `tests/test_notification_workbench_integration.py`。

### O5b browser/static release preflight refresh (2026-12-05)

Root re-ran the installed Chrome/Playwright browser and static release
boundary selection on the current feature branch:

```text
FLEET_PLAYWRIGHT_MODULE=/opt/homebrew/lib/node_modules/@playwright/mcp/node_modules/playwright \
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_verify_frontend_release.py tests/test_release_layout.py \
  tests/test_notification_workbench_integration.py \
  tests/test_workbench_notifications_frontend.py \
  tests/test_workbench_notifications_ui.py \
  -q -p no:cacheprovider --tb=short
```

Fresh result: **70 passed, 2 subtests passed in 30.28s**. The selection
covers 1440/390 browser shell integration, original Hub/SQLite composition,
lost-response and identity fencing, release layout/allowlist checks, and the
notification worker's exact URL, bytes, JavaScript MIME, `nosniff`, cache and
fallback rejection. It includes deliberate stale-byte, stale-entry,
wrong-version, missing-asset, SPA-fallback, MIME, cache and missing-header
failures; each was rejected by the verifier.

This is local L1/L2 evidence using fake browser ports and isolated Flask/
SQLite fixtures. It does not establish a real PushSubscription, phone OS
delivery, external provider acceptance, production deployment, rollback, or
any notification gate. No browser/package was downloaded and all notification
gates remain disabled. The reproducible checkpoint is [the browser/release
preflight plan](../../superpowers/plans/2026-12-05-browser-release-preflight-reverify.md).

本轮只读交审还核对了 D2d1 的9文件冻结及原报告的 fail-open／异常边界。修复后独立7模块命令如下；当次实际输出为 **644 passed in 8.32s**，总控同范围独立复验为 **644 passed in 8.37s**，8个 Python 文件完整 Ruff 通过。这些是扩大矩阵及正式 checkpoint 之前的交叉证据；随后提交为 `c76429a0`，不能把这两次运行累计，或用它们替代后续变更与发布验收。

```sh
python3 -m pytest \
  tests/test_workflow_dag_execution_facts.py \
  tests/test_workflow_dag_execution_reader.py \
  tests/test_workflow_dag_code_publications.py \
  tests/test_workflow_dag_execution_adapter.py \
  tests/test_workflow_dag_projection.py \
  tests/test_workflow_dag_resolver.py \
  tests/test_workflow_dag_repository.py \
  -q --tb=short --basetemp=/tmp/agent-fleet-d2d1-crossreview-20261203-v1
```

总控最终670项矩阵覆盖上述7模块及 `tests/test_workflow_dag_routing.py`、`tests/test_workflow_dag_inbox.py`，共9模块；实际输出 **670 passed in 11.22s**、零 skip／失败，日志 `/tmp/agent-fleet-d2d1-root-integration-20261203.log`。完整 Ruff 覆盖 D2d1 的8个 Python 文件及 `ef7f11dd` 的 repository／测试2文件。此结果属于 `ef7f11dd` 与 `c76429a0` 的同一联合复验，不与历史644项或D2b扩大矩阵相加。

[D2d1 计划](../../superpowers/plans/2026-12-03-dag-execution-facts.md) 的范围仅为同原事务的有界只读事实、code envelope 预读与原 D3a bridge。验证覆盖 output prefix 大小写别名、非法非零 current、TEMP 初始化／shadow、附加数据库、完整预算历史、missing nested frozen slot、递归本地 schema、envelope／source bundle／report／output artifact identity 冲突。unknown charge 保持 None，ready／material／AuthorizedInputs 均不替代原同事务 admission。

G 执行预算计划的[第9节可行性研究](../../superpowers/plans/2026-12-03-delegation-execution-budget.md#9-c1-and-e-read-only-feasibility-review--2026-12-03) 仍是评审中的 C1／E 提案，仅记录源码与无网络 fixture 研究；不构成 schema、生产实现、账号访问、provider调用或正向执行准入的交付。D2c2 的 reader19 观测注册已 checkpoint 于 `382f1769`，见下方新证据；没有生产注册 caller 或 DAG 执行资格。

本轮没有下载新浏览器；Chrome 使用已安装 runtime。AST `feature_version=(3, 10)` 只证明语法兼容，不冒充实际 Python 3.10 或 Windows CI。临时日志／截图是辅助证据，已提交 fixture、测试与计划是可复现记录。完整生产备份、发布／回滚、真实账号与模型、物理执行隔离、手机 OS 后台送达均未因此完成，所有新 gate 保持默认关闭。

## 2026-12-03 Reader19 隔离注册集成证据

`d7be799c` 在真实 **7 failed, 2 passed** 后修复 DAG create/replay/receipt 与执行事实 reader 的后继兼容；显式接受完整 inspector 验证的 `{18,19}`，未来 marker 或缺失 isolation 对象仍拒绝。九项兼容回归 **9 passed in 1.44s**；加上原 DAG/facts/routing/inbox 共十模块 **679 passed in 11.94s**，日志 `/tmp/agent-fleet-reader19-root-integration-20261203.log`。

`382f1769` 交付内部 append-only isolation observation registry：whole-platform prebackup、18→19 精确迁移、original-transaction lookup、replay/conflict、32绑定一次 SchemaCatalog、128-row keyset 历史 canonical 校验与 plain/encrypted restore。总控独立21模块 **1073 passed in 43.55s**、零 skip／失败，精确命令与范围见[Root 集成记录](../../superpowers/plans/2026-12-03-dag-isolation-registry.md#98-root-integration-review--2026-12-03)，日志 `/tmp/agent-fleet-d2c2-root-20261203.log`。四个新 Python 文件完整 Ruff 通过；五个原文件诊断集合与前驱一致，未新增诊断。原17/18声明及base/control/coordinator SQL经AST核对不变。

这两组矩阵有交集，不能相加；AST3.10不替代跨平台CI。迁移／注册默认关闭，无生产可信注册 caller、live probe、物理隔离 backend、admission 或 dispatch。历史观测可离线恢复不证明真实目录当前仍隔离。

### D2d3 只读界面与 Phase P 准备链（2026-12-03）

[D2d3 计划](../../superpowers/plans/2026-12-03-dag-readonly-operator.md) 记录原 owner-scoped HTTP、schema2 全图 DTO、历史预算精确求和及 null 语义、严格 parser 与 1440/390px Chrome。Root 最后联合命令 **268 passed in 68.98s**，零失败／跳过；独立后端矩阵 **733 passed in 22.51s**，覆盖范围有交集，不相加。新增恢复回归在临时还原旧判断后真实失败（等待按钮12秒超时，1 failed in 15.55s）；恢复修复后包含于268项。早先34项记录不能替代该新增回归，计划已纠正。DAG controls/integration/acceptance 保持拒绝，无 artifact bytes 读取或执行。

[Phase P 计划](../../superpowers/plans/2026-12-03-dag-phase-p-preparation.md) 的纯历史合同、严格 reader、原签名接收、原事务冻结、原公平协调器及全平台备份链已有 `a7e68699` checkpoint 和本地 L1/L2 整合证据。[P1 prior-code 计划](../../superpowers/plans/2026-12-03-dag-prior-code-preparation.md#root-integration-evidence--2026-12-03) 记录 exact consumed historical publication/source-bundle、原 Node receipt preflight 和 staged backup 链，当时 Root 聚合结果为 **929 passed、5 skipped**。reader20 的精确迁移、索引和旧 reader 拒绝已一起验证；当前工作树的后续修改可能仍未提交。准备链仍默认关闭、止于 `ready`，不代表真实 Node qualification、生产准备发布或 DAG dispatch/execution。

本轮后续回归补强了等待中的 publication pre-read 时间 fence：预读跨过 `wait_deadline` 时沿原 expiry writer 失败并保留 command/resolved snapshot，预读跨过 coordinator lease 时由原 lease/revision fence 返回 `lease_mismatch`，不产生 ready 或 revision 变化。两个专门回归 **2 passed**，协调器准备模块 **48 passed**；随后 P0/P1/D2e/Node/备份聚合 **1101 passed、5 skipped**，原 DAG/协调器/执行拒绝/迁移兼容聚合 **1591 passed、17 subtests**。这些矩阵有交集，不能相加；仅证明本地 L1/L2 时间边界，不开启 gate 或生产执行。

E1b HTTP 绝对 deadline 已 checkpoint 于 `71e50874`；[transport 计划](../../superpowers/plans/2026-12-03-http-absolute-deadline.md) 记录 DNS/connect/TLS/headers/body 共用 deadline、共享取消 Event、HTTP proxy/CONNECT 和无重试。focused42项、原兼容340项、补充188项均为本地 Python3.14 测试，范围有交集；没有 provider/Hub/Task wiring、真实账号调用或公开执行资格。

## V1 fixed-test provider admission denial 2026-12-03

权威计划是 [V1 Remote Fixed-test Zero-usage Proof Implementation Plan](../../superpowers/plans/2026-12-03-v1-fixed-test-zero-usage.md)。本轮已交付其中的限定安全切片：原 `UsageRepository.admit` 在同一 writer transaction 内先识别固定测试来源，再阻止 Fleet provider reservation；已有 pending reservation 或 settled usage event 也不能通过 replay 分支绕过该拒绝。普通 standalone Run 和非测试 model Workflow 的首次 admission、pending replay、settled replay 与原数值预算行为保持兼容。固定测试 worker 自身仍可按既有路径执行一次并发布结果。

本切片只证明 provider admission boundary。它不证明 Fleet provider token/request 已结算为精确零，不证明 Node 或 descendants 已停止，不证明 Linux sandbox 的网络／凭据权限，不证明第三方 API 或 CPU、存储、带宽等物理成本为零，也不打开 schema-2 DAG execution gate。固定测试 Workflow budget 继续保持 `unknown`，直到独立的 authenticated terminal proof、resource-stop proof、sandbox qualification 和原 projector 完整闭合。

附加的纯 proof building block 位于 [`fleet_core/workflow/fixed_test_terminal_proof.py`](../../../fleet_core/workflow/fixed_test_terminal_proof.py) 与 [`tests/test_fixed_test_terminal_proof.py`](../../../tests/test_fixed_test_terminal_proof.py)。它严格验证固定测试 terminal proof 的 canonical 24-field payload（22 个证据字段加 `schema_version` / `proof_type`），并在 command/report/resource closure 已由调用方提供且 provider events/reservations/tokens/requests 均为精确零时返回 pure zero verdict；2026-12-04 专项 **98 passed**，包括 frozen-slot 伪造和 bounded JSON 负例。该模块没有 receipt authentication、Node attestation、Linux resource observation 或 Hub Usage writer/projector 接线，pure verdict 不能改变当前 `unknown` settlement 边界。

独立 schema-2 result adapter 位于 [`fleet_core/workflow/fixed_test_result_codec.py`](../../../fleet_core/workflow/fixed_test_result_codec.py) 与 [`tests/test_fixed_test_result_codec.py`](../../../tests/test_fixed_test_result_codec.py)。它保留 `RemoteTestResult` schema-1 parser 的 exact field set，使用单独的 v2 encode/parse 入口要求 terminal proof，并核对 report hash、JUnit hash、固定 recipe、executor identity、bounded JSON 和 ensure-ascii outer receipt size。2026-12-04 codec 专项 **81 passed**；exact `tests/test_workflow_dag_fixed_test_contract.py` + `tests/test_fixed_test_result_codec.py` 联合 **298 passed, 3 skipped**。DAG request/result 的纯合同与 codec 分别位于 [`dag_fixed_test_contract.py`](../../../fleet_core/workflow/dag_fixed_test_contract.py) 和 [`dag_fixed_test_codec.py`](../../../fleet_core/workflow/dag_fixed_test_codec.py)，schema-2 request exact keys 已显式加入 `node_id`，并与 request/result/executor/proof identity 关联校验。它们仍未接原 Command receipt writer、NodeJournal、Hub Usage projector、DAG admission/dispatch 或正向执行 gate。

只读 usage candidate 位于 [`hub/infrastructure/workflow_fixed_test_usage.py`](../../../hub/infrastructure/workflow_fixed_test_usage.py) 与 [`tests/test_workflow_fixed_test_usage.py`](../../../tests/test_workflow_fixed_test_usage.py)。它对所有输入始终返回 `None`，包括测试注入 future accounting marker 且结构看似完整的路径；marker 是数据，不是 zero-usage authority。2026-12-04 专项 **67 passed**；exact `tests/test_workflow_fixed_test_usage.py` + `tests/test_v1_fixed_test_zero_usage.py` + `tests/test_workflow_dag_fixed_test_contract.py` 选择 **334 passed, 3 skipped**。它不写数据库、不生成 marker 或 settlement、不修改原 projector、不读 ArtifactStore、不调用 Node/provider；原 budget 保持 `unknown`。

Root 2026-12-04 fresh fixed-test 命令为：

```bash
PYTHONPATH=. python3 -m pytest -q \
  tests/test_fixed_test_terminal_proof.py \
  tests/test_fixed_test_result_codec.py \
  tests/test_workflow_dag_fixed_test_contract.py \
  tests/test_workflow_fixed_test_usage.py \
  tests/test_workflow_node_sandbox_identity.py \
  tests/test_workflow_node_sandbox_qualification.py
```

结果 **560 passed, 3 skipped in 32.81s**。该矩阵包含 pure proof/codec/contract、usage safety、Node sandbox identity 与 qualification 选择；本地 qualification tests 不代表 live Linux cgroup/namespace qualification。它与上列专项和子集有交集，不能相加。

历史证据仅用于界定此前范围：proof/codec/reader 曾记录 `43/46/8/54/73/115`，早期聚合记录 `296/186/122`，均不能代表 2026-12-04 当前全部切片已通过。provider-admission 安全切片曾报告 `44 passed in 16.38s`、`170 passed, 1 skipped in 50.31s`；Python 3.10 环境的尝试因缺少 Flask 未启动。Root 2026-12-03 加入普通 Workflow marker edge regressions 后运行 `python3 -m pytest tests/test_v1_fixed_test_zero_usage.py tests/test_workflow_budget.py tests/test_platform_usage.py tests/test_workflow_test_execution.py tests/test_remote_workflow_test_execution.py tests/test_workflow_dispatch.py -q --tb=short` → **186 passed in 53.06s**；专用模块此前为 **50 passed in 21.24s**。这些是历史范围；`c22973bf` 的 Root fresh safety 复验为 **186 passed in 51.64s**，不与历史结果相加，也不代表全预算验收。实现文件为 [`hub/infrastructure/usage_repository.py`](../../../hub/infrastructure/usage_repository.py) 与 [`tests/test_v1_fixed_test_zero_usage.py`](../../../tests/test_v1_fixed_test_zero_usage.py)；计划限制见 [Completion Record](../../superpowers/plans/2026-12-03-v1-fixed-test-zero-usage.md#completion-record)。

## 2026-12-04 只读发布与沙箱边界

最近一次只读 AWS 检查记录：free 约 **16.45 GiB**、使用率约 **74%**；transcript 约 **19.3 GB** 且 rollback-compatible；**7 个完整 DB snapshots**；Muse 约 **1.06 GB**；9 项 code 约束中有 5 项会触发 `unsnapshotted_database_code_changed`。这些是历史只读观察，不代表当前实时空间或 release capacity，不解除完整 production snapshot／release／rollback 的证据阻塞。不得绕过 receiver，也不得删除 rollback 所需快照；所有新 gate 继续关闭。发布边界见 [交付第 6 节](delivery.md#6-发布回滚与运维交接)。

[Linux sandbox controller](../../superpowers/plans/2026-12-03-linux-sandbox-controller.md) 初始实现提交为 `157dbe4c`；限额初始化恢复 fail-closed 修复为 `b010eae9`。Root fresh `tests/test_linux_cgroup_controller.py` 为 **34 passed, 1 skipped in 0.18s**；Ruff CLI、`py_compile` 与 `git diff --check` 通过。该本地 fixture 选择不构成 live Linux qualification；测试只用显式 monkeypatch 的临时目录，live Linux 测试需要管理员提供 delegated cgroup parent。实现覆盖有限 process-domain 控制、claim、kill 与 closure 基础，不包含 namespace qualification、network denial、source-tree/Git confinement 或 disk enforcement；未连接 Node runtime、receipt writer、NodeJournal、Usage projector 或 DAG execution，也不开启生产 gate。

另有 [D2d4 原 writer budget observation 记录](../../superpowers/plans/2026-12-03-dag-atomic-admission.md#d2d4-original-writer-budget-observation-checkpoint-2026-12-04) 的精确九模块选择 `872 passed in 48.78s`，仅证明 bounded same-writer budget observation，不证明 admission 或执行。Node authorization、authenticated receipt/settlement、真实 Linux qualification 与生产发布仍需独立证据。

### NodeJournal snapshot/legacy hardening（`1bd608e9`）

NodeJournal 原子身份关联的后续修复已提交为 `1bd608e9`。显式 `BEGIN` 让 primary journal row 与 `command_dag_bindings` side association 在同一 SQLite read snapshot 内校验；初始化迁移将已有 side row 但缺少 primary-row marker 的关联标记为 `(0, unverified, NULL)`，此标记持续 fail closed，不能因 side row 被删除而回退成普通 legacy command。`get`、`pending_receipts`、`acknowledge_receipt` 等路径仍先验证关联，损坏 DAG terminal receipt 不会上传或被确认清除。

提交后独立 fresh 命令覆盖 `tests/test_node_journal_dag_binding.py`、`tests/test_node_journal_command_binding.py`、`tests/test_platform_journal_admission.py`、`tests/test_platform_delivery.py`、`tests/test_platform_remote_delivery.py`、`tests/test_platform_node_http_e2e.py`：**109 passed in 2.69s**。Agent 另报告 Ruff、`py_compile`、`git diff --check` 通过；此处的 fresh pytest 由 Root 在当前 commit 上重跑。该证据只覆盖 NodeJournal 本地身份/outbox 完整性，不是 sandbox pin、真实执行、Hub authenticated result receipt、Usage settlement、live Linux qualification 或生产发布证据。

### DAG admission readiness audit（2026-12-04）

只读复核确认，当前没有可独立实现且安全的 DAG admission precheck writer：`admit_step`、CapabilityRepository admission、budget reservation/settlement/projector 对 schema-2 仍拒绝；预算 observation 是同一原库 writer 内的 bounded read-only decision，root charged fields 是 child settlement 的聚合投影，不可再加到 child occupancy 上。schema-2 Node result consumer 仍拒绝执行；NodeJournal side association 仅为本地身份事实；reader20 和 platform backup 仍拒绝 dispatch/root/child/capability-hold/writer-lease execution footprint。跨节点 input receipt 证明接收已授权输入，不证明 fixed-test terminal result 或资源域 closure。下一切片需作为一个原事务纵向闭环实现：原 admission + root/child envelope 的同事务约束 + capability/dispatch association + Node retained physical pin/stop proof + 原 authenticated receipt + settlement/projector + cancellation/recovery + backup reader。该审计没有修改代码，也没有把 precheck 写成 grant。

## 2026-12-04 DAG fixed-test implementation checkpoint

### Continuation checkpoint: read-only authority seams

`DispatchAuthorityObservation` in `hub/infrastructure/agent_delegation_repository.py` reuses the original Task/delegation admission checks inside a caller-owned read-only transaction. It validates the original database path, active transaction, `query_only=1`, foreign keys and attachment namespace, compares the supplied Task snapshot with the persisted row, and returns an immutable observation. A valid delegation still reports `execution_supported=False` and `dispatch_allowed=False`; no permit, lease, attempt, usage, command or scheduler is created. Delegated snapshot drift retains the persisted held reservation and current attempt references while ordinary non-delegated mismatch has no reservation. Fresh four-module delegation verification: **580 passed**; the focused mismatch regression was **3 passed, 50 deselected**. Scoped Ruff ignores only the pre-existing import-order diagnostic `I001`; `py_compile` and `git diff --check` pass.

`hub/infrastructure/workflow_fixed_test_reader21.py` is a same-connection **first-admission intent observer** for a narrow pre-execution schema-2 envelope. It requires parent marker 21 plus the exact leaf catalog, recomputes the workflow definition digest, checks the admitted step/contract/source/registration, rebuilds trusted `RegisteredNodeInputs`, and requires exactly the source alias with `.tar`; it then validates intent dispatch, zero child reservation, held capability/binding/lease and reserved root. It rejects terminal/unknown/bound state and returns all authority flags false. It performs bounded `SELECT`/`PRAGMA` reads and never installs schema, advances markers, creates Command/Run, settles usage or releases occupancy. It does **not** authenticate the earlier `artifact.receive` command/outbox/signature/result; the embedded receive receipt remains context data. Fresh aggregate/candidate/backup verification: **26 passed**. Migration is separately implemented behind its gate, but a complete admitted-history backup/restore consumer remains unavailable.

`hub/infrastructure/workflow_fixed_test_dispatch_reader.py` performs same-writer recovery lookup for the exact schema-2 dispatch. It validates reader-21 context, registration, dispatch, the derived command ID, signed Command, capability binding, and command outbox in the caller-owned original Workflow transaction. A valid bound Command returns only an immutable `ExecutionBinding(kind="external", run_id=None)` observation; a missing Command returns unknown while retaining occupancy and disallowing create. It does not inspect terminal receipt/proof or grant execution, release, or settlement authority. Focused reader verification: **69 passed**; the adjacent six-module regression was **220 passed** plus the existing Node execution RED (`dag_fixed_test_execution_unavailable`). The reader has no production caller yet; the dedicated same-writer recovery adapter is described below.

The notification bootstrap preflight in `PlatformRepository._inspect_reader_schemas` now reuses `notification_schema.inspect_schema` before baseline DDL and again under the existing writer lock. Installed notification declarations are validated even when API, migration and dispatch gates are off; malformed/future/partial/orphan declarations fail closed, while missing optional storage remains valid. Fresh notification/platform/inbox/backup matrix: **260 passed**. Details and failure-first evidence are recorded in [notification bootstrap preflight](../../superpowers/plans/2026-12-04-notification-bootstrap-preflight.md).

当前分支 `codex/tarobird-deep-development` 的新增切片已建立本地 checkpoint，release 仍未完成：

- `hub/infrastructure/workflow_fixed_test_schema.py` 是 candidate reader-21 leaf inspector，只检查冻结 fixture extension，不更新父 reader marker，也不安装 DDL。它要求原 main DB 活动只读事务、FK/query-only、无 attachment/TEMP shadow，并有界校验 context、qualification、dispatch、可选原 command shape 和 terminal proof canonical links。`tests/test_workflow_fixed_test_schema.py` 与 aggregate observer 的 Root fresh 选择为 **180 passed**。该 inspector 未覆盖全图 admitted root/child/hold/binding/lease/receipt/history closure，也不是 migration、backup 或执行授权。
- `hub/domain/workflow_fixed_test.py` + `tests/test_workflow_dag_fixed_test_context.py` 提供 structural context/history/candidate 校验。它保留 reader20 preparation contract；caller-supplied link tuple不是 SQLite/Commands/ArtifactStore 证据，也未接 writer。精确 fresh `python3 -m pytest tests/test_workflow_dag_fixed_test_context.py tests/test_workflow_dag_preparation_contract.py tests/test_workflow_dag_execution_facts.py -q` 为 **519 passed in 3.09s**。
- `hub/domain/workflow_fixed_test_settlement.py` + `tests/test_workflow_fixed_test_settlement.py` 只从 caller-supplied proof/receipt/report/resource/provider-zero facts 生成 immutable `execution_authorized=False` observation。它不写 usage event、不修改 budget、不释放 reservation，也不接原 projector。Root fresh budget/provider-deny/pure settlement 选择为 **279 passed**；这不是 zero settlement authority。
- `tests/test_workflow_dag_fixed_test_admission.py` 使用真实 coordinator 与 signed source receipt 到 `ready` 后，调用现有 CapabilityRepository v1 admission，观察到 `workflow_schema_unsupported` 并验证 execution tables、workflow revision/event、step 均无变化，专项 **1 passed**。这只记录目前 v1 fence 正确拒绝 schema-2，不是新 DAG admission 的 RED/GREEN 或能力交付。
- end-to-end RED fresh observations：`tests/test_workflow_dag_fixed_test_dispatch.py` **1 failed** after first claim with `dag_fixed_test_execution_unavailable`; `tests/test_workflow_dag_fixed_test_integration.py` **1 failed** with original workflow at `ready` and zero fixed-test commands/runner/output/receipt/settlement. The initial v1 delivery characterization was `1 passed, 1 failed` because the legacy route rejects schema-2 with `workflow_schema_unsupported`; it is superseded by the dedicated authority matrix below, while the legacy rejection remains required. These failures intentionally remain; do not count them in passing totals.

## 2026-12-04 admission 与 settlement follow-up

- `WorkflowFixedTestCandidateReader` 和 `WorkflowFixedTestAdmission` 现在要求 trusted `RegisteredNodeInputs`，由同一 writer snapshot 校验 owner/workspace/node、唯一 source alias 和 exact suffix，并把 alias map 传给原 `_command_set`。重签 `artifact.receive` 后将 `.tar` 改成 `.zip` 的真实 RED 已 GREEN；该 admission 仍是 candidate-only、default-off，并且 `execution_authorized=False`。
- admission independent review 覆盖跨 owner/workspace capability occupancy、held/isolated lease、orphan fixed context、dispatch/context scope mismatch、MAX_BINDINGS rollback、qualification/registration scope、caller prior writes、namespace/factory guard 和无 Command/Run/provider/Node external effects。Fresh `python3 -m pytest tests/test_workflow_fixed_test_admission_review.py tests/test_workflow_fixed_test_atomic_admission.py -q --tb=short`：**60 passed in 47.31s**；与 candidate/prior-code 一并复验的选择为 **84 passed**。
- `hub/infrastructure/workflow_fixed_test_settlement.py` 是 same-writer settlement contract placeholder；`settle_in_writer()` 当前在任何 SQL 前返回 `dag_fixed_test_settlement_unavailable`。它不创建 synthetic Run、不调用 `UsageRepository.settle()`、不生成 fake zero usage event，也不把缺失/unknown receipt 解释成 zero。`tests/test_workflow_fixed_test_settlement_authority.py` 保留一个真实 RED：完整 typed proof/evidence 仍因缺少原 Command、NodeJournal、ArtifactStore 和 reader-21 projector consumer 而失败。
- 新增 [fixed-test settlement consumer 计划](../../superpowers/plans/2026-12-04-dag-fixed-test-settlement-consumer.md)，冻结同 writer command/result/publication/physical-stop proof、root/child settlement、late receipt、unknown occupancy、duplicate replay 和 rollback matrix。该计划与 admission 代码均未接 production composition，不能作为执行或结算能力交付。
- 新增 [fixed-test dispatch/Node consumer 计划](../../superpowers/plans/2026-12-04-dag-fixed-test-dispatch-consumer.md) 与 `tests/test_workflow_fixed_test_dispatch_review.py`。合法 schema-2 command 和 recovered `manual_only` path 各保留一个真实 RED：当前分别在 `dag_fixed_test_execution_unavailable` 前失败，且 `FixedTestRunner` 不会被调用或自动重跑。
- 新增 [fixed-test historical delivery consumer 计划](../../superpowers/plans/2026-12-04-dag-fixed-test-delivery-consumer.md)、`hub/infrastructure/workflow_fixed_test_delivery.py` 与 authority tests。真实 reader-21 admission、签名 Command、NodeJournal provenance、历史 source pin 和 ArtifactStore 输出在 dedicated authority fixture 中闭合，fresh `tests/test_workflow_dag_fixed_test_delivery.py tests/test_workflow_fixed_test_delivery_authority.py` 为 **15 passed**。覆盖 reader-21 context、签名 Command、NodeJournal provenance、历史 source pin、ArtifactStore barrier、prepared publication、重复回放和 rollback；旧 v1 delivery 对 schema-2 明确返回 `workflow_schema_unsupported`，不放宽 v1 guard，也不把 schema-2 伪装成 v1。
- 新增 [reader-21/migration/backup 计划](../../superpowers/plans/2026-12-04-dag-fixed-test-reader21-backup.md) 与 reader-21 authority characterization。`PYTHONPATH=tests python3 -m pytest tests/test_workflow_fixed_test_schema.py tests/test_workflow_fixed_test_reader21_backup_authority.py tests/test_workflow_dag_preparation_backup.py -q --tb=short` fresh 为 **256 passed in 46.20s**；leaf inspector 为 True 仍不改变 parent reader 对 marker 21 的 `unsupported_workflow_schema` 拒绝。
- 新增 [fixed-test control/recovery 计划](../../superpowers/plans/2026-12-04-dag-fixed-test-control-recovery.md) 与 `tests/test_workflow_fixed_test_control_authority.py`。fresh 为 **7 passed, 1 failed**：严格 request/unknown-retention/default-off 边界通过，但 authenticated no-start/physical-stop release 仍因缺少原 Command/NodeJournal consumer 而 fail closed；lease expiry、missing receipt 和 transport acceptance 都不释放占用。
- 新增 [fixed-test settlement authority reader](../../../hub/infrastructure/workflow_fixed_test_settlement_reader.py) 与 `tests/test_workflow_fixed_test_settlement_reader.py`。它只在 caller-owned 原 writer snapshot 中读取 parent marker=21、DAG leaf/context、原 Command、认证 NodeJournal receipt、dispatch、child/root budget、capability/lease、Run 和 provider usage 事实；所有结果固定 `settlement_ready=false`、`settlement_authorized=false`、`physical_stop_authority=false`、`publication_verified=false`、`occupancy_retained=true`。与 pure settlement 合计 fresh **28 passed**，malformed scope、wrong marker、missing provenance、unknown/failed receipt、无写入和 SQL trace 均有覆盖。`WorkflowFixedTestSettlement.settle_in_writer()` 仍保持 `dag_fixed_test_settlement_unavailable` RED。
- 新增 [fixed-test final integration audit 计划](../../superpowers/plans/2026-12-04-dag-fixed-test-final-integration.md)。最新聚合命令覆盖 fixed-test、DAG fixed-test、receipt provenance、budget、Command/Node assembly 选择，fresh 为 **786 passed, 8 skipped, 6 intentional RED**。RED 分别是 control release、settlement writer、Node runner 两个 dispatch probe、manual-only recovery 和 original coordinator 端到端；coordinator 停在 `ready`，Node 返回 `dag_fixed_test_execution_unavailable`。该 authority graph、两 ready/max_parallel、prior-code、crash/concurrency、Linux qualification、物理 stop 和 gate 条件均保持未完成。

2026-12-04 continuation fresh aggregate (after read-only slices): **930 passed, 8 skipped, 6 intentional RED**. The six retained failures are control no-start/physical-stop release, settlement writer, first-claim Node runner, valid schema-2 dispatch review, manual-only recovery lookup, and original coordinator-to-settlement integration. The dispatch recovery reader is a testable same-writer seam with no production caller yet; current red tests must remain real.

跨模块选择有交集，不相加。Python 运行环境为 3.14/macOS；没有独立 Linux Node/cgroup delegation，未验收 namespace/network/disk/source-tree confinement、物理 stop/crash proof、Hub-authenticated terminal receipt、Usage projector、reader21 whole-pair migration 或 backup/restore。所有正向 gate 继续关闭。对应完整分期与后续验收见 [执行计划 checkpoint](../../superpowers/plans/2026-12-03-dag-fixed-test-execution.md#execution-checkpoint--2026-12-04)。


### Same-writer recovery adapter and integrated continuation verification

[The recovery adapter](../../superpowers/plans/2026-12-04-dag-fixed-test-dispatch-recovery-adapter.md) calls the dispatch reader exactly once and returns immutable facts. A matching external binding has only `ExecutionObservation(state="unknown", evidence_source="unknown")`; `unknown` or `expired` Command status returns a deferred result with no binding. Missing, malformed or conflicting lookup also retains occupancy and never allows create, execution, release or settlement. Only the reader's bounded exception type is normalized; unexpected exceptions and forbidden-call probes remain visible. The final focused recovery suite has **99 passing cases**.

Root independently ran the following union after the final recovery input checks:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workflow_fixed_test_dispatch_recovery.py \
  tests/test_workflow_fixed_test_dispatch_reader.py \
  tests/test_workflow_dispatch.py tests/test_remote_workflow_test_execution.py \
  tests/test_notification_bootstrap_schema.py tests/test_notification_composition.py \
  tests/test_notification_repository.py tests/test_notification_service.py tests/test_notifications.py \
  tests/test_workbench_inbox_repository.py tests/test_workbench_inbox_migration.py \
  tests/test_platform_backup.py tests/test_platform_backup_encrypted.py \
  tests/test_delegation_execution_admission.py tests/test_agent_delegation_repository.py \
  tests/test_agent_delegation_service.py tests/test_delegation_execution.py \
  tests/test_workflow_fixed_test_reader21_aggregate.py \
  tests/test_workflow_fixed_test_reader21_candidate.py \
  tests/test_workflow_fixed_test_reader21_backup_authority.py \
  tests/test_workflow_fixed_test_schema.py -q -p no:cacheprovider --tb=short
```

Result: **1201 passed in 200.72s**. This selection covers the specified continuation slices and compatible v1 paths. It excludes the six existing execution integration REDs; their latest full fixed-test evidence remains `930 passed, 8 skipped, 6 failed`. These counts overlap and are not additive. The all-generation history inventory and first atomic dispatch writer are subsequent slices and are not covered by this result.

### TaroBird current-main source refresh and FT-1/FT-2 (2026-12-04)

The comparison document records a read-only source refresh against [`cloveric/tarobird` main at `b7d75766e4e65a7e81adbbe38344c0cc64a016ac`](https://github.com/cloveric/tarobird/commit/b7d75766e4e65a7e81adbbe38344c0cc64a016ac). GitHub repository metadata reported approximately **219453 KB** and the recursive tree contained **5845 entries**. To avoid downloading the large repository, the review used the tree API and individual small raw-text files. No upstream project was installed or executed.

| Upstream source at the pinned commit | SHA-256 of locally read text | Evidence used in the comparison |
|---|---|---|
| [`README.zh-CN.md`](https://github.com/cloveric/tarobird/blob/b7d75766e4e65a7e81adbbe38344c0cc64a016ac/README.zh-CN.md) | `903e49c9e6629d7c8b66d911f25e573596a0db75ff999d0b59a155f7257c40de` | Current product-level Host, cross-host Team work, direction-based permission and legacy Agent Bus wording; treated as product claims. |
| [`docs/architecture-notes.md`](https://github.com/cloveric/tarobird/blob/b7d75766e4e65a7e81adbbe38344c0cc64a016ac/docs/architecture-notes.md) | `491ef26bc666de895c0a95e4e836a3088035e6a93be846e1b819c356b6be044b` | One execution core behind Hub/Gateway/CLI/BUS entry points, adapter and state ownership. |
| [`docs/client/architecture.md`](https://github.com/cloveric/tarobird/blob/b7d75766e4e65a7e81adbbe38344c0cc64a016ac/docs/client/architecture.md) | `8ab9d6cae2774cf420e3e1b49fd93d302f8105d7c813bbb7e3c34b250e4fb5f6` | Durable message/event delivery, cursor and snapshot recovery, file hash receipts, relay versus Host identity. |
| [`docs/bus-protocol.md`](https://github.com/cloveric/tarobird/blob/b7d75766e4e65a7e81adbbe38344c0cc64a016ac/docs/bus-protocol.md) | `fca0142a7530f5028d301ab8ac8a6b5875af293809da58a09923e0767d20b6c7` | Versioned loopback Bus contract, structured retry semantics and cancellation limits. |
| [`src/bus/bus-server.ts`](https://github.com/cloveric/tarobird/blob/b7d75766e4e65a7e81adbbe38344c0cc64a016ac/src/bus/bus-server.ts) | `6ea4bdc29e06abe4466d5f06ae4b3a4de7f4c7886c88de5a8561261b44fa9f44` | Current source-level body/concurrency bounds, bearer/peer checks and connection abort handling. |
| [`src/hub/dispatch.ts`](https://github.com/cloveric/tarobird/blob/b7d75766e4e65a7e81adbbe38344c0cc64a016ac/src/hub/dispatch.ts) | `ad995fa15be23783f1b41dbc3a59994daa968511c559cd487c8f7cacb3250602` | Dispatch ticket/attempt and uncertain remote start, stop-intent and retry-state implementation. |
| [`src/hub/state-backup.ts`](https://github.com/cloveric/tarobird/blob/b7d75766e4e65a7e81adbbe38344c0cc64a016ac/src/hub/state-backup.ts) | `6b3e0f5d1c83f5189059f7f8098a1139a8d0d68a979ced5009c59b7fbb1c23bb` | State backup lock, SQLite snapshot, file hash manifest, external engine state and restore checks. |

The source refresh only supports a versioned architecture comparison. It is not a threat-model audit, TaroBird runtime test, feature parity claim, performance comparison or production qualification. Older links in the original comparison section remain pinned to their historical source baseline.

FT-1/FT-2 were independently re-run by the root integrator in the current feature worktree and recorded in the history/atomic-dispatch checkpoint:

- `tests/test_workflow_fixed_test_history_reader.py`: **61 passed in 71.52s**.
- `tests/test_workflow_fixed_test_dispatch_writer.py`: **50 passed in 61.62s**.
- History + writer union: **111 passed in 146.61s**.
- Adjacent admission/recovery/reader21/delivery/v1-remote regression selection: **321 passed in 297.44s**.
- Command/capability/delivery regression selection: **214 passed in 17.94s**.
- Ruff CLI, `py_compile`, UTF-8 without BOM, and `git diff --check`: passed.

The root-run regression selections were:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workflow_fixed_test_history_reader.py \
  tests/test_workflow_fixed_test_dispatch_writer.py \
  -q -p no:cacheprovider --tb=short

PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workflow_fixed_test_atomic_admission.py \
  tests/test_workflow_dag_fixed_test_admission.py \
  tests/test_workflow_fixed_test_admission_review.py \
  tests/test_workflow_fixed_test_dispatch_reader.py \
  tests/test_workflow_fixed_test_dispatch_recovery.py \
  tests/test_workflow_fixed_test_reader21_aggregate.py \
  tests/test_workflow_fixed_test_reader21_candidate.py \
  tests/test_workflow_fixed_test_delivery_authority.py \
  tests/test_workflow_dispatch.py \
  tests/test_remote_workflow_test_execution.py \
  -q -p no:cacheprovider --tb=short

PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_capability_dispatch.py \
  tests/test_platform_delivery.py \
  tests/test_platform_remote_delivery.py \
  tests/test_platform_command_timing.py \
  tests/test_platform_command_reconciliation.py \
  tests/test_capability_coordinator.py \
  tests/test_capability_workflow_lifecycle.py \
  -q -p no:cacheprovider --tb=short
```

The two new slices do not connect the writer to the coordinator or a Node consumer, do not authenticate a terminal result, and do not alter the existing backup or Node claim refusal. Their results are separate overlapping selections, so the counts must not be added. The six intentional full-chain execution REDs recorded above remain open until the corresponding original authority paths exist.

### Root integration follow-up: lifecycle ownership and parent cancellation (2026-12-05)

Independent review reproduced a file-descriptor lifetime race in the Linux
fixed-test controller. Two concurrent `confirm_closed()` calls could both read
the same retained descriptor, then the second `close()` could close an
unrelated descriptor after the OS reused its number. The test
`test_concurrent_confirm_closed_cannot_close_reused_fd` failed before the fix
with `OSError: [Errno 9] Bad file descriptor`, demonstrating the unrelated
handle had been closed. A dedicated controller lifecycle lock now serializes
`observe()`, `execute()`, `confirm_closed()` and `release()` while retaining a
separate result-socket lock. `stop()` continues to call the original cgroup
kill authority without waiting for that socket lock. The companion concurrent
release regression verifies `_release_kernel()` runs once.

Fresh local command:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m pytest -q \
  -p no:cacheprovider --tb=short \
  tests/test_linux_sandbox_controller.py \
  tests/test_linux_sandbox_keeper.py \
  tests/test_linux_cgroup_controller.py
```

Result after both concurrency regressions: **171 passed, 1 skipped in 1.22s** on committed controller `a7291735`. The skip
is the opt-in Linux qualification on this macOS host; these fixtures do not
prove live namespaces, delegated cgroup enforcement, network denial, seccomp
or physical stop. Task D parent-cancel was independently reviewed with no
blocking finding; its focused test passed **37 cases**, and the original
G/Task/cancel matrix passed **719 cases in 11.15s** in Root’s independent run. Root also reran the adjacent profile/account/auth/schema selection: **286 passed, 1 skipped in 19.34s**; the skip requires the browser module and is not browser acceptance. The implementation keeps dispatched
and unknown attempts held and does not treat event delivery, command enqueue or
process exit as provider-stop or zero-usage evidence; see the [Task D plan](../../superpowers/plans/2026-12-05-delegation-parent-cancel-fanout.md).

Task D was committed as `115a8e36`. A subsequent controller review reproduced a
second ownership race: concurrent stop/stop or stop/closure could both consume
the same recovery authority after partial acquisition. Both parameterized
regressions failed before the fix. Recovery transfer now holds the common state
lock and installs exactly one original controller, without taking the result
socket or execution lifecycle lock. The same three-module command above returned
**173 passed, 1 skipped in 1.88s** after this repair; scoped Ruff, compilation,
UTF-8/no-BOM and diff checks passed. See [controller recovery ownership](../../superpowers/plans/2026-12-05-linux-fixed-test-controller.md#root-recovery-ownership-review-2026-12-05).

## 2026-12-05 固定测试纵向切片证据

本轮把可独立验收的 Node、coordinator、物理关闭合同和原 Task 取消切片分别提交，保留所有缺少真实 authority 的 RED，不把 fixture 通过当作生产执行。

| Slice | Commit | Fresh evidence | Boundary |
|---|---|---|---|
| Task D parent-cancel fanout | `115a8e36` | 原 G/Task/cancel **719 passed in 11.15s**；相邻 profile/account/auth/schema **286 passed, 1 skipped in 19.34s**；skip 需要 `FLEET_PLAYWRIGHT_MODULE` | 原 Task 同事务取消后代、持久 intent、旧 child retry fence；已派发/unknown held；没有 provider stop、zero usage 或后台恢复 worker |
| Linux controller lifecycle/recovery | `42401e48`（基于 `a7291735`） | controller/keeper/cgroup **173 passed, 1 skipped in 1.88s**；Ruff/compile/encoding/diff 通过 | macOS fixture 不构成 Linux qualification；远端 Linux 实际 runtime inventory 因 `/lib`、`/lib64`、`/usr` 符号链接边界返回 `sandbox_symlink_escape`，descriptor 随后关闭；没有 Node 接线或 physical release |
| Node exact source reader | `9c49322d` | receive/transfer/recovery/source scope **133 passed in 10.53s**；安全 Ruff 通过 | `open_received_for_step()` 绑定原 authenticated scope、ready journal、descriptor 和全量哈希；不执行 source、不证明 sandbox/terminal/settlement |
| Default-off fixed-test coordinator | `01b52feb` | 专项 **20 passed in 15.15s**；coordinator/preparation/budget/writer **445 passed in 125.38s**；Ruff 通过；原 positive integration **1 failed in 1.40s**，step=`ready`、graph=`running`、dispatch/runner/receipt/settlement 全为 0 | 开发 fixture 可调用原 admission/writer；production composition 明确拒绝 fixture authority，schema-2 inspect/recovery、Node execution、closure/settlement 未接 |
| Trusted Node admission resolver | `b329d303` | `tests/test_workflow_fixed_test_admission_resolver.py` **33 passed**；request/context、command/args digest、capability、boot/resource/qualification、pin drift、forged frozen DTO 与 I/O purity 均覆盖 | 只消费 caller-owned 原始 `DagAdmittedTestContext`、`NodeSandboxQualification` 与原 pin resolver；不从 wire request 重建 authority，不打开 source/controller，不授予 execution |
| Node receipt composition plan | `29936f02` | 原 Node integration probe **3 failed**，均保持 `dag_fixed_test_execution_unavailable`；计划审计 concrete Linux authority、closure provenance 和真实 provider caller 前置条件 | 未实现 concrete Node provider；当前 controller/closure 事实不足以安全组合，不能用 fixture 或复制 DTO 伪造 qualification、terminal receipt 或 physical stop |
| Deferred controller materialization and handle fencing | `b48fe81b` + `5c98c250` + `8aa266d4` | controller/keeper/cgroup **179 passed, 1 skipped**；focused controller **57 passed**；handle 生命周期/id reuse 竞态有专门负例 | 只保留 deferred materialization authority；当前 macOS fixture，真实 Linux runtime inventory 仍因 `/lib`、`/lib64`、`/usr` symlink boundary 返回 `sandbox_symlink_escape`；不构成 qualification 或 physical stop |
| Fixed-test captured-output validation | `eb8305ff` | focused capture validation **12 passed** | 精确 runner/capture 结构检查；不代表真实 pytest、Linux namespace、terminal receipt 或 settlement |
| Durable provider result inside execution fence | `9b0a204a` | NodeJournal/consumer/runtime/receipt 相关九模块 **245 passed**；provider return 后仍在原 execution fence 内耐久写入 verified result | 消除 success proof 丢失窗口；仍无真实 provider/physical closure，process exit 不能作为 stop 或 zero-usage 证据 |
| Retained fixed-test closure publication | `defa8b5f` | focused publication **8 passed**；publication + closure + reader + physical + settlement **54 passed, 1 intentional RED** | 使用现有 ArtifactStore `put_stream()`/`mark_ready()` 并回读 manifest/bytes；失败返回 unknown 并保留 occupancy；不创建 terminal proof、不调用 NodeJournal、不授予 settlement |
| Same-writer settlement authority recheck seam | `54f117d1` | writer 专测 **23 passed**；settlement/closure/reader 组合 **76 passed, 1 intentional RED**；`py_compile` 与 `git diff --check` 通过 | 在 caller-owned 原 writer transaction 中重读 authenticated receipt、scope、proof identity 与 occupancy；缺 reader-21 closure publication、physical-stop authority 或 durable zero-usage lineage 时保持 `dag_fixed_test_settlement_unavailable`，不写 budget、lease、capability 或 usage |
| Physical resource closure contract | `6252f3c9` | closure **28 passed**；closure/terminal/DAG **359 passed, 3 skipped**；closure+settlement authority **28 passed, 1 intentional RED** | 版本化 canonical envelope 只验证 identity/shape/zero-provider declarations；不认证 controller provenance、NodeJournal、ArtifactStore 或 settlement authority |
| Node first claim and execution fence | `32d763fc` + `9b0a204a` | nine-module Node selection **245 passed**；durable handoff regression now writes the verified provider result inside the original execution fence；原三个 positive/recovery probes仍保持真实 RED | durable journal identity、opaque one-use claim、POSIX fence、lookup-only recovery 和 deferred occupancy；provider-return→`journal.finish()` success proof 丢失窗口已在 Node handoff seam 收口；无 live Linux provider、authenticated Hub receipt 或 settlement |

### Admitted fixed-test backup/offline validator (`09780f21`)

`09780f21` extends the staged backup validator to the exact reader-21 admitted fixed-test shape. It validates all retained generations, the signed schema-2 Command and receive envelopes, source artifact owner/hash/size, outbox idempotency, capability and writer-lease occupancy, and the complete cross-table scope closure. Plain and encrypted restores preserve history and enter an explicit frozen/quarantine projection: pending command leases are cleared, the outbox is quarantined, child/root occupancy becomes `unknown`, and held capability/writer leases remain retained. Restore never resumes, releases, settles or creates a new command.

Root's fresh five-suite selection on 2026-12-05 was **334 passed in 105.02s**. This is an offline structural and recovery consumer only. It does not authenticate a NodeJournal terminal receipt, prove Linux physical stop, publish a terminal closure, or authorize zero-usage settlement.

### 2026-12-06 authority-bound fixed-test slices

- `9779f5f2` hardens the schema-2 closure contract. Issuance checks issuer
  provenance before and after the exact retained-authority callback, rebind
  revalidates issuer fields, and copied/reparsed facts cannot recover authority.
  The focused closure suite is **39 passed**; this remains a pure contract with
  no provider, Linux qualification, receipt, settlement or release gate.
- `fe006f22` adds the fail-closed Linux retained-slot observation seam.
  `LinuxSandboxController.slot_facts()` rejects closed, fenced, uncertain and
  incompletely initialized controllers. `retained_slot_snapshot()` performs
  two observations under one lifecycle lock and binds the exact retained root
  and controller descriptor identity. The adapter/controller selection is
  **72 passed, 1 skipped**; the skip is the opt-in live Linux qualification.
  This is still a local L1 contract and does not implement the
  `SandboxControllerHandle` qualification adapter or open `_supported_controller()`.
- The schema-2 publisher extension in the current working checkpoint accepts
  only canonical bytes paired with the exact issued closure, terminal proof and
  retained authority. It rechecks authority and transaction state after the
  ArtifactStore read, returning `unknown` on revocation or conflict. Publisher
  plus closure/reader/settlement/Node-claim selection is **243 passed**.
- The Hub authenticated closure reader extension keeps schema-1 compatibility,
  parses schema-2 wire bytes, requires the original retained authority to rebind
  facts by object identity, and exposes issuer provenance only as descriptive
  observation. The focused reader selection is **24 passed**; it performs no
  SQL/filesystem I/O and does not authorize settlement, execution or release.
- `ad61d581` adds a fail-closed `SandboxControllerHandle` adapter around one
  exact retained `LinuxSandboxController` and caller-owned slot anchors. The
  adapter serializes observe/stop/close/release, retains baseline observation
  and descriptor identity, requires the controller's exact closure evidence,
  and leaves `_supported_controller()` permanently false. Adapter, slot
  authority and qualification fixture selection is **88 passed**; this is
  controller plumbing only and is not live Linux qualification, provider
  availability, physical stop, NodeJournal or production evidence.
- `5d10b5c9` adds a pure two-pass composition slice with proof-free result-facts
  value, a provisional authority-issued closure, and one-shot composition from
  a published closure artifact to the terminal proof/result. Its focused suite
  is **9 passed**; the related contract/physical-closure/publication selection
  is **288 passed, 3 skipped**. The extracted canonical payload helper keeps
  the first-pass digest identical to `DagFixedTestResult`; the composer performs
  no ArtifactStore I/O, provider work, NodeJournal work, settlement or gate
  change. It remains a contract slice and is not a production caller.
- The current lifecycle slice adds `DagFixedTestProviderLifecycle` and a
  six-case pure contract suite. It enforces exact retained authority identity
  and the ordered `prepare → verify_admission → materialize → seal/re-observe
  → execute_once → validate_captured → close → issue_closure → publish →
  assemble` boundary. Unknown closure/publication permanently retains
  occupancy and cannot be retried through that lifecycle instance. The slice
  performs no provider, filesystem, Linux, NodeJournal, ArtifactStore or
  settlement I/O; it is safe to adopt as a provider caller contract but does
  not make the provider available. The focused suite is **6 passed** with
  Ruff, `py_compile`, UTF-8/no-BOM and `git diff --check` clean.
- The NodeJournal closure-publication lineage slice adds
  `DagFixedTestClosurePublicationLineage` plus a durable
  `fixed_test_closure_lineage` replay fence. `record_fixed_test_closure_lineage`
  requires the exact consumed opaque claim, the same journal instance, the
  current execution fence, a running command row and a matching DAG
  association. Identical replay returns the original canonical row; changed
  artifact/result/binding fields, malformed storage and association drift fail
  closed. The result handoff also rejects a published lineage whose execution
  result digest does not match the verified result. The focused Node claim
  selection is **69 passed**. The lineage is
  descriptive publication provenance only and does not establish physical
  stop, terminal receipt authenticity, zero usage, settlement, release or
  provider availability.

- `72e409a3` adds `DagFixedTestProviderAuthorityBinding`, a pure caller-bound
  contract layered over the retained lifecycle. It keeps the exact original
  admission, source receive receipt and controller materialization handle,
  records materialized entries, requires the handle to be closed before
  seal/re-observe, and forwards exact result/closure/publication identity to
  the existing lifecycle. Copied receipts/handles, out-of-order sealing,
  invalid entry lists and unknown publication retain occupancy and fail closed.
  The focused suite is **6 passed**. It performs no source, Linux, provider,
  journal, ArtifactStore, settlement or release I/O and does not change the
  provider gate.

- `97b7604e` adds descriptor-relative source materialization to the retained
  controller boundary. `extract_source_stream_to_fd()` accepts only the
  caller-owned retained directory descriptor, performs descriptor-relative
  `O_NOFOLLOW`/exclusive creation, rejects path/link/sparse/special-file,
  duplicate, reserved-entry, digest and trailing-byte violations, and removes
  only files and directories created by that call when cancellation or failure
  occurs. The exact caller descriptor remains open and owned by the caller.
  `LinuxSandboxController.stop()`, `confirm_closed()` and `release()` now
  fail closed while that write handle is open, so a retained write capability
  cannot be mistaken for a closed physical domain. The focused source/controller
  selection was **142 passed**. Follow-up `28e6ba4e` closes duplicate descriptors
  when non-inheritable setup fails, cleans partial output for callback/archive
  exceptions, checks cancellation immediately before success, and applies exact
  `100644`/`100755` modes with `fchmod`; the combined source/controller/
  qualification selection is **214 passed** and the materialization-focused
  selection is **9 passed** after `826e5d15` added control-exit cleanup,
  final-member cancellation and duplicate-fd regression coverage. This is
  L1/L2 local evidence only; it does not
  enable `_supported_controller()`, live Linux qualification, provider
  availability, Node execution, terminal receipt, settlement or release.

- `2386a7d5` adds the production-consumer prerequisite seam
  `FixedTestProviderAuthority`. `NodeRemoteTestExecutor` now requires the
  caller-owned provider to confirm the exact retained admission before it can
  call `execute()`; a missing callback or a value-equal copied admission
  fails closed with an uncertain provider-authority result and does not open
  source material or invoke the runner. The command-consumer focused suite
  is **57 passed**. This is an authority prerequisite only: it does not
  implement a concrete provider, qualify Linux, enable `_provider_available`,
  create a terminal receipt, settle usage or release occupancy.

- Recovery consumer audit (2026-12-06) revalidated the existing
  `workflow_fixed_test_dispatch_recovery` boundary: it performs one
  caller-owned same-writer lookup, returns deferred `unknown` for missing,
  malformed, expired or uncertain bindings, preserves occupancy, and never
  creates a second Command/Run/outbox or invokes the runner. Fresh recovery
  verification is **99 passed**; the recovery/reader/legacy execution union is
  **224 passed**. There is still no production composition and no terminal,
  release or settlement authority.

- Settlement consumer audit (2026-12-06) confirms that
  `WorkflowFixedTestSettlement.settle_in_writer()` must remain fail closed.
  The reader can recheck reader-21 context, original Command, authenticated
  NodeJournal receipt, occupancy and usage facts, but the database still lacks
  a durable closure-publication record containing canonical closure bytes or
  digest/size/source-receipt binding, and it lacks authenticated retained
  physical-stop and provider-zero lineage. Fresh settlement/closure selection
  is **82 passed, 1 intentional RED** with
  `dag_fixed_test_settlement_reader21_required`; no zero settlement or release
  may be inferred from an empty usage table, a `succeeded` journal label,
  process exit or a DTO.

These slices close transport and observation contracts only. The four full-chain
RED probes remain intentionally real: concrete Node provider execution,
lookup-only recovery, same-writer zero settlement and live Linux qualification
are still unimplemented. Production gates remain off.

### 2026-12-06 cross-platform and release audit

The independent release audit rechecked the current feature branch against the
Q/W/N/R/C/D/G/S/O work packages. Each package has reproducible L1/L2 contract,
SQLite, HTTP or local-browser evidence, but none has current L3/L4 evidence:

| Package | Current evidence | Missing release evidence |
|---|---|---|
| Q queue | Repository/service/authority/HTTP/dispatcher/lane/integration history and the recorded **1503 passed** matrix | Real nodes, cross-platform production pilot, L3/L4 and rollback |
| W workbench | Typed refs, account isolation, recovery, notification UI, local Flask/SQLite and 1440/390 browser evidence | Real Muse/provider/account, production release and rollback |
| N native control | N1–N9 contracts, codecs, owned attachments, queue lanes, fallback and publisher; Windows/macOS CI definitions | A current CI run, real family accounts/launchers, interrupt/stop and L3 evidence |
| R result review | Immutable results, AEAD comments, queue association, strict HTTP/UI recovery | Real model result, cross-node receipt, production release and rollback |
| C collaboration | Fixed presets, trusted roots, original delivery, HTTP/UI and Chrome 1440/390 evidence | Real model/sandbox/Node execution and production evidence |
| D DAG | Schema-2 parser, persistent graph, readers, generation/admission/dispatch seams and fixed-test slices | Four full-chain REDs remain: Node runner, valid dispatch, manual recovery and settlement |
| G delegation | Grant/trace/parent-cancel/held occupancy and read-only authority evidence | Hard-budget execution, durable usage settlement, public/native delivery and real provider |
| S selection | Passive node metadata, quota/health explanation and 1440/390 browser evidence | Runtime occupancy, live quota/capacity, Windows/NTFS qualification and automatic selection |
| O notifications | Browser journal, settings, schema preflight and local release/browser fresh evidence: **70 passed, 2 subtests** | Real PushSubscription/provider, mobile background delivery, public origin and rollback |

The repository CI definition covers Linux, Windows, macOS, package, receiver,
frontend public verification and deployment jobs. A workflow definition is not
a current run or release receipt. Historical AWS disk, snapshot and rollback
values remain read-only observations and cannot prove the current production
snapshot, deployment or recovery path. No receiver was bypassed, no rollback
data was deleted, and all gates remain closed.

这些选择相互重叠，不能相加。完整 vertical chain 仍未闭合：trusted registration/qualification、controller 两阶段 materialization 的真实 Linux 实例、Node fixed runner 的真实 provider caller（当前只有 record-only caller contract）、authenticated terminal receipt、Hub receipt-bound reader、same-writer zero settlement 与 physical release 均待实现。生产 gates、provider adapter、公开执行工具和发布均保持关闭。当前四个真实 RED 为：`test_admitted_dag_command_first_claim_reaches_fixed_test_runner`、`test_valid_schema2_command_reaches_runner_and_returns_terminal_result`、`test_manual_only_recovery_must_not_rerun_when_lookup_is_missing`、`test_schema2_terminal_receipt_settles_zero_on_original_writer`；它们分别暴露 Node consumer/recovery 与 settlement writer 尚未接通，必须保持 RED。

## 2026-12-07 reader-22 closure persistence (historical persistence checkpoint; superseded for lifecycle status)

本轮在 `codex/tarobird-deep-development` 上完成了 reader-22 closure persistence 的工作区实现。它与 TaroBird 研究中“durable message/receipt 只在拥有生命周期的 Hub/Gateway authority 写入、transport/unknown 不替代执行完成”的原则一致，但没有把上游消息回执直接当成 Fleet physical-stop 或 settlement authority。

### 实现事实

- `workflow_fixed_test_closure_schema_meta` 与 `platform_fixed_test_closure_publications` 是 reader-22 的 additive successor schema；reader-21 继续拒绝 marker/table 22。
- `CommandRepository.record_receipt()` 现在在同一 caller-owned 事务中依次持久化 provenance、NodeJournal receipt、closure publication 和 terminal command state。closure 输入必须显式提供 bounded canonical bytes、lowercase SHA-256、size、source receipt digest 和 `published|unknown` state；exact replay 保留原 timestamp 与 bytes，冲突和缺失 fail closed。
- `/api/platform/v1/nodes/.../receipt` 在 HTTP 边界校验显式 `closure_publication` envelope；但后续 issuer-envelope → SQL reader 路径仍有接线缺口，见 [最新集成状态](#2026-12-05-final-development-state)。因此 reader-22 的 HTTP/persistence 选择不能单独证明 schema-2 issuer envelope 已端到端可读。
- `read_authenticated_fixed_test_closure_in_writer()` 与 settlement reader 只产生 authenticated closure observation；`physical_stop_authority=False`、`settlement_authorized=False`、`occupancy_retained=True` 仍是固定边界。
- plain/encrypted backup restore 保留 closure bytes/digest/size/source receipt digest，command 进入 `unknown` quarantine，budget/root reservation 进入 `unknown`，capability reservation 和 DAG writer lease 保持 `held`，`PRAGMA foreign_key_check` 为空。缺失、篡改 bytes/digest/size/source digest 均拒绝。

### Fresh verification

```text
PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_workflow_fixed_test_backup_offline_validator.py \
  tests/test_workflow_fixed_test_reader21_backup_authority.py \
  tests/test_workflow_fixed_test_receipt_provenance.py --tb=short
100 passed in 108.25s
```

Ruff 对本轮相关 Python 文件通过；`compileall`、UTF-8/no-BOM 与 `git diff --check` 在提交前仍需由总控重新执行。reader-22 专项选择中的 settlement positive test 仍为 intentional RED：`dag_fixed_test_settlement_reader21_required` → `dag_fixed_test_settlement_unavailable`。这证明真实 settlement writer、physical-stop/provider-zero lineage 尚未接通，不能通过 synthetic Run、empty usage、process exit、DTO 或 lease expiry 关闭。

### 仍未完成与下一步

本轮不提供 Node closure producer、真实 Linux qualification、concrete provider/runner、authenticated production terminal caller、physical stop、provider-zero settlement、release 或 production gate。下一阶段按 [Tarobird 深度开发计划](../../superpowers/plans/2026-12-05-tarobird-deep-development.md) 拆为 AF-1 qualification authority、AF-2 retained provider caller、AF-3 stop/provider-zero settlement lineage、AF-4 native account/workspace binding reader、AF-5 bounded parent-cancel recovery worker；[本地缺口审计](research/agent-fleet-gap-audit.md) 给出每项依赖与 retained RED。


## 2026-12-07 AF-2/AF-4/AF-5 continuation (historical; superseded by current root stage summary)

本轮三个并行切片均保持默认关闭和 caller-owned 边界。它们补齐了长期开发计划中的保守合同与恢复能力，但没有制造缺失的生产 authority。

### AF-2 retained provider caller

- `tools/platform/workflow_fixed_test_provider_caller.py` 新增 `RetainedFixedTestProviderCaller`。caller 只记录原调用方已完成的 lifecycle 操作，要求 retained bundle、command、authority、admission、qualification、pin、source receipt、controller/materialization handle、execution fence、closure、publication/artifact 保持 exact identity。
- 缺失、复制、顺序错误、fence 丢失、publication drift/unknown 或重复调用进入不可重试 `unknown`，occupancy 保持 retained。`fence_held=True` 只是 caller 报告，不代表 NodeJournal fence、Linux physical stop 或 provider-zero。对象没有 callback、I/O、runner、NodeJournal 写入或 `.execute()`，`_provider_available()` 和 production composition 未改变。
- caller 与相邻 lifecycle/authority/closure/source/NodeJournal 选择：**239 passed**。

### AF-4 Codex binding reader

- `hub/infrastructure/runtime_input_binding_repository.py` 只消费显式注入的 `read_runtime_input_binding_readonly(session_id, actor)`，校验 immutable launch/account/attachment snapshot 的 owner、account revision、workspace、runtime generation、turn digest、固定 engine protocol/version、attachment identity；missing/revoked/detached/stale/wrong owner/workspace/generation 均 fail closed。
- `RuntimeInputService` 在原 outbox writer 内重新读取并要求完整 binding 一致；gate off、非 Codex family 或缺 source 时不进入 source。Claude/Pi/ACP、真实 launcher/family/OS 继续 unsupported。
- binding reader/native input/service 选择：**173 passed**。

### AF-5 parent-cancel recovery worker

- `hub/application/task_cancel_recovery_worker.py` 使用 bounded keyset scan、same-writer snapshot/CAS revalidation 和原 Supervisor idempotency key。事件与 control 在 Task writer 事务外执行；event publish-before-ack、duplicate worker 与 crash recovery 只重复同一事件/控制。unknown/dispatched hold 保留，cancelled child 不 revive。
- 真实 `EventPublisher` 返回 `durable=false` 的 ephemeral event 时不确认 intent，pending 保留并计入 error；worker lifecycle default-off，`wire_task_recovery()` 只构造，`start_task_recovery()` 才显式启动。
- worker 专项：**43 passed**；worker + config/bootstrap 相邻选择：**67 passed**；原 G/Task/cancel matrix：**719 passed**。

### Status and limits

- AF-1 qualification authority remains blocked: no trusted Hub-owned current registration source for physical resource/profile/runtime/launcher/namespace/source alias is present, and no caller-supplied table will be treated as authority.
- AF-3 settlement remains intentionally blocked. The reader-22 closure association is authenticated persistence only; physical-stop/provider-zero lineage and the original settlement writer are absent.
- The retained Node provider, original Codex launcher/account source, real Linux qualification, terminal receipt, release and production gates remain unverified.

Historical commands executed by the root agent are recorded here: AF-4/native input **173 passed**, AF-2 caller/adjacent **239 passed**, reader-22 persistence **100 passed**, AF-5 worker **43 passed**, and the legacy cancellation matrix **719 passed**. The later integrated state and its two open handoff defects are recorded below.

<a id="2026-12-05-final-development-state"></a>

## 2026-12-05 latest fixed-test integration state (historical; superseded by the 2026-12-06 root stage summary)

本节保留较早集成快照及失败定位。后续进展以 [总控阶段总结](#2026-12-05-root-stage-summary) 为准；其中 provider 摘要链已取得更新的专项通过证据。不同测试选择覆盖范围不同，不累计；以下历史结果不代表最新工作树已被完整重跑。

| 检查 | 命令/来源 | 最新结果 | 当前含义 |
|---|---|---:|---|
| Provider + qualification observation + settlement lineage 联合选择 | `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider tests/test_workflow_fixed_test_provider.py tests/test_workflow_fixed_test_qualification_observation.py tests/test_workflow_fixed_test_settlement_lineage.py --tb=short`；root 独立运行 | **80 passed, 1 failed in 211.97s** | 唯一失败为 lineage result digest handoff：`journal_fixed_test_lineage_result_conflict`，上层归因为 `dag_fixed_test_first_claim_unavailable`。AF-1 正在修 Journal 摘要链；AF-2 concrete provider 仍在集成，不能据 80 项通过宣称正向 execution 闭环。 |
| Provider 单模块/相邻选择 | provider agent 报告 | **13 passed, 1 failed** | 同一 journal digest handoff 冲突的较窄选择；联合选择 80/1 是更新、更完整的 root 证据。 |
| schema-2 closure issuer envelope → SQL reader | root 源码审查；`hub/infrastructure/workflow_fixed_test_receipt.py:225-231`；characterization 在 `tests/test_workflow_fixed_test_settlement_lineage.py:444` | 缺陷已定位，尚未报告修复 | parser 从 issuer envelope 取 `.closure` 后，将 inner canonical bytes 与 outer envelope 比较，触发 `workflow_fixed_test_closure_noncanonical`。reader-22 additive persistence 与其 100 passed 选择仍有效，但不能据此称 schema-2 issuer-envelope 正向路径完整。AF-3 修复 receipt envelope → SQL reader → backup 的原路径。 |
| 正向 Node/coordinator/settlement probes | root 最新运行；`tests/test_workflow_dag_fixed_test_dispatch.py`, `..._review.py`, `..._integration.py`, `tests/test_workflow_fixed_test_settlement_authority.py` | **5 failed in 13.34s** | 保留真实 RED：`dag_fixed_test_execution_unavailable`、runner/manual-only 预期失败以及 settlement `reader21_required → settlement_unavailable`；coordinator 为 `step=ready`、`graph=running`，执行/receipt/settlement/release 指标为 0。不可改写成 xfail 或全绿。 |
| Coordinator recovery | `tests/test_workflow_fixed_test_coordinator_recovery.py`；root 最新运行 | **17 passed in 145.28s** | 覆盖 gate-off、异常 Command/outbox、pause/cancel/drain/qualification expiry、fence 与原事务只读查询；属于恢复边界证据，不证明正向执行。 |
| 基础跨包抽样 | root 最新运行：workbench service、review comments、collaboration workbench、engine health routing、prompt queue dispatcher、notification bootstrap schema、native control HTTP、runner config | **270 passed in 29.09s** | 八模块基础抽样，不是全量回归；原 gap-audit T3 的 270/8.29s 是较早历史结果。 |
| W metadata reader | root 独立定向运行 | **22 passed, 50 deselected** | 与已提交 `be9c1de7` 的 W 八模块 fresh **305 passed in 8.58s** 相互补充，不能相加。 |
| AF-1/AF-3 observation/lineage 相邻选择 | 子 agent 报告；未作为本节 root 独立 fresh 命令 | **121 passed** | 仅记录 agent 报告的相邻合同选择；不代表 authority 已安装，也不抵消联合选择 80/1 或上述 SQL reader 接线缺口。 |
| AF-3 codec | 子 agent 报告 | **81 passed** | 纯 codec/合同范围，不证明 envelope 到 SQL reader、backup 或 settlement writer 的集成。 |

修复优先级由当前责任分工确定：AF-1 收口 NodeJournal lineage 的 result digest 一致性；AF-3 修复 receipt issuer envelope 到 SQL reader 与 backup/restore 的同路径消费。修复后需复跑 provider/qualification/lineage 联合选择、receipt/closure/backup 选择及五个正向 RED 探针。生产 gate 仍关闭；本地 L1/L2 接线修复可沿原 caller-owned authority 验证，无须虚构另一份 authority。


<a id="2026-12-05-qwo-audit"></a>

## 2026-12-05 Q/W/N/R/C/S/O browser and platform audit

本轮由审计子 agent `/root/qwo_cross_package_audit` 在当前 `codex/tarobird-deep-development` 工作树执行可重复的本地 fixture/Playwright/跨平台边界测试。命令使用已安装 Playwright module，没有下载依赖、连接生产或修改生产数据；各选择存在交集，结果不能相加。这里是本次审计 fresh 命令记录，不是总控全量回归。

| 工作包 | Fresh 命令选择 | 结果 | 证据边界 |
|---|---|---:|---|
| Q | `tests/test_prompt_queue_contract.py`, `test_prompt_queue_repository.py`, `test_prompt_queue_authority.py`, `test_prompt_queue_dispatcher.py`, `test_prompt_queue_lane.py`, `test_prompt_queue_inbox.py`, `test_prompt_queue_telemetry.py` | **140 passed** | SQLite/HTTP/fixture；不证明生产节点、真实账号或 L4 发布。 |
| W | workbench service/frontend/browser/inbox/Muse/notification frontend selection | **107 passed** | 含本地 Playwright fixture；不证明真实 Muse account、生产浏览器或外部 source。 |
| N | native HTTP/frontend/lane/service/binding/Codex runtime/receipt selection | **237 passed, 1 failed（已修复）** | 唯一失败是历史测试仍断言 `binding_reader is None`；更新为验证 fail-closed adapter 已安装且 source 为 None 后，相关 native/binding 回归 **161 passed**。未取得真实 launcher/family/OS。 |
| R/C | review comments/result review/workflow review/collaboration/browser/deeplink selection | **304 passed** | 本地 Flask/SQLite/Node/Playwright fixture；不证明真实模型语义质量或生产 workflow。 |
| S | `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests FLEET_PLAYWRIGHT_MODULE=/opt/homebrew/lib/node_modules/@playwright/mcp/node_modules/playwright python3 -m pytest -q -p no:cacheprovider tests/test_engine_health.py tests/test_engine_health_accounts.py tests/test_engine_health_routing.py tests/test_engine_health_workflow.py tests/test_engine_health_frontend.py tests/test_engine_health_composition.py tests/test_engine_health_root.py --tb=short` | **246 passed in 15.79s** | `/root/qwo_cross_package_audit`；本地观测与浏览器 fixture；quota/capacity unknown 仍不授予自动执行。 |
| O | `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests FLEET_PLAYWRIGHT_MODULE=/opt/homebrew/lib/node_modules/@playwright/mcp/node_modules/playwright python3 -m pytest -q -p no:cacheprovider tests/test_notification_service.py tests/test_notification_repository.py tests/test_notification_workbench_integration.py tests/test_notification_workbench_integration.py tests/test_workbench_notifications_ui.py tests/test_workbench_notifications_frontend.py tests/test_notification_bootstrap_schema.py tests/test_notification_http.py tests/test_notification_http_identity.py --tb=short` | **191 passed in 36.49s** | `/root/qwo_cross_package_audit`；命令按历史执行记录保留重复的 `tests/test_notification_workbench_integration.py`；本地 service/SQLite/Playwright UI fixture；没有真实 PushSubscription、provider 或手机后台到达。 |
| Cross-platform | `test_cross_platform_agents.py`, Windows process/runner/temp-volume/artifact, Linux cgroup/keeper/slot/launcher/parity selection | **293 passed, 3 skipped** | macOS 主机上的 Windows fake API 与 Linux skip 只证明合同兼容；3 skip 是平台条件，不能计作通过，也不构成 Windows/NTFS、Linux namespace/cgroup 或生产资格。 |

Playwright module used: `/opt/homebrew/lib/node_modules/@playwright/mcp/node_modules/playwright`; Node `v26.9.0`; Python `3.14.8`. 历史文档中的 `236 passed`、`253 passed`、`660 passed` 等仍保留为历史 checkpoint，不能与本轮 fresh 结果混称。当前本轮没有真实 Windows、Linux 或移动设备执行环境，因此 L3/L4、真实 Push 到达、生产 snapshot/release/rollback 仍未验证。

<a id="2026-12-05-w-metadata-reader-fix"></a>

## 2026-12-05 W metadata reader fix

审计子 agent `/root/qwo_cross_package_audit` 在共享工作树先加入行为 RED，再修改 `_task_metadata_connection()` 与 `get_session_account_binding()`。修复根因是严格要求 `connection.row_factory is sqlite3.Row` 会拒绝合法的审计包装 factory，而常量 `SELECT` 探针既不能证明实际 metadata row contract，也未将 `KeyError`/`IndexError` 统一为 typed error。修复现在通过 `PRAGMA database_list` 的命名列验证真实 `main` 路径；metadata 查询继续显式使用 `main.`，不读取 body、不改变 caller-owned transaction/row factory/query_only/foreign_keys/database attachments；非命名或异常 row shape 转为 `sqlite3.ProgrammingError`。caller writer 不被全局强制 `query_only=ON`。

Fresh verification：

```text
python3 -m pytest -q tests/test_workbench_readonly_authority.py tests/test_delegation_queue_foundation.py tests/test_prompt_queue_authority.py tests/test_runtime_input_binding_reader.py tests/test_runtime_input_service.py tests/test_runtime_input_queue_fallback.py tests/test_runtime_input_queue_fallback_http.py tests/test_native_control_http.py --tb=short
305 passed in 7.37s
```

定向 RED→GREEN 为 7 failures 后 21 passed；root 独立 W 八模块 fresh 为 **305 passed in 8.58s**。`ruff check` 安全规则（含 F401）、`compileall`、UTF-8/no-BOM 和 `git diff --check` 通过。该修复已随 `be9c1de7` 提交，未修改 gate、文档以外的生产代码范围或提交历史。
