# AGY 多账号并行终端对话实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use `executing-plans` to implement this plan task-by-task in the current conversation. Steps use checkbox (`- [ ]`) syntax for tracking. Do not delegate unless the user explicitly requests it.

**Goal:** 同一台电脑的两个终端分别选择两个已登录 AGY 账号，同时执行任务、继续多轮对话和回答审批；账号、原生会话、工作目录、取消操作与恢复状态相互隔离。

**Architecture:** CLI 提供可读的会话界面，首次任务复用 operator HTTP → Task → Runner → 官方 `agy acp`，后续消息与审批复用 SessionService → 签名 Supervisor → 原生 session/resume。为 Runner 首轮和 ControlClient 续聊增加同一个跨进程、有上限的执行准入层。CLI 不直接读取 Google 凭据，不将 ACP JSON-RPC 当成 TTY，也不从终端直接签发节点控制命令。

**Tech Stack:** Python 3.10+、现有 Flask/SQLite/Ed25519、OwnedLock/进程身份检查、现有 ACP transport/runtime、现有终端输入输出设施、pytest 与真实进程协议 fixture。首版不新增第三方运行依赖。

**状态：** 2026-12-05 已在 `codex/agy-parallel-terminal-chat-20261205` 实现执行层并发与终端持续对话，正在完成发布门禁；公开PR190已创建（初版head9cd7a2c7，CI47516038356）。分支基于重新获取的公开 main `a3198b3b0680d413c1528042f2fde9d54bdef09f`，主工作树保持不动。尚未合并或部署，本机签名客户端尚未升级，也未开启并发2。

**本地执行证据（分组有重叠，不合计）：** 执行层/Supervisor/续聊/真实双账号集成回归355 passed、2平台跳过、6子测试；CLI/恢复/终端97 passed、1平台跳过；打包/分层/账号权限/旧命令与终端回归274 passed、8平台跳过。后续进程证明不加载原生私有续聊身份、worktree丢失不可借缓存发消息的回归49 passed；签名源码闭包12 passed、1平台跳过；ControlClient --once/drain等5 passed。所有新增故障先复现再修复，CI规定Ruff、Python3.10语法、UTF-8无BOM及diff检查通过。Windows原生控制台和全量Linux证据仍待CI；没有真实OAuth或模型调用。

**审查修复：** 统一容量在spawn前arm；取消与spawn交错不提前释放；新execution不能借旧owner证明退出；进程归属落盘失败回收已启动进程；未确认stop在30秒后返回unknown但保留容量；慢续聊setup不阻塞控制poll；结果重放单worker并在退出时关闭懒扫描句柄。终端可纠正输入不退出、写响应丢失不自动重发、轮询期间/recover延后一次、Windows代理对按一个字符处理，恢复目录创建不穿透符号链接。晚到的原轮次结果可解除failed/expired投递回执的未知状态，Ctrl-C清除未提交输入。

**长会话补查：** 真实ACP连续对话暴露元数据原地写入短暂空文件，已统一原子替换并以打开文件描述符的读者回归验证；新容量协议投递租约最多2秒，原签名/nonce/TTL不变，旧节点保持原租约。相关248 passed；macOS真实PTY的2000字中文、Ctrl-D/C、模式恢复与子进程回收通过。最终单路200轮真实ACP通过（256.53秒），Python峰值2406418B；双路200轮通过（118.37秒），Python峰值3235739B。两者FD均4→4，最终close后工作线程退出且容量0。该测量包含Hub/SQLite/控制客户端，不包含AGY模型子进程RSS。Windows短暂读锁的原子替换有限重试另经83项相关回归通过。

**发布前最新回归：** 28个相关模块674 passed、8平台跳过（114.12秒）；新增恢复/输入/有界测量及双账号e2e专项40 passed（11.29秒）。Ruff规定选择集、63文件Python3.10 AST/UTF-8无BOM、diff检查通过。发布前只读生产根盘可用4463226880B、无pending，当前版本仍a3198b3b；7库完整快照策略及transcript兼容保护保持，正式发布前须再次核验。

