# Frontend component provenance

Selected Vanilla components are adapted from the user-requested [dengyie/awesome-ui](https://github.com/dengyie/awesome-ui), revision `79a7f8186fd33cd7354f7d30534b889d50d83e98`:

- `UiIcon`: original icon dictionary and escaping; semantic aliases map legacy call sites to the shared icon set. Upstream attributes the geometry to Tabler Icons (MIT).
- `ChatPromptInput`: retained textarea sizing and IME handling; enhances application-owned form controls, does not clear drafts before server acceptance, and omits unsupported attachments.
- `StreamMarkdown`: retained component contract; bundles marked and DOMPurify locally, uses a restricted sanitized fragment, and disables embedded images/HTML/style and non-HTTP links.
- `ToolCallBadge`: retained disclosure and states; escapes all dynamic fields, localizes labels and exposes expanded state.
- `AutoScrollAnchor`: retained scroll/follow behavior and UiIcon; supports the nearest `data-chat-scroll` container, observes viewport size changes, cleans up listeners/observers and scheduled frames, and respects reduced motion. The assistant places its jump control in a non-scrolling viewport wrapper above the composer. Falls back to document scrolling on other surfaces.

## Session directory components (2026-11-29)

`StatusCountTabs` (ledger #114) and `EmptyState` (#27) are consumed from awesome-ui revision `93db8fbc407a5374fd0128eb1fe6a3534caee8ba`, after querying that revision's 260-component registry and reading its design guidelines. Tabs receive application-owned capability labels without invented global counts; the local adaptation adds roving keyboard focus, escaped counts and live JSON-attribute updates. EmptyState reuses the existing UiIcon dependency. External application CSS maps both components to the existing light/dark theme; no Tailwind runtime, new npm dependency or duplicated chat components are introduced. Directory traversal and current authority use only the public backend contract.

The selected awesome-ui revision contains no repository-wide license file; no broader license is inferred here. Reuse was explicitly requested by the repository owner. The original source URLs and revision are retained for audit and updates.

The AGF local launch guide (2026-11-30) follows the same revision's `CodeBlock` pattern: language header, literal command text and clipboard feedback. It uses application DOM helpers and theme tokens without importing Tailwind classes or another component runtime. Terminal source records use native disclosures and literal text independently of Markdown messages.

Markdown dependencies are committed browser ES modules, not runtime CDN calls or a new build framework:

- marked 16.4.2 — MIT; `assets/vendor/marked-LICENSE.md`.
- DOMPurify 3.3.0 — Apache-2.0 OR MPL-2.0; `assets/vendor/purify-LICENSE`.

The sanitizer is required because model output and tool responses are untrusted input. These modules have no authority over API access or backend state.

## Workspace design references (2026-10-05)

The shell and assistant layout were independently implemented after inspecting the authenticated browser DOM and deployed CSS/JavaScript of [PromptQL](https://prompt.ql.app/project/promptql-community/promptql-playground/bot/c2b89889-c88c-4aeb-a522-b5feef3eb3c3) and [Windhub](https://chat.windhub.cc/chat). PromptQL informed the independent artifact/operation panel; Windhub informed warm neutral surfaces, history navigation, centered conversation and composer controls. No application bundles, branding, conversation contents or account data from those sites are included.

Request metadata follows Windhub's compact model/token/duration/cost/time hierarchy and disclosure motion. The five token categories were verified from its accessible labels and cost breakdown. The implementation uses native details, stable DOM updates and the existing UiIcon library; no reference application code or user chat data is copied.

Metadata-specific icon geometry is from Tabler Icons revision `96593940f6ec5cfc8078c0e023a181f0778f87e9` (MIT), bundled in UiIcon with `assets/vendor/tabler-LICENSE`; no icon runtime or CDN dependency.

## TaroBird interaction study (2026-12-02)

Reviewed [cloveric/tarobird](https://github.com/cloveric/tarobird) revision `516fea92dcda2930f8271ab8b03a65c98b900728`, especially `ConversationOverview.tsx`, `ConversationList.tsx`, `ConversationPanel.tsx` and the published overview screenshot. The independent session inbox borrows the interaction ideas of host navigation, visible attention states and compact conversation context. Application-owned DOM helpers, existing awesome-ui controls and Fleet theme tokens implement it; no TaroBird source, assets, branding or dependencies are bundled.

Fleet deliberately derives counts only from loaded public directory DTOs. It does not infer unread conversations or node connectivity from session activity. Server capability filtering, pagination and authority remain independent of local activity filters. See [frontend behavior and acceptance](../docs/native-web-frontend.md#会话收件箱).

## Collaboration workflow timeline (2026-12-02)

`AgentStepTimeline` follows the inspected Vanilla component contract (`steps` property with `pending`, `running`, `done`, and `error` presentation states) in the same awesome-ui source. The fleet adaptation uses literal DOM text, the existing `UiIcon` module, and application CSS tokens instead of Tailwind class markup. Presentation states never change the authoritative Workflow execution, validation, or acceptance state; an `unknown` execution is shown as requiring reconciliation.

`StatusIndicator` follows the inspected awesome-ui Vanilla `status`, `label`, and `show-dot` attributes at local revision `864ffa008dbdab9db68b3a75feb907408eaa9925`. The adaptation renders literal DOM text, tolerates Node imports, and uses existing theme tokens. The read-only engine explanation also reuses `EmptyState`; unknown facts retain a neutral label and do not confer execution authority.
