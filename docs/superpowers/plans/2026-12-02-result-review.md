# Immutable Result Review Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为原 command-bound continuation result 提供可信 diff 行坐标、版本化批注与显式同库 queue 回送，保留不可变历史和原操作恢复。

**Architecture:** 结果仍由 Session DB 的 `ContinuationResultRepository` 拥有；review service 经当前 `SessionService.inbox_read_context` 验权后读取保存的结果，纯 parser 不访问磁盘。批注、版本、操作 token 与 delivery association 在现有 Supervisor command DB 增加独立 schema marker；回送使用 PromptQueueRepository 的原事务端口，冻结 comment revisions 与队列项在同一事务关联，不建立第二 outbox。

**Tech Stack:** Python/Flask、现有 SQLite/AEAD、pytest、原静态 JavaScript 与已安装 Playwright。无新依赖。

## Implementation status / 2026-12-02

- R1：`fa74be4` + `9f905d3`；独立 review 未发现已证实 P1/P2。79 个 parser cases，主控 parser/旧结果联合148通过。
- R2 与 R3 HTTP/装配：`b1ad2e6`；主控10文件联合425通过（12.07s）。`ReviewResultReader` 独立提供 `mode=ro/query_only` 的原 Session DB 源端口，避免旧 result service 的维护写。
- R2 显式保留维护：`ec3d05d`，有界清除7天过期密文并保留全部操作／投递证据；缺密钥可维护，读路径不维护。新增11项 RED→GREEN 后，主控8文件联合321通过（10.03s）。
- R3 UI 与1440/390浏览器验收正在实施；不因 HTTP fixture 通过而勾选整个 R 包。
- gates `result_review_enabled` / `result_review_migrations_enabled` 均默认关闭；原 result store 与 command DB 分库，不声称跨库事务。

## Global Constraints