**Windows发布验证修正：** CI47518536088的Windows报告8项失败（1801 passed）。取消期间启动测试错误复用了依赖POSIX信号的fake，现改为真实子进程；三个真实Hub outbox用例限定POSIX，节点控制测试改用真正签名的消息并保留Windows覆盖。200轮句柄测量在executor退出后仍持有其同步对象，Windows实机最小复现证明释放fixture引用后句柄恢复（139→145→139、139→147→139），恢复原严格增量门限。撤销临时的Hub权限条件放宽。本轮Mac专项22 passed；Windows实机专项8 passed、3个Hub平台跳过（79.19秒），200轮单路句柄208→206、双路206→206，真实取消回收通过。完整三平台新head CI待核验。

**Windows原生中文修复：** 实机额外验收复现纯中文后Enter延迟至下一按键；`kbhit()`返回0时Unicode队列仍有中文key-up，传统CRT窄/宽读取混用导致漏判。改为有界的`PeekConsoleInputW`/`ReadConsoleInputW`，按Unicode事件消费key-up和repeat，借用控制台句柄且不改变模式/代码页。原生回归明确覆盖936/65001代码页、2000字中文、Ctrl-D/C及进程回收，Windows43 passed/2个POSIX跳过；Mac相关75 passed/9个Windows跳过。

## Global Constraints

- 所有新增、修改代码和文档使用 UTF-8 without BOM。
- 产品开发使用 `codex/` 功能分支或独立 worktree，保留主 checkout 及其它会话的未提交工作。
- 普通 `agy` 的原生默认登录不因选择 Fleet 独立账号而被改写。
- 保持官方 `agy acp`、`oauth-personal`、节点私有 profile 和现有账号归属校验；不导出或复制 Google token。
- 账号选择绑定 account_id；每轮续聊保留原 operator、machine、account_id、session_id、工作目录。菜单编号只在当次目录快照中有效。
- 本计划的“账号”指 Fleet profile/account_id；不将两个 profile 当作两个已验证不同的 Google 身份，也不宣称会突破供应商配额或限流。
- 保留单实例 runner 锁。并发在受控调度器内实现，不通过启动多个未经协调的 runner 达成。
- 首版同一 profile 同时最多执行一轮；本机 AGY 可并行两个不同 profile。原生默认 `[0]` 作为独立的默认 profile 键参与限制。
- 配置缺省保持旧行为（串行）；在本机升级验收后显式设置并发为 2。配置取值限定 1–8，拒绝 bool、负数、0、浮点和超界值。
- 首轮、网页/终端续聊均受相同执行上限约束；审批答案、取消、停止、回执恢复不等待模型执行槽位。
- 开发自动化使用独立 ACP 对端和临时目录；真实 Google 重登及实际模型消息由用户在最终验收阶段主动执行。
- 发布沿用 GitHub Actions：rebase 最新 main → PR CI → 合并 → main test/package/deploy → 独立生产核验 → 签名客户端升级。

---

## 1. 产品体验与命令契约

以下命令已在本分支实现；线上需完成 Task 6 的 Hub 与签名客户端联合发布后才能使用。

```sh
agf agy                       # 交互终端：选择账号后进入持续对话
agf agy -1                    # 用目录第 1 个 Fleet 账号进入对话
agf agy -2                    # 另一终端用第 2 个账号进入对话
agf agy chat --native-default  # 用本机原生默认账号进入对话
agf agy chat --account pa_...  # 脚本/收藏命令以稳定 ID 选账号
agf agy resume                # 选择当前 Fleet 用户拥有的可续聊会话
agf agy login -1              # 现有编号重登行为保持
agf agy accounts              # 账号、可验证邮箱、状态和使用情况
agf agy use --profile work --detach -- "检查测试结果"
                              # 保留原先的一次任务提交接口
```

路由判定必须明确：

| 输入 | 目标行为 |
| --- | --- |
| 裸 `agf agy`，stdin/stdout 是终端 | 账号菜单 → 对话 |
| `agf agy -N` 或显式 `chat` | 对话；非终端时提示需要交互终端，禁止隐式创建任务 |
| 显式 `use`、`--detach`、现有 `--json` 一次任务调用、或 `--` 后有旧式任务文本 | 沿用现有单任务路径 |
| `login -N` | 只重登，不启动会话 |
| `--profile -1`、`--` 后的 `-1` | 分别是账号名称/任务内容，不解释为目录编号 |
| 编号越界、账号未就绪、账号目录过期 | 可读错误及具体恢复命令，不创建新账号或回退到 `[0]` |

