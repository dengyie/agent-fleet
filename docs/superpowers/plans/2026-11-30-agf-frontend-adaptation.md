# AGF frontend adaptation

Implement against the public contracts in [native-cli-api](../../native-cli-api.md) and [native-session-api](../../native-session-api.md). Backend authority and process execution remain on the Hub/node.

1. Preserve validated public launch origin, terminal type and native identity metadata. Add regression coverage for active/unbound sessions that still permit lifecycle controls.
2. Read bounded terminal source events for AGF sessions, render them as literal terminal records separately from canonical messages, and preserve Hub cursor identity and disclosure state. Keep ordinary archived source records out of normal chat reads.
3. Surface provenance and capture limitations in directory, chat and inspector. Explain busy/unbound delivery without disabling authorized lifecycle actions.
4. Add a collapsed local-terminal launch guide to the new conversation and directory surfaces. Reuse awesome-ui CodeBlock patterns and existing theme/components. Commands run on the selected computer; no browser shell API or invented remote launch action.
5. Run focused contract, service and real-Hub browser regressions (desktop/mobile, literal text, repeated messages, controls, initial metadata failure and guide). Review changed call chains, rebase onto current main, merge and follow production CI. Verify public release SHA/assets and authenticated browser behavior.

Scope boundaries: no backend changes, Google login, native CLI model calls, terminal stdin injection or permission inference from Agent family/session ID.
