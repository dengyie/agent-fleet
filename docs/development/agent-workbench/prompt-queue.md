# P0 原生会话待发送队列合同

> 规格 v1 · 2026-12-01 · **功能分支已实现**。接口与验收以[验收文档](../../testing/prompt-queue-acceptance.md)为准；实施计划仅保留为设计背景。入口：[开发文档](README.md)。

## 1. 交付范围与身份

用户可在 Agent 忙碌时保存下一条普通文本，派发前编辑、取消、暂停、恢复、重排。服务端在可信空闲边界创建原有 `append_user_turn` 签名命令。队列不直接执行 CLI，不向终端写入字节。

P0 资格必须同时满足：

1. 当前用户满足既有 operator／会话控制政策；不新增普通成员访问原生会话的权限。
2. 会话是 Runner 拥有、精确 native identity 已验证且保留非空 attempt 身份的非 `agf` PTY/ConPTY 会话。外部采集、仅纳管进程和桌面桥暂不开放。
3. 该会话实际具备 `native_resume`，且其 family／runtime 协议通过既有原生续接准入。
4. 节点上报并由受管 Runner 验证 `queued_followup_v1`：追加回合有 command-bound 结果、结束证据、单 writer 锁、原账号绑定。此为新增能力，未知旧节点不授予。
5. signing key、持久 Supervisor DB、正文加密 key、队列 schema 和全部准入服务可用。

忙碌影响派发，不影响保存。离线／观测过期允许保存到已验证绑定，展示阻塞原因；缺失或已撤销身份不允许保存。已完成的上一轮可以继续，不把“上一轮 completed”误判为“会话不可续接”。

目标绑定冻结为 `machine_id + session_id + attempt_id + workspace_registration_identity + provider_account_id + native_binding_revision` 的 canonical SHA-256。Hub 只从可信记录构造；公开 API 不接收 native ID、cwd、argv、账号密钥或目标摘要。会话绑定变化后旧队列不可自动迁移。

## 2. 三种事实与队头屏障

| 层 | 保存的事实 | 是否允许编辑正文 |
|---|---|---|
| 待发层 | `pending / paused / blocked / cancelled / expired` | pending、paused 可编辑；blocked 只允许取消 |
| 命令层 | `committed` 并绑定唯一 command；命令原始回执单独展示 | 不允许 |
| 回合层 | `running / succeeded / failed / rejected / unknown`，引用原证据 | 不允许 |

`committed` 的含义是签名 command 已持久创建，可能尚未被节点 poll。前端文案为“已进入发送流程，不能再编辑”，不得显示“Agent 已收到”。节点 `accepted/executing` 才分别显示接收／执行事实。`append_user_turn` 的 `succeeded/appended` 回执可能仅证明启动成功，不能释放下一轮执行槽。

```mermaid
stateDiagram-v2
  [*] --> pending: 持久保存
  pending --> paused: 暂停
  paused --> pending: 恢复
  pending --> blocked: 身份撤销或目标改变
  paused --> blocked: 身份撤销或目标改变
  pending --> committed: 同事务冻结正文并创建原命令
  pending --> cancelled: 取消
  paused --> cancelled: 取消
  blocked --> cancelled: 取消
  pending --> expired: 保存期限到期
  paused --> expired: 保存期限到期
  blocked --> expired: 保存期限到期
  committed --> running: 节点执行证据
  committed --> rejected: 明确未启动拒绝
  committed --> unknown: 执行情况无法证明
  running --> succeeded: command-bound 结束结果
  running --> failed: command-bound 失败结果
  running --> unknown: 丢失可证明的结束边界
  unknown --> succeeded: 核对同一命令的结束证据
  unknown --> failed: 核对同一命令的失败证据
  unknown --> rejected: 核对同一命令明确未执行
```

队列按 session 全局串行，不按浏览器或操作者分割。队头 paused/blocked 时后续不越过；用户可以显式把另一条尚未派发消息移到它前面，变更后新队头才可派发。unknown 持有独立执行屏障，重排不能绕过。