进入对话前显示可验证身份、节点、项目和实际工作目录。任务仍在现有隔离 worktree 内执行，界面必须显示这一事实，不能暗示在当前源目录直接写文件。

终端显示示例：

```text
AGY · person@example.com · mac-local
项目：agent-fleet    会话：…91ac
工作目录：<该会话的独立 worktree>
状态：就绪    输入 /help 查看操作

你 > 检查登录流程
AGY > ……
批准操作：读取项目文件
  [1] 允许一次
  [2] 拒绝
选择 >
```

审批选项必须来自该原生请求实际提供的选项，不硬编码“永久允许”。正文与工具事件默认可读；`--json` 保留既有机器接口，聊天界面的结构化模式首版不额外承诺。

对话支持 `/help`、`/status`、`/exit`。`/exit` 与 Ctrl-D 退出终端观察，不自动注销账号；若有活动轮次，显示“后台继续”和恢复命令。Ctrl-C 在活动轮次发送该会话的现有签名取消操作；收到确认前显示“取消确认中”，不能立即声明已停止。当前取消链路若令会话不可续聊，应明确提供同账号新建会话，不能伪造可恢复能力。

## 2. 代码调查结论与架构取舍

1. `tools/agf_agy.py::_use` 目前只提交一项任务并等待结果，单次等待上限 1800 秒；没有多轮终端输入循环。
2. `tools/agent-runner.py::poll_once` 同步调用 `run_task_managed`，其中等待 `Supervisor.wait_session`；任务完成后才继续 poll。增加 CLI 窗口数不会增加执行并发。
3. `tools/providers/agy_accounts.py` 已按 account_id 分隔 profile，并钉住 `--gemini-dir`、`--app-data-dir`；已有 generation 撤销和 runtime lease，但 lease 允许多个进程，不是并发计数器。
4. `tools/supervisor/continuation_capture.py::send` 已按会话派生续聊线程；只改首轮 runner 会遗漏续聊的容量限制。
5. `hub/application/task_service.py::assert_session_account` 从真实原任务解析账号/owner，`SessionService` 在续聊和原生审批前复核。保留这些边界比为 CLI 新建一套本地授权更小、更稳妥。
6. `tools/agent_command.py` 和 `tools/agf.py` 明确禁止将 AGY 走普通交互 launcher。首版建立 ACP 对话客户端，不解除这个禁止。
7. 现有原生续聊在一轮结束后关闭 worker、保存 native session/cwd，下轮 `session/resume`；本计划复用这一逻辑。连续对话不要求空闲时保持 AGY 进程常驻。对端未公布 resume 时明确标注“不支持续聊”，不可偷偷换 session。
8. 第一版仍依赖 Hub、runner 和 control-client 在线。终端界面在本地、AGY 进程在本机；完全离线的原生 TUI 启动属于另一个目标。
9. `SupervisorCommandRepository.claim_available` 会在投递租约到期后重新领取 `queued/delivered` 命令；`ControlClient._handle_command` 则先校验签名，再持久化 nonce，之后才派发。因此容量忙必须在消费 nonce 之前处理。优先验证复用既有租约重投，不预先决定新增 deferred 状态或第二套持久队列；原 TTL 到期仍须明确结束等待。

相关既有契约：[本机 CLI](../../native-cli-api.md)、[账号隔离](../../native-provider-accounts.md)、[ACP 运行时](../../native-provider-runtime.md)、[会话 API](../../native-session-api.md)。

## 3. 模块与接口边界

