# 原生控制验收与启用边界

初版维护日期：2026-12-02；最新摘要核对：2026-12-06（Asia/Singapore）。此页登记 N 的可证明范围与尚未通过的发布条件，配合 [实施计划](../../superpowers/plans/2026-12-02-native-control.md)、[交付表](delivery.md#交付登记表)、[当前总控总结](references.md#2026-12-06-root-stage-summary) 和 [历史验证命令](references.md#n7n8-原授权与节点控制集成证据2026-12-02) 使用。

当前功能分支 `codex/tarobird-deep-development` 基于 HEAD `52220824`，阶段增量已提交但未推送、未合并、未发布。Codex-only binding adapter 已在原 composition 中装配；production original launch/account/attachment source 尚缺，source 为空时仍 fail closed。本轮子 agent 的 16 文件跨包/browser/static-release 选择为 **402 passed, 2 subtests passed in 123.56s**，其中包含 N binding reader 与 HTTP；它是有交集的 L1/L2 选择，不是 N 全量或真实 family/OS 证明。精确命令见当前总控总结。

## 当前能力账

| 能力 | 已有实现／证据 | 未通过的条件 |
|---|---|---|
| 纯合同、mailbox、generation、shared writer | N1/N2；有界 syntax、dispatching-before-write、unknown no-replay、原 continuation 锁竞争 | 不单独授予运行权 |
| Codex codec、bootstrap helper、capture、owned pipe | `0.160.0` generated protocol 与独立 literal peer；一次性原 pipe lease | 无可信 production account provenance、正式 launcher、真实模型回合 |
| Claude stream | 显式 unsupported facade | 未证明 active-turn 双向协议 |
| Pi RPC | `1.1.0` codec/read probe；allowlist 为空 | 无 exact turn CAS；abort/agent_end 不能证明全部 settled |
| Agy ACP | 原 runtime readonly capability facade | permission answer/cancel 不等于 live steer/interrupt 结束 |
| Hub ledger、permit、HTTP、node handler | `31eba45`；source/current actor 与 target/account/workspace/generation 复验；2 秒租期；原操作恢复；Codex-only binding adapter 已装配并在缺少 source 时 fail closed | 生产 original launch/account/workspace source 仍为空；publication/fallback/UI 已分别 checkpoint，但没有 L3 真实账号/launcher 证明 |

以上全部为 L1/L2 本地证据，所有 family 的公开 live-input 状态仍为 unsupported。六项 Hub/family/migration gates 默认 false；节点 gate 独立。仅修改配置或安装 adapter 不会补齐缺失的 production source-owned binding authority。

## 真实 family／OS 验收矩阵

| Family／版本 | macOS | Windows | Linux | 结论 |
|---|---|---|---|---|
| Codex app-server 0.160.0 | 未执行 L3 | 未执行 L3 | 未执行 L3 | 不启用 |
| Claude Code | 未执行 L3 | 未执行 L3 | 未执行 L3 | unsupported |
| Pi 1.1.0 | 未执行 L3 | 未执行 L3 | 未执行 L3 | unsupported |
| Agy ACP | 未执行 L3 | 未执行 L3 | 未执行 L3 | unsupported |

每个真实验收 run 必须保存固定 CLI／adapter 版本、OS、制品 SHA、脱敏启动参数摘要、同一原生会话／回合的节点私有证明，以及公开 request/command/generation 的关联证据。真实账号凭据、邮箱、native thread/turn/session ID、路径、argv 和签名不写入本页或公开 fixture。

逐项证明原 runtime bootstrap、独立账号／工作区来源、唯一 steering 输入、原始 ack、interrupt 后 matching completion、所有 registered children 与 writer release。还须覆盖写前撤权、permit 到期、ack 后断线、unknown 后刷新、节点重启、账号变化、generation 变化及与 queue/terminate 的竞争。只证明 CLI 支持参数、initialize 成功、account/read 返回或模型产生文本均不足以完成验收。

## 本地安全语义

- accepted 仅表示 native ack；legacy `succeeded/native_input_accepted` 不表示模型任务完成。
- first outcome 不可变；后续 completion/transport uncertainty 是独立追加证据。proof 先到不释放 pending，accepted/unknown 和 exact complete proof 均持久后才能释放。
- 一个未解决 session lane 阻止新 steer 和 interrupt；rejected 也保守保留 lane，只有明确的 rejected-steer fallback 可以在同一原 command DB 事务创建唯一 queue item、记录关联并释放该 exact rejected lane；accepted/unknown/interrupt 不能走此入口。
- observation 与 completion publisher 每次最多检查32候选，按检查数推进游标；损坏 outcome/proof 保留原字节并逐条隔离，不能挡住健康记录。gate off 只重传已有 metadata，不生成新权威或触发 native write。
- unknown 不自动重发、queue、换节点、换账号或重建 worker；只读查询原 token/request/command。关闭浏览器窗格不取消任务。
- permit 是最多两秒的有界远端租期。签发后的远端撤权存在明确窗口，不能描述为跨进程原子一致。

## 发布与回滚检查

当前没有本功能分支同版本的完整 production snapshot、restore、release 或 rollback 证据；因此不能执行生产迁移、发布或开启 gates。历史容量观察不作为当前空间结论，当前容量需由独立运维检查确认；L3 未通过也不能进入 L4。

未来发布按原 release workflow：固定同一 run 的 Hub/node 制品与签名清单 → 原库完整备份及恢复演练 → gates off additive migration → 单 owner/单节点能力核验 → API on 但无真实派发 → 指定 family/OS 单会话试点 → 核对全部 receipt、completion 与 writer → 扩大范围。

回滚先冻结新的接收／授权／派发，保留 operation、原 command、unknown 与未上传本地 outcome/proof；仅关闭对应 N/family gates，不清除原证据。数据库降级需要恢复该 store 的已验证备份，并保留备份后所有可能已派发的操作事实，禁止因恢复旧库重放 native action。真实手机／浏览器后台行为和其他 family/OS 不从一个试点外推。