默认自动继续仅用于上一回合 `succeeded`、结果与本地结束证据一致、且新鲜观测允许续接的情况。`failed/rejected` 结束当前 item，但设置会话 `review_required` 屏障；用户明确“确认后继续”才解除。unknown 只能通过原命令证据核对解除，不能用确认按钮强制清空。

## 3. 固定资源上限

| 项目 | P0 值 | 超限行为 |
|---|---|---|
| 文本 | 与 `validated_control_payload('append_user_turn', ...)` 相同，最多 2000 Unicode code points；UTF-8 最多 8000 B | 400 `invalid_message` |
| 每 session 未派发项 | 50 条 | 429 `queue_capacity` |
| 每 actor 未派发项 | 500 条 | 429 `queue_capacity` |
| 全局未派发项 | 10000 条 | 429 `queue_capacity` |
| 每 actor 新操作速率 | 60 次／60 秒，持久固定窗口；已知同 token 找回不计费 | 429 `queue_rate_limited`，带 `Retry-After` |
| 待发保留期 | 创建后 24 小时；编辑／恢复不续期 | 到期标 expired，不创建命令 |
| 单次列表 | 待发最多 50；历史默认 20、最大 50 | 多余历史走稳定 cursor |
| 调度 tick | 每秒；一次最多 32 个 session，每 session 最多创建 1 个 command | 到预算停止，下次继续 |
| 状态 freshness | 120 秒，并匹配当前 node boot identity | stale 时不派发 |
| 命令等待 | 原 Supervisor TTL；不能在排队保存时提前起算 | 超时按 dispatch 证据决定 rejected 或 unknown |
| 加密正文保留 | 终态后 7 天，且没有未解决的 command／证据引用 | 受控清除队列副本；命令保留政策独立 |
| 幂等 tombstone | 不自动删除身份摘要与最终回执 | 磁盘压力时拒绝新写入，禁止遗忘 token 后重新执行 |

这些是首版工程边界，不是实测性能结果。存储压缩、归档和清理另需保留策略；不得连带删掉未知或唯一执行证据。

## 4. 数据合同与事务归属

队列表位于现有 Supervisor DB，由新增 repository 管理；`supervisor_meta` 增加独立 `prompt_queue_schema=1`。不修改已有 `schema_version=2`、`dispatch_schema=1` 的含义。

| 表 | 关键字段与约束 |
|---|---|
| `prompt_queue_sessions` | `session_id TEXT NOT NULL PRIMARY KEY`；`target_digest TEXT NOT NULL` 64 hex；`revision INTEGER NOT NULL` ≥1；`barrier_code TEXT NOT NULL`；`next_position INTEGER NOT NULL`；`updated_s REAL NOT NULL` |
| `prompt_queue_items` | `item_id TEXT NOT NULL PRIMARY KEY`；`session_id` 外键；`operator_id`；全局唯一 `submission_token_digest NOT NULL`；`initial_content_digest`；`current_content_digest`；`body_cipher BLOB`；`body_revision INTEGER`；`position INTEGER`；`state`；`command_id` 可空但唯一且外键指向原 command；`created_s/updated_s/expires_s`；`terminal_s` 可空；`reason_code` |
| `prompt_queue_mutations` | `token_digest TEXT NOT NULL PRIMARY KEY`；`operator_id/session_id/request_digest`；`outcome` accepted/rejected；`http_status/error_code/applied_revision/created_s`；不存正文 |
| `prompt_queue_events` | 单调 `event_id INTEGER PRIMARY KEY AUTOINCREMENT`；`session_id/revision/item_id/kind/reason_code/created_s`；无正文，业务修改同事务写入 |
| `prompt_queue_rate_windows` | `(operator_id,window_start_s)` 主键；`used INTEGER NOT NULL` 0–60；只保留当前与前一个窗口 |

`item_id` 使用服务端随机 opaque ID；示例前缀 `pqi_`。session revision 每个可观察修改递增一次，以十进制字符串公开，前端不得转换为 JS 浮点数参与比较。position 仅供服务端排序，调整顺序时同事务重排未派发列表；对外仅提交 `before_id`。

必须有以下索引和数据库约束：