| 文件 | 改动责任 |
| --- | --- |
| `tools/agf.py` | `chat`、`resume`、直接 `-N` 解析及兼容路由 |
| `tools/agf_agy.py` | 共用账号选择、任务提交、精确绑定验证；既有 use/login 保持 |
| 新建 `tools/agf_agy_chat.py` | 终端会话状态机、首轮/续聊/审批/取消协调 |
| 新建 `tools/agf_chat_store.py` | 当前用户的少量恢复元数据和未确认操作引用 |
| `tools/agf_ui.py` | 流式正文、工具状态、审批编号与容量等待提示 |
| 新建 `tools/runner_dispatch.py` | 有界任务派发、活动 Future 回收、停止/drain |
| 新建 `tools/supervisor/execution_capacity.py` | Runner 与 ControlClient 共用的跨进程执行槽位 |
| `tools/runner_config.py` | 并发配置校验，缺省串行 |
| `tools/agent-runner.py` | poll 与执行解耦，每个 attempt 独立 supervisor/capture |
| `tools/supervisor/continuation_capture.py`、`control_client.py`、`control_client_cli.py` | 续聊准入、容量忙时保持原命令、控制通道持续可用及 drain |
| `hub/http/command_routes.py`、`hub/application/runner_service.py`、`hub/infrastructure/task_repository.py` | 版本化的领取过滤，忙账号不阻塞其它账号 |
| `hub/http/supervisor_routes.py`、`hub/application/supervisor_service.py`、`hub/infrastructure/supervisor_command_repository.py` | 续聊容量投递协商，保留 nonce/TTL/签名/权限合同 |
| `tests/fixtures/providers/agy_account_peer.py` 与新增并发测试 | 可控的双进程重叠、账号/cwd/审批隔离证据 |

计划中的新增 Python 接口：

```python
from dataclasses import dataclass
from pathlib import Path

@dataclass(frozen=True)
class CapacityKey:
    machine: str
    provider: str
    account_id: str | None  # None 仅表示 AGY 原生默认 profile

@dataclass(frozen=True)
class ChatBinding:
    hub: str
    operator_id: str
    machine: str
    project: str
    account_id: str | None
    task_id: str
    session_id: str
    cwd: str  # 只接受已验证 session 返回的实际工作目录
```

`ExecutionCapacity(root: Path, limit: int)` 提供 `try_acquire(key, operation_id)`，返回上下文管理 lease 或 `None`；lease 释放需完成 child/process-group 回收确认。`snapshot()` 只输出槽位数、忙碌账号 ID 和有界状态，不输出凭据、命令环境或原生路径。容量 busy 是暂时状态，不能当成 task 已执行失败。

`ChatController` 用已验证的 ProviderAccountClient 访问既有 API；它拥有 `binding`、当前游标、当前操作 token 和状态。终端输入、HTTP、输出均通过注入对象测试。它不能直接调用 AgyAccounts 登录/读取凭据，也不能从恢复文件自行授予账号权限。

## 4. 分阶段任务

### Task 1：跨进程执行准入与双账号并发证明

**Files:** 新建 `tools/supervisor/execution_capacity.py`、`tests/test_execution_capacity.py`；修改 `tools/runner_config.py`、`tests/test_runner_config.py`。

**Consumes:** OwnedLock、已验证的 machine/account_id、现有进程身份及收尾机制。

**Produces:** 上述 CapacityKey、ExecutionCapacity/lease；`execution.max_parallel_turns`，缺省 1，上限 8；首版 AGY 每 profile 一槽。

- [x] 先在真实临时目录、多进程测试中复现缺少统一容量约束：两个入口同时领取最后一个槽位，不允许两者都成功。
- [x] 加入两个不同 account_id 可以同时持有、相同 account_id 不能重入、第三个账号容量忙、重复 operation_id 不产生第二次执行的用例。
- [x] 统一锁顺序为容量登记 → profile准入 → session启动；登录/禁用路径只能撤销并等待已有 lease，不能反向持锁等待容量。所有锁和等待有截止时间。
- [x] 用现有 OwnedLock 和原子私有 JSON 构造有界 lease；不将 PID 单独视为身份，也不靠时间过期擅自释放仍存活进程的名额。
- [x] 注入“取得槽位后、spawn前”“spawn后、owner登记前”“取消期间”等崩溃点；恢复时查真实进程所有权。状态未知时保留占用并显示原因，不启动替代进程。
- [x] 只有验证全进程组已回收才释放执行容量；失去调用进程但子进程仍活着的场景必须覆盖。
- [x] 运行 `python -m pytest tests/test_execution_capacity.py tests/test_runner_config.py -q`，红测已转绿，容量基础提交为26aac799，后续审查修复随产品提交。