- 只在当前 `codex/` 隔离分支写入；UTF-8 无 BOM；不复制 tarobird AGPL 源码。
- 遵守 [R 规格](../../development/agent-workbench/subsystems.md#r不可变结果审查与批注回送)：正文 1–2000 字、最多 50 条未发批注、每次范围最多 50 行，坐标来自保存的可信 hunk。
- parser 的 `result_digest` 来自规范化完整保存结果，不含 transport cursor；`file_key` 与 `hunk_digest` 由后端生成，不接受文件系统路径。
- binary/truncated/redacted/partial、损坏/重叠 hunk 或不确定 path 只读。保守不支持的 diff 可以浏览，不能伪造可信坐标。
- 同一次回送只绑定冻结的 comment ID/revision；之后编辑产生新 revision，不能改已发文本。accepted/unknown queue 不重放、不改投新会话。
- gate/migration gate 独立且默认关闭；迁移要求原库、密钥、显式备份与 integrity check；API-only 启动只读 inspector。
- 真实账号、模型与生产发布不在本地 fixture 授权内；production snapshot 阻塞保留。

## File Ownership and Ports

| 文件 | 责任 |
|---|---|
| `hub/domain/result_review.py` | 纯 immutable result digest、Git unified diff parser、可信行选择与 quote digest |
| `hub/domain/review_comments.py` | scope、严格 create/edit/deliver DTO、CAS 与状态；无 DB/HTTP |
| `hub/infrastructure/review_comment_schema.py` | 原 Supervisor DB `review_comment_schema=1` 的显式迁移与只读 inspector |
| `hub/infrastructure/review_comment_repository.py` | AEAD revision、token/CAS、原 queue transaction 与 delivery association |
| `hub/application/review_comment_service.py` | current actor/session/source account、immutable result 和 queue admission 的编排 |
| `hub/http/review_comment_routes.py` | 严格 JSON/query、no-store、operator boundary；无领域决策 |
| `hub/composition/review_comments.py` | default-off 依赖检查与装配；不启动后台 worker |
| `frontend/assets/views/agent-chat/result-review.js` | 与原 turn-results 共享生命周期的 diff/批注组件 |
| `tests/test_result_review.py` | parser、不可变 digest、可信坐标与恶意 diff |
| `tests/test_review_comments.py` | schema、幂等、CAS、原子 backsend、故障和权限 |
| `tests/test_result_review_frontend.py` | 严格 DTO、DOM 安全、操作 journal、1440/390 Chrome |

`parse_result_review(raw) -> ResultReview` 接受原结果 DTO（允许剥离一个原 `cursor`）；输出 immutable `result_digest`, `files`, `read_only_reason`。每个 file 有 `file_key`, `path`, `old_path`, `status`, `hunks`, `commentable`, `reason_code`。每个 hunk 有 `hunk_digest`, old/new range 与带 side 行号的纯文本行。`select_review_lines(review, file_key, side, start_line, end_line, hunk_digest) -> ReviewSelection` 必须选择单个可信 hunk 内连续存在的 side 行，返回后端生成 quote 与 digest。

## Task R1: Immutable Diff Coordinates

- [x] **Step 1: RED tests.** 在 `test_result_review.py` 导入尚不存在的 parser；用独立 literal diff 测新增、修改、删除、rename、quoted UTF-8 filename、无换行、empty file、hunk 默认 count、0-count range、CRLF、binary 和 mode-only。测试 malformed/count mismatch、overlap、重复 path、trailing junk、超范围/跨 hunk、body redaction/truncation/partial、伪路径及 digest 变化。
- [x] **Step 2: Observe RED.** 执行 `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_result_review.py -q -p no:cacheprovider --tb=short`，先记录 missing module/symbol，不用仅 source-string tests。
- [x] **Step 3: Implement parser.** 调用原 `validate_result`，规范化 JSON 后 SHA-256；100 KiB patch、最多128 files/512 hunks/10000 lines；解析 Git text headers/hunk counts，对未知 metadata 和 C-quoted path fail closed 为只读。返回冻结 dataclass，不读取工作区或运行 git。
- [x] **Step 4: GREEN and old result regression.** 执行 `tests/test_result_review.py tests/test_continuation_results.py`，确认原保存结果与当前磁盘完全隔离。原 `test_continuation_results.py` 已含 redaction、binary、命令绑定、HTTP、旧 DTO 与不可变恢复场景；不杜撰另一个 security suite。
- [x] **Step 5: Checkpoint.** 仅 stage parser/tests，本包不暴露 HTTP 或新的控制权。

## Task R2: Comment Schema, Versions and Atomic Queue Delivery

- [x] **Step 1: RED transaction tests.** 同 token并发只一comment、different payload conflict；edit CAS旧revision拒绝；最多50未发；AEAD/AAD错绑；body expired；两个delivery同时发送只一个item；queue insert/audit/association 任一点异常全回滚；恢复只读原token且不再调用submit。
- [x] **Step 2: Freeze schema.** 原Supervisor DB marker `review_comment_schema=1`；comments identity+scope、immutable revisions AEAD、operation token/binding digest、delivery header及成员revision association分别建表，FK/UNIQUE/CHECK完整。comment ID `rc_`+32hex，delivery ID `rcd_`+32hex，token仅digest。正文不写audit/公开目录。
- [x] **Step 3: Implement repositories.** 新建前显式备份，拒绝missing/future/partial/weakened schema；API read使用mode=ro/query_only。write使用BEGIN IMMEDIATE；原queue same-connection submit port检查同DB与内部caller authority；frozen ordered comment revisions合成bounded修复请求，最多2000字/8000B（超出拒绝并要求减少选择，不静默截断）。同事务queue item+delivery+revision成员；跨库result源只读且不可变，不宣称跨库事务。
- [x] **Step 4: Source service admission.** 每次当前actor/session读取；comment创建/编辑复验原result_digest/file/hunk/lines，正文引用由parser生成。delivery前复验原comment所有权、原result scope、current queue scope；machine/attempt/workspace目标变化拒绝；没有queue capability只允许保存，不自动launch/handoff。
- [x] **Step 5: GREEN.** `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_review_comments.py tests/test_result_review.py tests/test_prompt_queue_repository.py tests/test_prompt_queue_authority.py tests/test_prompt_queue_lane.py -q -p no:cacheprovider --tb=short`。补two connections并发、retention/recovery和原queue兼容。
- [x] **Step 6: Checkpoint.** 仅domain/schema/repository/service与对应tests；gate尚不装配，不能声称端到端完成。

## Task R3: Strict HTTP, Existing Turn Results and Recovery UI

- [x] **Step 1: Freeze wire.** `GET /api/sessions/<sid>/results/<cid>/files` 返回版本化bounded parser projection；`GET .../comments`有界50条；`POST .../comments`严格create字段；`POST .../comments/<id>`严格revision edit；`POST .../comments/deliver`严格`client_token,comments:[{comment_id,revision}]`；`POST .../comments/operations/lookup`严格原token。所有lookup不重发业务POST。
- [x] **Step 2: RED HTTP/composition.** 未装配404且不创建表；operator与machine auth隔离；ordinary account原native拒绝；额外字段/重复JSON key/query/path/native fields拒绝；任何错误no-store。装配独立review/migration gates，使用原session/result/queue/supervisor services。
- [ ] **Step 3: UI integration.** 先按awesome-ui-kit查找现有diff/timeline/input组件，再复用原turn-results detail生命周期。用textContent展示patch/quote/body，side行按钮仅可信hunk开放；手机先只读diff。批注正文按account/origin/session/result隔离草稿，写前冻结operation，refresh/timeout只lookup原token，失权立刻清明文与迟到response。
- [ ] **Step 4: Browser evidence.** 1440/390：历史文件改删不影响旧结果、side正确、无换行/rename、恶意HTML只显示文本、过期revision可见冲突、无queue只保存、明确delivery只一个item、response loss/reload无第二POST、account切换隔离、键盘/溢出/输入可见。
- [ ] **Step 5: GREEN and compatibility.** `tests/test_result_review_frontend.py tests/test_review_comments.py tests/test_continuation_results.py tests/test_native_chat_frontend.py tests/test_prompt_queue_frontend.py tests/test_frontend_contracts.py`；追加release/layout/packaging tests，截图与网络计数保留。
- [ ] **Step 6: Documentation closure.** 同步README/subsystems/delivery/references/API与vault master导航。没有真实family/生产证据仍默认gate off；回滚冻结新comment/delivery，保留原queue/unknown与receipt，不把清空批注当Workflow接受。