```sql
CREATE INDEX idx_prompt_queue_pending
  ON prompt_queue_items(session_id, position, item_id)
  WHERE state IN ('pending','paused','blocked');
CREATE INDEX idx_prompt_queue_expiry
  ON prompt_queue_items(expires_s, item_id)
  WHERE state IN ('pending','paused','blocked');
CREATE INDEX idx_prompt_queue_owner
  ON prompt_queue_items(operator_id, state, item_id);
CREATE UNIQUE INDEX uq_prompt_queue_active
  ON prompt_queue_items(session_id)
  WHERE state IN ('committed','running','unknown');
CREATE INDEX idx_prompt_queue_event_cursor
  ON prompt_queue_events(session_id, event_id);
```

DDL 实现还必须包含枚举 CHECK、非空／类型检查、有限时间戳、digest 格式、不可为空的 PK、command 绑定状态一致性 CHECK。SQLite 的 TEXT PRIMARY KEY 不自动保证 NOT NULL；schema 检验必须包括正例与回滚式约束探针，不能只检查表名。

正文采用现有 `AeadBox` 加密，AAD 为 canonical JSON：`{schema:1, session_id, item_id, operator_id, body_revision}`。编辑时 body_revision 增加、重新加密；解密或 digest 校验失败将 item 设 blocked、理由 `queue_body_unavailable`，不降级明文。命令生成后其 signed envelope 沿用现有私有数据库存储政策，不把队列加密描述成整个 command DB 已加密。

## 5. HTTP 合同

所有新增端点使用现有 operator 认证、CSRF／origin 策略与统一错误外形。错误内含不透明 request_id，不含原文、路径、签名或密钥。未授权对象统一按既有边界返回 404／403；不得从幂等表泄露其他用户的回执。

### 5.1 能力与列表