**最小成功条件示例**（使用新增模块的真实 lease，不启动模型）：

```python
def test_two_accounts_can_hold_two_slots(tmp_path):
    from tools.supervisor.execution_capacity import CapacityKey, ExecutionCapacity
    pool = ExecutionCapacity(tmp_path, limit=2)
    first = CapacityKey('mac-local', 'agy', 'pa_' + 'a' * 32)
    second = CapacityKey('mac-local', 'agy', 'pa_' + 'b' * 32)
    with pool.try_acquire(first, 'fixture-a'):
        assert pool.try_acquire(first, 'fixture-a2') is None
        with pool.try_acquire(second, 'fixture-b'):
            assert pool.snapshot()['active'] == 2
    assert pool.snapshot()['active'] == 0
```

另外必须有真正的独立进程竞争测试，上述单进程用例不能替代它。

### Task 2：首轮、续聊的有界派发和兼容协议

**Files:** 新建 `tools/runner_dispatch.py`、`tests/test_runner_parallel_dispatch.py`、`tests/test_agy_execution_admission.py`；修改本计划第3节列出的 Runner/ControlClient/Hub领取模块及其已有测试。

**Consumes:** Task 1 的统一执行容量；原 task lease、签名 outbox、账号 task_delivery 事务。

**Produces:** 两个可实际重叠执行的独立账号首轮和续聊；持续可用的停止/审批通道；旧节点保持串行兼容。

- [x] 在独立 ACP 对端中加入“已启动”及显式释放屏障，记录账号 profile、session和cwd的脱敏摘要；A保持运行时B必须能进入运行，不能以两次顺序成功冒充并发。
- [x] 将 runner 的领取和执行拆开；活动 Future 数不超过配置上限，只在有执行名额时领取。每个 attempt 的 heartbeat、log buffer、lease clock、capture和Supervisor对象独立。
- [x] 为 poll 增加版本化能力字段和有界的 busy account过滤；只能缩小当前 machine/operator 已授权任务集合，不能作为额外授权。禁止忙账号A的第二项挡住后面的账号B。
- [x] 覆盖“Hub已领取首轮，但续聊先抢走最后名额”的竞争：只有未启动的 attempt 可以走明确的延后/退回协议；保留原投递身份并重新核验租约，禁止以执行失败触发自动重试或在无槽位时spawn。
- [x] 非AGY的旧串行限制保持在调度器中，所有派发仍受总执行上限约束；禁止线程池内部形成无界待执行队列。
- [x] 续聊在实际spawn前取得同一个容量 lease；容量忙的命令仍保留其稳定 command_id、idempotency key和TTL，禁止先消费nonce再以nonce_replay永远丢弃。
- [x] 定义容量协商版本：新Hub/旧节点保持原行为；新节点/旧Hub不启用并发。领取过滤只是减少争抢，最终节点准入必须再次校验。
- [x] 容量协商必须覆盖已投递命令的重放：完成签名/作用域/TTL检查后，在nonce落盘前尝试占槽；忙时不写执行回执、不消费nonce，优先复用原outbox租约重投。用真实repository验证这种做法与消息操作恢复兼容；只有红测证明既有状态机无法安全延后时，才设计版本化deferred状态，不能将普通失败回执假装排队成功。
- [x] 覆盖忙碌命令超过一批poll上限的场景；Hub筛选/排序须保证审批和取消仍可领取。等待不延长原TTL；过期后显示“未执行，等待已过期”，不得自动签发新命令重发正文。
- [x] 控制类命令独立处理，尤其审批答复和cancel不能因为槽位全满而阻塞正在占槽位的进程。
- [x] SIGTERM/updater drain先停止领取，等待所有已执行轮次结束/已确认取消后退出；单实例锁在整个drain期间保留。真实runner入口启动两个受控子进程后发送SIGTERM，单独释放A后仍保持进程及实例锁，释放B后才退出、两子进程消失且继任者可取锁；24项派发回归通过。ControlClient --once持续poll另有证据。
- [x] 验证账号A禁用、账号A失败、结果上传丢失、任务租约过期均不污染账号B。未知执行结果不得自动重发模型prompt。
- [x] 运行 `python -m pytest tests/test_runner_parallel_dispatch.py tests/test_agy_execution_admission.py tests/test_execution_capacity.py tests/test_provider_account_binding.py tests/test_provider_account_control.py tests/test_continuation_results.py tests/test_supervisor_control.py tests/test_control_client_cli.py -q`，本地验证通过；提交记录在发布阶段回填。

**本阶段的审查关口：** outbox延后与容量lease的原子性必须由实际 repository/nonce红测证明。若需要协议字段，写入节点能力声明与版本化测试，不能依赖“两个进程通常不会同时抢槽位”。

### Task 3：命令路由、账号选择和首次会话

**Files:** 修改 `tools/agf.py`、`tools/agf_agy.py`、`tools/agf_ui.py`；新建 `tools/agf_agy_chat.py`、`tests/test_agf_agy_chat.py`；扩展 `tests/test_agf_agy.py`、`tests/test_agf_cli_contract.py`。

**Consumes:** 现有 operator认证、目录读取和任务HTTP；Task 2并发能力声明。

**Produces:** `chat`、直接`-N`、裸命令菜单的精确路由；首轮启动后的 ChatBinding。

- [x] 为第1节每一种路由逐条写参数测试，尤其`login -1`、`--profile -1`、`--`边界、非TTY、`--json`和`--detach`兼容。
- [x] 目录只读取一次来解释编号；选择后固定account_id，再复核ready/owner；任何身份冲突均停止，禁止自动换账号。
- [x] 空输入、取消菜单、无效编号不创建任务。首次明确提交文本时才调用`POST /api/tasks`，先持久化稳定client_token供未知结果恢复。
- [x] 收到task_id后跟踪明确的session_id；再次核验task/machine/account绑定，界面显示“排队/执行/等审批/本轮结束”，不将“已受理”显示为“已完成”。
- [x] 首版`chat`仅绑定本机配置的machine，远端继续使用现有`use --machine`接口，避免把远程运行误称为本地终端。
- [x] 增加终端控制字符清理、stdout/stderr明确分工和可读错误；默认不打印整行原始JSON。
- [x] 运行 `python -m pytest tests/test_agf_agy_chat.py tests/test_agf_agy.py tests/test_agf_cli_contract.py tests/test_agf_human_ui.py -q`，本地验证通过；提交记录在发布阶段回填。

### Task 4：多轮对话、审批与取消

**Files:** 修改 `tools/agf_agy_chat.py`、`tools/agf_ui.py`、`tools/provider_accounts_cli.py`（只在已有response验证不足时修改）；新建 `tests/test_agf_chat_interactions.py`；复用 `tests/test_acp_interactions.py`、`tests/test_agy_session_admission.py`。

**Consumes:** ChatBinding、session detail/events/messages/control API、原生能力声明。

**Produces:** 不变的原生session/account/cwd上的后续轮次、编号审批、准确取消结果。

- [x] 后续消息使用`POST /api/sessions/{session_id}/messages`及独立稳定client_token；不得每轮创建新task或重新选账号。
- [x] 将“本轮完成”与“整个对话关闭”分开；只有native_resume可用且上一轮结果已结算时接受下一条输入。未确认结果时只恢复回执。
- [x] 从session/interaction DTO获取request_id、有效选项、状态；发送现有规范化answer格式，校验scope与request有效性。终端输入正文与审批输入由一个协调器管理，避免两条线程争抢stdin。
- [x] 每次轮询按游标增量输出。相同cursor/event_id不重复渲染，跨页保留顺序，空页不会自增游标；始终使用`include_source=0`。
- [x] Ctrl-C只发当前session的cancel；取消与自然完成并发、账号禁用和重复控制回执均使用现有幂等结果。另一个终端保持工作。
- [x] EOF、窗口关闭、网络断开不自动重发prompt或误注销账号；显示会话恢复标识。退出客户端等于停止观察，明确提示后台轮次状态。
- [x] 用真实Flask/SQLite及独立ACP fixture验证两个账号的审批互不串线、第三方operator不能续聊或审批；不将公共DTO里的account_id当授权来源。
- [x] 运行 `python -m pytest tests/test_agf_chat_interactions.py tests/test_acp_interactions.py tests/test_agy_session_admission.py tests/test_provider_account_e2e.py tests/test_continuation_results.py -q`，本地验证通过；提交记录在发布阶段回填。