`GET /api/sessions/<session_id>` 增加 `input_capabilities`，具体含义见 [总体能力合同](architecture.md#6-能力声明与兼容)。`allowed_actions` 仍表达直接控制，queue 不将其 busy 状态改为可追加。

```http
GET /api/sessions/<session_id>/prompt-queue
GET /api/sessions/<session_id>/prompt-queue/history?limit=20&before=<opaque_cursor>
```

待发响应包含最多 50 个未派发 item、最多 1 个 active item、屏障与 revision。历史与待发分开，避免历史改变待发排序或列表无界。

```json
{
  "schema_version": 1,
  "session_id": "runner_example",
  "revision": "17",
  "capabilities": {"enqueue": true, "edit": true, "move": true, "cancel": true, "pause": true, "resume": true},
  "barrier": {"code": "session_busy", "command_id": null},
  "active": null,
  "items": [{
    "item_id": "pqi_example", "state": "pending", "text": "补充单元测试",
    "body_revision": 1, "command_id": null,
    "created_at": "2026-12-01T02:00:00Z", "expires_at": "2026-12-02T02:00:00Z",
    "allowed_actions": ["edit", "move", "cancel", "pause"]
  }]
}
```

列表正文按现有显示脱敏政策投影；编辑者提交的是完整替换文本，编辑对话明确提示这一语义。队列原文不写 transcript，派发后的原生消息继续来自节点事件。卡片用 item_id／command_id 关联，不能按相同文本去重。

### 5.2 保存

```http
POST /api/sessions/<session_id>/prompt-queue/items
Content-Type: application/json
```

```json
{"client_token":"queue-submit-unique-1","text":"补充单元测试"}
```

返回 `202 {item, revision, replayed:false}`。同 actor、session、初始正文与 token 找回原 item，`replayed:true`；item 后来被编辑也不能与初始正文 token 冲突。其他绑定复用 token 返回 409 `idempotency_conflict`。创建不要求旧 revision，顺序取服务端提交顺序。

token 1–128 字符，禁止控制字符／首尾空白；前端生成高熵唯一值。queue 和旧直接消息使用不同 token 命名空间，客户端不得把一个操作的 token 自动转投另一端点。已知找回需先核验当前读取权限；失去新写权限但仍有读权限时，只允许返回原操作，不能产生新副作用。

### 5.3 修改

编辑、暂停、恢复、移动只允许原提交者且其当前仍有会话控制权限；个人 AGY 会话的原账号准入失效后，原提交者只能恢复原操作或取消待发项，不能保存、编辑、暂停、恢复、移动或确认失败屏障。其他 actor 在 `provider_account_forbidden` 下不能读取该队列、取消其 item 或看到正文；lookup 仍按原 actor/session 作用域返回 404。读取权限本身不授予修改权。前端逐 item 使用后端 `allowed_actions`，不能仅用全局 capabilities 推导。

```http
POST /api/sessions/<session_id>/prompt-queue/mutations
```

```json
{
  "request_id":"queue-edit-unique-1",
  "expected_revision":"17",
  "action":{"type":"edit","item_id":"pqi_example","text":"补充边界条件测试"}
}
```

action 是严格区分的对象：

| type | 精确字段 | 允许状态 | 效果 |
|---|---|---|---|
| edit | `type,item_id,text` | pending、paused | 替换正文，body_revision+1，期限不变 |
| cancel | `type,item_id` | pending、paused、blocked | cancelled，后续不创建命令 |
| pause | `type,item_id` | pending | paused，若队头则阻止后续自动派发 |
| resume | `type,item_id` | paused | pending，不自动解权限或 unknown 屏障 |
| move | `type,item_id,before_id`，before_id 可 null | pending、paused | 改未派发顺序；不能越过 active／unknown |
| acknowledge_failure | `type,command_id` | lane 为 review_required 且绑定同一已知终态命令 | 清除 review_required，不修改原结果 |

返回 `200 {receipt:{request_id,outcome,applied_revision},snapshot}`。request_id 同载荷找回原 receipt，同时带当前 snapshot；不能重新执行。新请求 revision 不匹配返回 409 `queue_changed`。权限已核验且载荷有效的确定性拒绝也持久记录；旧请求即使遇到状态恢复仍重现原拒绝。存储错误不伪造确定性拒绝。

### 5.4 找回、事件与错误

```http
POST /api/sessions/<session_id>/prompt-queue/operations/lookup
GET /api/sessions/<session_id>/prompt-queue/events?after=<opaque_cursor>&limit=100
```

lookup 是无副作用的只读查询，正文严格为 `{"client_token":"queue-submit-unique-1"}` 或 `{"request_id":"queue-edit-unique-1"}`，两个字段只能出现一个。前者返回当前 actor 的原提交，后者返回其原 mutation receipt 与当前 snapshot；找不到返回 404。原 token 不进入 URL、access log 或错误。该查询可在恢复时自动重试，不创建 item、command 或 mutation。events 仅有界失效通知，不携带正文；cursor 必须校验 session 绑定。首次／缺口／cursor 过期均重取完整队列快照，不拼凑缺失事件。

| HTTP | code | 客户端行为 |
|---|---|---|
| 400 | invalid_message / invalid_queue_action / invalid_cursor | 展示原因，保留草稿，不重试 |
| 401/403/404 | 既有身份与对象错误 | 停新写，清理不可见正文，保留不含正文的恢复标识 |
| 409 | queue_changed | 重新读取；用户审阅后用新 request_id 再修改 |
| 409 | queue_already_committed | 展示原命令，不把取消说成成功 |
| 409 | queue_pending | 旧直接入口提示使用现有队列；不插队或自动转发 |
| 409 | idempotency_conflict | 停止该操作，不能生成新 token 自动规避 |
| 409 | queue_target_changed / queue_unsupported | 展示绑定变化／不支持；不自动转直接发送 |
| 429 | queue_capacity / queue_rate_limited | 保留草稿，按 Retry-After 恢复按钮 |
| 503 | queue_unavailable / queue_key_unavailable | 状态未知时先查原操作；不自动换端点或重新派发 |

## 6. 准入与派发算法

新增纯 `queue_scope` 与既有 `session_access` 共享身份判定。它可忽略“当前 busy”以允许保存，不能忽略身份未验证、撤销、family 不支持、交互终端、缺 key 或服务不可用。

### 6.1 保存／修改事务

1. HTTP 认证，读取当前会话与 actor 资格；只读恢复先查当前可见性。
2. 打开 Supervisor DB `BEGIN IMMEDIATE`，检查原 token/receipt；冲突不能覆盖。
3. 对新操作复验 scope、target digest、容量和速率；修改另做 expected revision CAS。
4. 成功保存 item／密文或 mutation 后递增 session revision，追加无正文 queue_event。mutation 的确定性拒绝另存 receipt、不递增队列 revision；schema／权限校验失败和存储错误不保存伪回执。提交的容量／速率拒绝未接受 item，不占用 submission token，后续仅由用户显式重试原提交。
5. 提交后响应；不在此事务调用节点、模型、网络或跨库写入。

跨 session/adoption 库的读取不是原子授权保证。P0 排除 adoptions；受管会话的身份、全局权限仍可能随后变化，派发与节点均继续复验，已接受队列不构成不可撤销授权。

### 6.2 promotion 事务

dispatcher 先收集可信会话、当前 actor 政策、boot/freshness 和结果证据，再逐 session 进入短事务：

```text
BEGIN IMMEDIATE on commands.db
read lane, current ordered head and any active item
reconcile prior active from exact command + continuation result
if unknown/review barrier/paused/invalid scope: record reason and stop
verify head not expired, target unchanged, actor still allowed
verify fresh idle evidence and no competing native command
decrypt exact body revision and verify digest
wire = SupervisorService.enqueue(
    machine, session, attempt, 'append_user_turn', 'operator_requested',
    payload={'text': body}, idempotency_key='prompt-queue:' + item_id,
    connection=conn)
set item committed and command_id = wire.command_id
append queue event and audit; increment revision
COMMIT
```

这段是事务顺序规格伪代码，对应实现接点是 queue repository 的 `promote()` 与 service 的 `issue()`。现有 enqueue 支持同库外部 connection；queue repository 验证连接属于同一文件、已在事务内，复用原签名、优先级与审计。严禁先调用 `SessionService.send_message()` 单独提交，再回写 item。

### 6.3 统一执行槽与旧入口

所有 `append_user_turn` 创建路径，包括网页直接发送、主助手工具、普通文本形式的问题回答，都经过同库 lane guard。已有 token／已存在 command 的恢复查询先处理，不因 active item 被误拒。

- 有未解决的 queue active 或更早直接追加命令：新普通直接发送返回 `session_busy`，queue promotion 不创建第二条。
- 一次入队与旧直接发送并发：Supervisor DB 写事务只允许一方先占槽；队列有待发时，新直接普通消息不可抢到队头前，返回 `queue_pending` 并提示使用队列。
- `answer_native_request` 是当前运行的解除阻塞动作，沿独立交互合同，不被普通追加槽屏蔽。
- 旧普通文本问题回答需要证明它对应当前交互；有未知屏障时不得盲续接。P0 资格中的 managed engine 必须明确这一分支。
- terminate/quarantine 继续优先，和 command 状态变更同事务设置 lane barrier；旧 queued item 保留 blocked，不能在 stop 回执后自动复活。

节点执行前仍复验目标、账号、当前 writer 和运行槽。Hub 新鲜 idle 只能降低冲突概率，不能替代节点原子互斥。

### 6.4 结束与下一轮

只有下列证据全部成立才自动清除成功屏障：同 session／command／attempt 的 continuation result 为 `execution_state:succeeded`，节点证明对应本地进程／原生回合结束，且后续新鲜状态允许续接。结果收集 `unavailable` 不等于执行失败；只要执行终态可证明，可释放槽，但 UI 必须说明 diff 不可用。

receipt `succeeded/appended`、文本中“完成了”、另一个 session 的完成状态都不能替代结束证据。发生结果与回执矛盾时标 unknown 并保留证据，不选择较乐观的状态。失败与明确未启动拒绝设置 review_required；不自动重新排队该 item。

## 7. 恢复与竞态矩阵

| 故障窗口 | 持久事实 | 恢复动作 | 禁止动作 |
|---|---|---|---|
| 保存提交前崩溃 | 无 item | 原 token 找回无记录后，用户可重试原提交 | 自动换 token |
| 保存提交后 HTTP 丢失 | 有唯一 item | 只读 lookup 找回 | 新建第二项 |
| 编辑与 promotion 并发 | SQLite 事务确定先后 | 编辑先则新正文派发；promotion 先则 409 | 编辑已签名 envelope |
| promotion 提交前崩溃 | item 与 command 都未变化 | 重新评估同一队头 | 留半条 command |
| promotion 提交后进程退出 | committed item + 原 command 同在 | 查原 command；无第二次 enqueue | 新 command_id 重发 |
| 节点 poll 响应丢失 | 已有 dispatch 证据 | 依现有协议核对；未知持槽 | 因租约到期重新执行 |
| 原回合结束但结果上传失败 | 节点 durable result spool | 只重传原结果，Hub 等待 | 再次运行 Agent 生成结果 |
| 签名命令过期 | 可能有／无 dispatch 证据 | 无 dispatch 可判未启动；有 dispatch 且无终态则 unknown | 统一当作未执行 |
| 队列目标／账号绑定变更 | 冻结 digest 不匹配 | blocked，用户取消或到新会话重新提交 | 隐式切目标或账号 |
| 权限撤销／节点隔离 | 当前准入不允许 | 阻止新派发，保留已发命令核对 | 把已发标 cancelled |
| 旧 tab mutation 延迟到达 | 原拒绝 receipt 已保留 | 返回原拒绝 | 状态恢复后再次应用 |
| 双 Hub dispatcher 竞争 | 同库串行事务与 active 唯一索引 | 一个创建，另一个观察原 item | 仅靠进程内锁 |

## 8. 前端交互

- 默认明确标注“排入下一轮”。忙碌时仍可编写；unsupported 时保留只读说明，不诱导尝试发送。
- 待发列表显示顺序、暂停、阻塞、剩余期限和当前可用动作。编辑保留原 token 对应的 item，使用新的 mutation request_id。
- POST 前将冻结操作保存到当前账号的 IndexedDB journal；P0 只恢复 queue 操作和草稿，不要求缓存全部历史。只有稳定 `account.id` 才进入 `API origin + account + session` 命名空间；edge/token 操作员使用当前页面内存，并明确提示刷新或关闭后无法找回本地正文。
- 刷新先调用只读 lookup 找回、再读队列；业务写 POST 不自动重放。浏览器离线只保存本地草稿，必须在线确认入队。
- 响应未知保留原操作；在找到 item 前不提供新 token 自动重试。取消与派发冲突必须显示实际 command。
- 切账号、退出、撤销读取权限时清除对应缓存正文。非账户模式 `/api/operator/session` 返回 `auth_context`，由 12 小时 host-only、HttpOnly、SameSite=Lax nonce cookie 与当前真实 operator 计算 opaque HMAC；TLS 使用 Secure 与 `__Host-` cookie。nonce 可由客户端控制，context 只是同 document 的内存隔离提示，不是认证凭据、授权、actor 或持久 journal key。context 变化／失效时，现有 `identityLifetime` 中止异步工作、销毁所有 route cache 并重载；账户模式仍按 `user.id/role` 比较且身份读取不写登录 cookie。存储失败明确提示草稿仅在内存。
- 清理由 shell 的账号生命周期统一发起，不依赖某个 route 是否仍在 LRU。IndexedDB 记录绑定 localStorage 中的账号 lifetime token；每次异步读取、写入、清理和完成都重新核对。退出先持久写入新 pending token，清理成功仅写该 token 的独立回执；失败/超时后刷新仍保持 memory-only，旧 tab writer 或旧清理均不能影响新 lifetime。升级前没有 token 的本地正文不回读。双存储同时不可写且新文档恢复后无法仅凭客户端证明撤销，详见[验收边界](../../testing/prompt-queue-acceptance.md)。
- 队列 snapshot polling 和显式“刷新队列”均遵守服务端 `Retry-After`；其他连续读取失败使用 1、2、4、8、15 秒封顶退避，成功读取后恢复普通间隔。读取退避不冒充写入结果，也不触发业务 POST。
- 1440px 显示队列侧栏；390px 使用独立 sheet，键盘可完成编辑／移动／取消。不能只依赖拖拽或颜色。
- 视图 suspend/dispose 停读与释放订阅；迟到结果不得写入其他会话。queue cursor 与 transcript cursor 分开保存。

## 9. 配置、迁移与回滚

`FleetConfig` 字段：`prompt_queue_enabled=False`、`prompt_queue_dispatch_enabled=False`、`prompt_queue_interval_s=1.0`、`prompt_queue_batch_size=32`。环境变量分别为 `AGENT_FLEET_PROMPT_QUEUE_ENABLED`、`AGENT_FLEET_PROMPT_QUEUE_DISPATCH_ENABLED`、`AGENT_FLEET_PROMPT_QUEUE_INTERVAL_S`、`AGENT_FLEET_PROMPT_QUEUE_BATCH_SIZE`；interval 允许 1–60 秒，batch 允许 1–32 个会话。dispatch 开启而 API gate 关闭时拒绝启动。容量、期限、freshness 首版作为验证过的固定常量，后续需要配置化时另加范围校验。API/schema/加密依赖失败返回明确 unavailable；不得自动使用临时数据库。

迁移顺序：

1. 使用现有部署 SOP 对包含 Supervisor DB 的六库做一致快照，保留密钥、schema 指纹和当前回滚包。
2. 升级 Hub（两个 gate 关闭），仅在启用 schema 初始化时创建独立表与版本；未知版本、部分表、错误索引／约束一律回滚并保留原库。
3. 升级并验证一个受管节点的 `queued_followup_v1`，旧节点 capability 缺失保持直接发送行为。
4. 开 API gate，dispatch 关闭，验证保存、修改、重启恢复；再对试点会话开 dispatch。
5. 完成真实引擎与双端证据后扩大；不能用 Hub 代码版本替代节点客户端版本。

兼容期间新队列表不改变旧表 reader，但**旧二进制不理解 active lane**。生产不能同时运行旧写入者与已启用队列的 Hub。回滚先关闭新接收和 promotion，继续读／核对原命令；排空已知 active。unknown 未解决时维持新版本只读核对或冻结节点，不能启动旧 writer 绕过屏障。

不得仅恢复旧 DB 快照而遗忘节点已接收命令。涉及新执行的回滚必须保留当前 command／结果 ledger，并对节点 reconcile；取消待发项是显式操作。文档发布本身不触发数据库迁移。

## 10. 可观测性与完成门槛

日志只记录 item_id、session_id、command_id、状态、reason、耗时、计数与 request_id。指标标签避免 session／item 高基数，使用 family、reason、state。至少记录：pending_count、oldest_pending_age、promotion_latency、unknown_count、mutation_conflict、recovered_operation、duplicate_command_created。

当前实现每个 Hub 进程使用固定字段计数和固定桶的时延直方图，标记 `process_lifetime=true`，重启后归零；不是持久审计或跨 worker 汇总。`promotion_latency` 以 item 保存至 command/item 同库提交的秒数计，只在提交成功后记录；`mutation_conflict` 只计第一次持久保存的 `queue_changed` 拒绝，回放不重复计冲突；`recovered_operation` 记录对外找回原提交、mutation 或 lookup 的次数，内部权限预查不计。

Dispatcher 每 30 秒最多输出一条 `prompt_queue_telemetry` 固定 JSON 摘要，不含 actor、session、item、command、token 或正文。pending 和 active gauge 各通过已有 partial index 最多读取 10001 条；超过窗口时相应值为 `null` 且 `gauges_complete=false`，禁止把局部计数当全量。采样或日志失败不会中断派发与核对。

`duplicate_command_created` 只计此进程在一次已提交 promotion 中观察到同一 item 对应两个不同持久命令，正常复用原 command 不计；`duplicate_command_audit_complete=false` 表示没有进行全库审计。此计数必须为 0，但 0 不能单独证明全库无重复，唯一性仍依赖同库事务、唯一约束和故障测试。无法证明唯一性的故障为阻断发布缺陷。P0 完成需通过 [Q 验收矩阵](delivery.md#3-p0-故障与验收矩阵)，包括数据库重启／并发、旧入口竞争、跨平台 node fixture、真实引擎边界、1440/390 浏览器及 feature-off 回归。