### Task 5：恢复、输入输出和内存边界

**Files:** 新建 `tools/agf_chat_store.py`、`tests/test_agf_chat_recovery.py`、`tests/test_agf_chat_bounds.py`；修改 `tools/agf_agy_chat.py`、`tools/agf.py`。

**Consumes:** ChatBinding、已有auth_root私有文件模式、会话所有权再验证、已确认事件cursor。

**Produces:** `agf agy resume`菜单、重连不重复执行、长输出稳定内存和有界退出。

- [x] 每个Hub/operator最多保存100条可恢复会话引用；只保存task/session/account/project标识、cursor、operation token和状态，不保存Google凭据或全量对话正文。
- [x] 未确认消息内容只在现有私有机制能够安全保存时落盘；否则保存内容摘要和token，恢复时要求原文一致后复用原token，不创建新token掩盖未知结果。
- [x] 单文件上限64KiB，原子写入、拒绝symlink、不允许跨owner加载；超限仅裁剪已完成的恢复元数据，未确认操作不得悄悄丢弃。若全部为未确认操作而无法腾出空间，在提交新操作前提示恢复记录已满。
- [x] 恢复时先向Hub重新核验owner、machine、account和session能力；原生session已删除/账号已禁用则显示具体原因，不能回退到默认账号。
- [x] 活动输出按小页读取，HTTP deadline维持现有15秒；空闲状态轮询退避到5秒，活动状态使用0.5–1秒间隔；断网按1/2/4/8秒退避，超出预算进入可恢复错误状态。
- [x] 渲染队列限制256条且总正文不超过1MiB；满时停止拉取直到消费，禁止无限缓存或静默丢事件。消息长度遵守已有API上限，不扩大到无限输入。
- [x] 10000条合成增量峰值210838B；200轮注入HTTP对端的客户端对话在1/2个I/O worker下峰值252763/472131B，线程全部回收、FD均6→6、每会话记录小于1KiB。真实ACP并发由独立e2e验证；以上不是200轮真实AGY子进程内存测试。
- [x] Mac真实PTY、Windows控制台验证中文、长文本、EOF、Ctrl-C；测试退出后的进程树和文件句柄，不只断言退出码。Windows两种代码页实机43 passed/2个POSIX跳过，Mac相关75 passed/9个Windows跳过。
- [x] 以上模块包含在最新674 passed、8平台跳过的本地回归中；Windows原生部分仍需CI，不能将Mac平台跳过算作Windows验收。

### Task 6：文档、发布与本机双账号验收

**Files:** 修改 `docs/native-cli-api.md`、`docs/native-provider-accounts.md`、`docs/native-provider-runtime.md`、`docs/testing/test-chains.md`；按发现补齐 `.github/workflows/ci.yml` 的新测试模块；本计划逐项回填证据。

- [x] 更新帮助和文档：清楚说明`chat/use/login/resume`、原生默认账号、独立worktree、首次/续聊并发和退出语义。
- [ ] 运行改动相关测试、仓库规定lint、`git diff --check`和UTF-8无BOM检查，再由三平台CI执行真实协议对端并发及取消旅程。
- [ ] review重点：账号权限与generation竞态、并发首轮和续聊是否同计数、控制命令饥饿、outbox/nonce恢复、未知执行不重发、drain与子进程残留。
- [ ] rebase最新公开main后发布PR；合并仅在精确head检查通过后执行；跟踪同一个main run的test/package/deploy并验证线上回执、制品和回滚快照。
- [ ] 部署前重新检查磁盘与必要快照容量。本次上一轮回执曾显示剩余空间约3.27GB，不能把它当作未来足够；容量不足保持receiver保护，复用既有归档SOP，不删除当前/必要回滚或唯一恢复数据。
- [ ] 本功能改变客户端源码，必须验证新的签名manifest/版本和源码闭包，并升级本机runner/control-client。Hub上线本身不等于本机新功能可用。
- [ ] 本机s56已知4处运行时修改及6份备份已保存摘要；候选源码正规纳入其60秒事件上传预算、静默native记录跳过及周期metadata复核、ZCode无法规范化记录推进（真实持久化失败不推进）。quiet sweep改为每worker私有时钟，仅跳过已确认native记录；保留原目录和备份，正式升级后再复核。额外异常堆栈日志不作为必须迁移的运行行为。
- [ ] 在升级前保持并发1；fixture验证双进程实际重叠、控制响应和drain通过后，设置本机`execution.max_parallel_turns: 2`，其它节点缺省仍1。
- [ ] 最终用户实测：账号1主动重登为ready；两个终端分别`agf agy -1`、`agf agy -2`，各发一条明确输入并同时运行；各续聊一轮、分别回答审批、取消其中一轮、关闭并恢复一个终端，确认另一边与原生默认登录均正常。
- [ ] 记录实际PR、main SHA、CI run、客户端sequence、回滚路径和自动/用户实测边界；更新Obsidian既有canonical入口，在master执行`python3 .local/bin/doc-check`。

## 5. 验收矩阵

| 场景 | 必须观察到的结果 |
| --- | --- |
| A、B两账号首轮 | 两个真实fixture进程的运行区间重叠，profile/native ID/worktree不同 |
| A首轮 + B续聊 | 总容量计数包含两条不同执行入口 |
| 同账号两个会话 | 第二轮可见等待/忙碌，不交错写同一个profile |
| A排队第二项，B就绪 | B能被领取，不被A阻塞队首 |
| 两槽全满时审批/取消 | 控制仍能投递并影响正确session |
| A过期、被禁用或失败 | A停止接收新轮次，B正常执行 |
| HTTP响应丢失、CLI重启 | 恢复原token和原session，不额外启动prompt |
| 网页和终端并发续聊/重复重试 | 同一token的重试去重、同token冲突正文拒绝、同session串行；不同token不按正文猜测为同一操作 |
| 上游429/认证失败 | 明确错误，不自动换Google账号 |
| 关闭终端A | 不停止B；A状态与恢复方式明确 |
| updater drain/runner SIGTERM | 不再领新任务；已有工作和回执按原合同收尾 |
| Windows与macOS | 中文、审批、取消、重连和进程树回收通过 |
| 长会话 | CLI队列、恢复记录、线程/FD都有界；不重复装载全量历史 |
| 旧命令脚本 | use、detach、JSON、login -N和失败退出码兼容 |

## 6. 实施顺序、规模与边界

建议按 Task 1–2（执行层并发）→ Task 3–5（终端多轮体验）→ Task 6（发布）推进，按容量基础提交、产品实现提交和联合验收组织同一PR，保证Hub与签名客户端的接口一起审查。第一阶段可用两个旧式任务证明并发；第二阶段再完整交付多轮终端体验。每个PR都使用相同容量协议与测试fixture，不能各自实现账号锁。

这是跨CLI、Runner和续聊控制链的中等规模改造，不能以“把一个函数塞进线程池”交付。主要未知是既有签名命令队列如何安全延后容量不足的续聊，以及真实供应商版本的resume/取消能力；两者在Task 2、4分别有明确的实验和拒绝路径。

首版不承诺完全离线使用、不把普通`agy`替换成账号管理命令、不做自动账号轮换、不做同账号任意并发，也不自动合并两个独立worktree中的代码。用户实际输入模型任务前，自动化完成协议和隔离验收；“真实Google双账号调用通过”必须由真实结果另行确认。

## 7. 计划自审

- [x] 用户目标：两个本地终端、两个账号、同时执行、多轮对话、审批与取消均有任务和验收项。
- [x] 根因覆盖：同步runner之外，也覆盖已有ControlClient续聊线程与进程级容量竞争。
- [x] 兼容性：旧use/detach/JSON/login编号、原生默认账号和其它Agent串行行为有明确规则。
- [x] 权限：沿用真实Task→Session owner/account映射；本地恢复文件不授予权限。
- [x] 性能：活动进程、派发队列、事件缓冲、恢复记录、轮询、超时和drain均给出边界。
- [x] 部署：明确需要新签名客户端、本机并发启用、回滚和已有运行时修改保全。
- [x] 规划与实施状态分开记录；底层本地验证不等于完整产品可用或部署完成。未发起真实OAuth/模型调用。
