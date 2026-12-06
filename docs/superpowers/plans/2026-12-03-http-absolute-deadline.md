# HTTP Absolute Deadline Implementation Plan

> **For agentic workers:** execute this plan in the assigned worker after Root approves its exact contract. Root owns integration and commits. This worker must not stage, commit, edit adjacent provider/Hub code, or modify another worker's files.

**Goal:** add one shared HTTP transport entry point whose DNS wait, connection, TLS handshake, headers and body use the caller's original monotonic nanosecond deadline and cancellation Event.

**Architecture:** retain the relative `open_http` interface and `_Deadline` behavior used by ordinary providers, MCP and web push. A separate absolute owner shares the existing bounded DNS resolver and HTTP/TLS handlers, observes the caller's Event without mutating it, interrupts its current socket, and transfers response ownership to the existing `DeadlineResponse` wrapper. A caller consumes and closes the response before reporting a completed physical request.

**Tech Stack:** Python standard library (`http.client`, `urllib.request`, `socket`, `ssl`, `threading`, `time`), pytest, existing installed cryptography/Werkzeug loopback TLS helper. Python 3.10 source syntax; no added dependency or download.

## Global constraints

- Work only in `codex/agent-workbench-prompt-queue` in the existing isolated checkout. Preserve all other workers' changes.
- Own exactly `fleet_core/http_transport.py`, `tests/test_provider_transport_boundaries.py`, and this plan. Root owns reciprocal documentation links and integration.
- UTF-8 without BOM, LF and a final newline.
- Preserve `open_http(request, *, timeout_s, use_proxy=True, address_policy=None)` and its existing relative-time behavior. `_Deadline.expires`, `_Deadline.remaining`, socket ownership and `_Resolver.resolve(address, deadline)` remain compatible with the original web-push caller.
- No Hub/provider/delegation wiring, schema, auth, route, retry, redirect, request replay, dynamic adapter loader or production capability claim.
- The entry point is a transport primitive. It does not prove a provider stopped, remote work ended, complete usage exists, a physical token ceiling is enforced, or production G is qualified.
- The 50 ms value bounds observer wait intervals in this implementation. OS scheduling, libc DNS and arbitrary caller callbacks are not hard real-time or preemptible Python execution.

## Existing authority and baseline

The sibling [delegation budget plan](2026-12-03-delegation-execution-budget.md), section 10, owns E1a. Its exact port passes the same `threading.Event` and an absolute nonnegative int64 `monotonic_ns` deadline into a single physical send. Only E1a's owner sets that Event. E1a's transport implementation must consume a bounded complete body, close the actual response and reclaim its deadline owner before returning `TransportObservation`; this E1b slice does not implement that adapter or manufacture such an observation.

The current [transport](../../../fleet_core/http_transport.py) has a relative `_Deadline`, one timer, a global DNS resolver with capacity eight, explicit raw/TLS socket ownership, and HTTP handlers that return redirects/statuses without following them. DNS workers may finish after a caller times out; a late result cannot connect after the caller has left. The original [boundary suite](../../../tests/test_provider_transport_boundaries.py) already proves provider retry behavior separately from this transport's single-attempt behavior.

Before implementation on 2026-12-03, the following original compatibility command completed with **298 passed in 17.64s** on local Python 3.14.8. This is a local baseline, not Python 3.10/Windows CI evidence:

```bash
python3 -m pytest -q tests/test_provider_transport_boundaries.py tests/test_http_transport.py tests/test_provider_body_retries.py tests/test_provider_contract_fidelity.py tests/test_platform_provider.py tests/test_web_push.py tests/test_mcp_connector.py
```

## Exact public API and error contract

```python
class HttpRequestCancelled(OSError):
    """The caller's shared HTTP cancellation Event was observed."""


def open_http_absolute(
    request: Request,
    *,
    absolute_deadline_ns: int,
    cancel_event: Event | None = None,
    use_proxy: bool = True,
    address_policy: AddressPolicy | None = None,
) -> DeadlineResponse:
    ...
```

`absolute_deadline_ns` must have exact type `int`, with `0 <= value <= 2**63 - 1`; booleans, floats, negative values, overflow and int subclasses raise `ValueError('invalid_http_absolute_deadline')` before DNS, sockets, opener construction or a watchdog starts. `cancel_event` must be `None` or an exact `threading.Event`, otherwise raise `ValueError('invalid_http_cancel_event')` at the same pre-I/O boundary. This is an internal exact-type contract, matching E1a's Event ownership, rather than an arbitrary cancellation callback.

The absolute owner never computes `monotonic_ns() + timeout`, never replaces the caller's origin, never extends a deadline, and never converts an absolute float back into an integer deadline. It computes `remaining_ns = absolute_deadline_ns - time.monotonic_ns()` and converts only this positive remaining duration to seconds for stdlib blocking APIs. A separate DNS or TLS phase cannot receive a new budget.

At every check, a set Event raises `HttpRequestCancelled('http_request_cancelled')`; otherwise exhausted time raises `TimeoutError('http_deadline_exceeded')`. Cancellation has precedence if both are observed at the same check. The original transport's socket/HTTP exceptions and TLS verification behavior are preserved when neither stop condition is observed. Socket shutdown can surface as EOF or an unrelated I/O error, so all pre-header and response-read exits recheck the owner and normalize an observed cancellation/deadline, retaining the underlying exception as its cause. These exception messages contain no host, URL, path, body or credential.

`cancel_event=None` disables external cancellation only. The absolute deadline still applies. The transport calls only `is_set()` on the caller's Event; it must never call `set()` or `clear()`. Its own stop Event is a different private object.

## Exact ownership and observer design

The absolute implementation is an internal `_AbsoluteDeadline` owner compatible with the original `_Deadline` handler contract. It has one lock, one current raw-or-TLS socket, the caller's fixed deadline/Event, one private stop Event and one daemon observer named `fleet-http-absolute-deadline`. It uses **one observer for both time and cancellation**, rather than a timer plus an independently leaking observer.

The observer repeatedly checks cancellation/deadline, then waits on the private stop Event for `min(remaining_seconds, 0.05)`. On a stop condition it calls the original current-socket interrupt operation under the owner lock. It does not send an HTTP request, resolve DNS, parse a body, retry, record a usage event, set the caller's Event, or close a response behind the consumer's back. The synchronous owner and consumer retain cleanup responsibility.

The lifecycle is:

1. Validate exact arguments and stop conditions before starting the observer.
2. Start the observer with exception-safe initialization: failure to start leaves no socket or owned thread.
3. Resolve and connect through the original handlers; register each newly created socket before blocking connection work.
4. When TLS detaches the raw descriptor, register the resulting `SSLSocket` under the same lock before the blocking handshake. The observer always interrupts the live descriptor.
5. Before a response exists, every exit, including unexpected exceptions, stops/joins the observer and closes the current socket in a `finally` block.
6. On successful open, transfer the response and owner together to `DeadlineResponse`. Its `read`/`read1` check the same owner before and after each blocking call, including parser EOF. No new timer, deadline or Event is created on transfer.
7. `DeadlineResponse.close()` is idempotent: close the actual HTTP response, then stop/join the absolute observer and close/clear its current socket in the existing `finally` cleanup. The observer is not the calling thread, so joining it cannot self-join. Closing a response while the observer concurrently expires must not deadlock.

The response remains an explicitly owned synchronous resource. Callers must use `with open_http_absolute(...) as response:` or a `try/finally: response.close()`, even on a read error. An unclosed response is a caller contract violation; this slice does not add garbage-collection authority or claim remote stop. Concurrent reads or close-from-a-second-consumer are not introduced as a supported API. The shared Event is the supported cross-thread interruption mechanism.

## DNS queue, in-flight lookup and late-result contract

The existing global `_RESOLVER` remains the only resolver and retains capacity eight. Add an absolute-aware wait path to that resolver; do not create a resolver per request or an executor per lookup. Original `resolve(address, float_deadline)` callers retain their behavior.

The new path checks the fixed deadline/Event:

- before waiting for capacity;
- after each capacity-condition wait, each at most 0.05 seconds;
- immediately before creating or joining a pending lookup;
- while waiting for that lookup's done Event, each wait at most 0.05 seconds;
- after completion and before returning a result/error;
- again in the connection owner before any address policy, socket creation or address fallback.

An in-flight `getaddrinfo` is not safely cancellable in the standard library. Its existing bounded daemon worker continues to own only that DNS lookup and releases its original capacity slot on completion. A cancelled caller does not delete that slot, spawn replacement lookup capacity, or leave a task which can later connect/send. Tests release their deliberately stalled lookups, wait for `resolver.pending` to empty, and verify no late request. A saturated, permanently stuck libc resolver can reduce available capacity; this implementation preserves the existing bounded fail-closed behavior and does not claim to terminate libc.

The smallest shared seam is to factor `_Deadline`'s resolution call behind an internal `_resolve(address)` method. Relative `_Deadline` calls existing `_RESOLVER.resolve`; `_AbsoluteDeadline` calls the new bounded absolute-aware resolver path. Reuse the same connection/TLS ownership code and same no-redirect opener. A private shared open helper may remove duplicate open/cleanup code, but must leave both public signatures and relative semantics unchanged.

## File map and compatibility boundaries

| File | Exact responsibility |
|---|---|
| `fleet_core/http_transport.py` | Add public cancellation exception and absolute entry point, strict validation/remaining helper, one absolute owner/observer, absolute-aware bounded DNS waits, and cancellation normalization in the existing response/open cleanup. Retain relative behavior and original raw/TLS ownership. |
| `tests/test_provider_transport_boundaries.py` | Append absolute transport tests using real disposable HTTP/TLS peers, controlled DNS stalls and injected socket/observer faults. Keep all original provider regressions unchanged. |
| This plan | Freeze the contract before implementation, then record RED, compatibility, focused and broad evidence plus exact file hashes. |

No change to `hub/platform/providers/openai_compatible.py`, MCP, web push, E1a's two new files or E1a's plan. `_Deadline` is imported directly by original web push, and `_Resolver.resolve` is called there with `deadline.expires`; those seams must remain valid. Existing `open_http` callers still own their responses exactly as before.

## RED and fault matrix

| Test group | Trigger and required evidence |
|---|---|
| Missing public entry | New direct `open_http_absolute` assertion fails against the original transport before implementation. Record actual output and exit code. |
| Exact arguments/pre-stopped | Parametrize bool, float, negative, overflow, int subclass, invalid Event and pre-set Event. An expired absolute deadline also fails before resolver/socket/opener/observer calls; caller Event remains unchanged. |
| Integer original deadline | Controlled `monotonic_ns` samples exhaust one given deadline; no relative origin is minted and positive remaining seconds only decrease. A deadline beyond the float exact-integer range retains nanosecond decision precision. |
| DNS queue cancellation | Occupy a capacity-one resolver with a held lookup, then cancel another request waiting for capacity. It returns cancellation promptly, starts no second lookup and opens no socket. Every wait interval is at most 0.05 seconds. |
| DNS in-flight cancellation | Hold `getaddrinfo`, cancel after its worker starts, and verify the caller exits before the held lookup is released. Release/join the DNS worker and prove zero late connections/sends and empty pending inventory. |
| DNS consumes TLS budget | Spend part of one absolute allowance in a controlled DNS wait, then connect to a real raw peer that stalls TLS. The remaining allowance ends the handshake; it is not reset after DNS. |
| Pre-header cancellation | A real loopback peer receives one GET and withholds headers. Setting the caller's Event makes the blocked open exit with cancellation, the peer observes shutdown, and observer/socket ownership is reclaimed. Exactly one request is seen. |
| Absolute headers/body deadline | Real peer trickles headers or body bytes. Continuous progress cannot renew the fixed deadline. Normalize EOF/I/O to deadline and observe one physical request. |
| Body cancellation | After real headers, block/trickle the body and set the Event. `read` and `read1` exit with cancellation; caller closes in `finally`, and observer/socket disappear. |
| TLS current descriptor | A real TCP peer accepts TLS bytes but never completes handshake. Deadline and cancellation interrupt the wrapped current socket, not the detached raw socket. Test both the actual peer and an injected ownership-order socket/context fault. |
| TLS verification | Reuse the existing installed test helper to generate a disposable certificate. Trusted hostname succeeds, untrusted certificate/hostname fails before application request. No new downloads. |
| No redirects/retry | Parametrize 301/302/303/307/308 plus 503. Caller receives the status, the origin sees exactly one request, and a redirect destination gets zero requests. |
| Idle response and close | Open a response without reading and close it twice. Actual response/socket close once, observer is joined, peer sees EOF; Event remains unset. Repeat enough times to expose retained observers. |
| Exception ownership | Inject opener construction/open failure, observer start failure, address policy failure, TLS wrapping/handshake failure, response construction failure and response.close failure. No owned observer/socket survives. Original failure remains unless a real stop condition must normalize it. |
| Close/expiry race | Release a close and observer stop concurrently using Events/barriers. No deadlock, double transfer or surviving observer. Tests use bounded joins and cleanup, not an unbounded sleep. |
| Relative compatibility | Rerun the unchanged seven-suite baseline, including ordinary provider retries, redirects, MCP address policies, proxy CONNECT/credentials, original resolver saturation, original TLS and web-push `_Deadline` use. |

Wall-clock assertions use generous subsecond bounds with synchronization proving the intended blocking phase. Separately instrument wait durations to prove the <=50 ms polling bound. Passing these tests is not a hard scheduling latency guarantee.

## Task 1: freeze contract and establish RED — complete

**Files:** this plan; append tests only after Root approval.

- [x] Send Root this exact API, ownership/DNS constraints, file map and matrix; Root approved the contract and assigned E1b.
- [x] Append direct absolute transport tests in the original boundary suite. Strict-argument and cancellation tests call that exact public API rather than a second fixture transport.
- [x] Run and preserve actual RED evidence without deleting or replacing earlier unique evidence:

```bash
python3 -m pytest -q tests/test_provider_transport_boundaries.py -k absolute
```

Observed RED on the pre-implementation source: `1 failed, 26 deselected`; the test failed importing the absent `open_http_absolute` entry point. This was not a missing external library or unrelated fixture error.

## Task 2: implement one absolute owner and resolver wait path — complete

**Files:** `fleet_core/http_transport.py`; the focused tests above.

**Consumes:** the exact `open_http_absolute` signature, caller-owned Event and one original monotonic deadline.

**Produces:** an actual original HTTP `DeadlineResponse` with one closeable absolute owner; no observation, authority receipt or provider adapter.

- [x] Add exact validation and `HttpRequestCancelled`, then the nanosecond remaining helper. Test invalid/pre-cancelled/expired input before any worker/I/O and verify Event precedence over an expired deadline.
- [x] Add the resolver's bounded absolute waits sharing its existing pending dictionary/condition/capacity. Test queued and in-flight cancellation, late completion, <=50 ms waits and no-send.
- [x] Add the single absolute observer and reuse raw/TLS socket registration. Test real pre-header, TLS handshake and body interruption plus observer start failure and wrapped-socket ownership.
- [x] Route the absolute open through the original handlers and `_ReturnStatus`, normalize cancellation/deadline after errors or EOF, and transfer/close ownership exception-safely. Test 301/302/303/307/308/503, explicit close, open/response/close failures and expiry race.
- [x] Run the focused command until the actual original transport tests pass; investigate failures before broadening.

```bash
python3 -m pytest -q tests/test_provider_transport_boundaries.py -k absolute
```

## Task 3: fresh compatibility and handoff — complete

**Files:** the exact three owned files only.

- [x] Run the original seven-suite compatibility command after the final code edit. No original assertions were weakened and no unowned production files were changed.
- [x] Run the additional existing transport/MCP consumers:

```bash
python3 -m pytest -q tests/test_mcp_http.py tests/test_mcp_startup.py tests/test_mcp_registration.py tests/test_mcp_catalog_persistence.py tests/test_transport_deadline.py
```

- [x] Run full Ruff on the two owned Python files, Python 3.10 AST parsing, UTF-8/no-BOM/final-newline checks and `git diff --check` for the owned scope. Full Ruff reports only the seven pre-existing findings listed below; the focused check ignoring those existing rule categories passes.

```bash
ruff check fleet_core/http_transport.py tests/test_provider_transport_boundaries.py
python3 -c 'import ast; from pathlib import Path; paths=(Path("fleet_core/http_transport.py"),Path("tests/test_provider_transport_boundaries.py")); [(ast.parse(p.read_text(encoding="utf-8"),feature_version=(3,10)), p.read_bytes().startswith(b"\xef\xbb\xbf") and (_ for _ in ()).throw(AssertionError("BOM")), p.read_bytes().endswith(b"\n") or (_ for _ in ()).throw(AssertionError("newline"))) for p in paths]'
git diff --check -- fleet_core/http_transport.py tests/test_provider_transport_boundaries.py docs/superpowers/plans/2026-12-03-http-absolute-deadline.md
```

- [x] Re-read the matrix against actual tests and inspect all changes, exception cleanup and current-socket transitions. Record fresh results and limitations below; send exact SHA256 hashes in the handoff. Freeze all three files; no stage/commit.

## Verification evidence and remaining boundary

Fresh final verification on local Python 3.14.8 (not Python 3.10 or Windows CI):

```text
python3 -m pytest -q tests/test_provider_transport_boundaries.py -k absolute
30 passed, 26 deselected in 2.28s

python3 -m pytest -q tests/test_provider_transport_boundaries.py tests/test_http_transport.py tests/test_provider_body_retries.py tests/test_provider_contract_fidelity.py tests/test_platform_provider.py tests/test_web_push.py tests/test_mcp_connector.py
328 passed in 18.84s

python3 -m pytest -q tests/test_mcp_http.py tests/test_mcp_startup.py tests/test_mcp_registration.py tests/test_mcp_catalog_persistence.py tests/test_transport_deadline.py
188 passed in 18.18s
```

The initial compatibility baseline recorded above (298 passed) predates the new tests. The fresh result adds 30 absolute cases, leaving existing regressions intact.

`ruff check fleet_core/http_transport.py tests/test_provider_transport_boundaries.py` reports seven existing lint findings: `BLE001` at the original resolver's broad exception capture; `PYI034` at the original `DeadlineResponse.__enter__` (kept compatible with Python 3.10 typing); three `RUF012` class-level fixture header dictionaries in the pre-existing provider tests; and two `SIM117` nested contexts in the pre-existing provider tests. `ruff check --ignore BLE001,PYI034,RUF012,SIM117 fleet_core/http_transport.py tests/test_provider_transport_boundaries.py` is the clean scoped check for the remaining rules. These findings do not occur in the new absolute transport/test code.

The implemented transport remains an HTTP primitive. libc `getaddrinfo` cannot be stopped; caller exit is bounded/polled while its original resolver slot remains occupied until completion. Observer checks are polled at <=50 ms but OS scheduling and blocking system calls are not hard real-time. Callers must close the response to reclaim its owner; no guarantee is made that remote server work stops after local socket shutdown. Verification used Python 3.14.8 only, with no Python 3.10 or Windows CI claim. Root owns the final reciprocal link from the development documentation index; this plan links back to its original delegation authority and does not claim provider settlement or production capability qualification.

## Proxy and CONNECT integration follow-up — 2026-12-03

Root authorized a test-only follow-up in `tests/test_provider_transport_boundaries.py`, plus this appended evidence. The starting absolute baseline was `30 passed, 26 deselected in 2.29s`. No production transport or existing relative transport assertion was changed in this follow-up, and no software or dependency download was required.

The additional 12 cases call the real `open_http_absolute` API. They reuse the existing `test_http_transport.tls_server` certificate/server helper and the original real loopback/select CONNECT relay pattern. The reusable test proxy forwards actual HTTP requests to a separate loopback origin and relays actual CONNECT socket bytes; it does not replace the opener, connection classes, resolver, TLS context or transport response with a fixture implementation.

| Additional integration boundary | Observed contract |
|---|---|
| HTTP proxy and HTTPS CONNECT success | One proxy request and one origin application request; absolute-form HTTP path or target-authority CONNECT path as appropriate; proxy authentication reaches the proxy, origin authorization reaches the origin, and CONNECT does not carry origin authorization. Explicit response close joins the absolute observer and clears socket ownership. |
| Proxied POST 302 and 503, both HTTP and HTTPS | Caller receives the original status and empty body. The proxy sees exactly one request, the origin sees only `/status`, and `/followed` is never requested. No redirect, retry or POST replay is added by the absolute entry point. |
| CONNECT plus response headers/body | The proxy spends 300 ms before returning CONNECT success, then the TLS origin would produce its headers or body after another 500 ms. The original 650 ms deadline ends both variants; a renewed 650 ms allowance after CONNECT would have permitted the response. The origin is confirmed reached and the caller Event remains unset. |
| Cancellation before CONNECT response | After a real CONNECT reaches the proxy, it withholds the response. Caller cancellation produces `HttpRequestCancelled`, the proxy observes peer EOF, no origin application request is sent, and no absolute observer survives. |
| Cancellation inside established CONNECT tunnel | The proxy acknowledges CONNECT and receives actual TLS ClientHello bytes before the test cancels. Those bytes are withheld from the target, proving cancellation of the blocked TLS phase. The caller exits, the proxy sees EOF, and the target sees zero application requests. |
| Target certificate validation through CONNECT | A generated untrusted target certificate and a trusted certificate with a mismatched target hostname both fail with `URLError.reason` containing `ssl.SSLCertVerificationError`. Exactly one CONNECT is observed and no target HTTP request is sent. |

Fresh verification after the final Python test edit, using local Python 3.14.8:

```text
python3 -m pytest -q tests/test_provider_transport_boundaries.py -k absolute
42 passed, 26 deselected in 4.64s

python3 -m pytest -q tests/test_provider_transport_boundaries.py tests/test_http_transport.py tests/test_provider_body_retries.py tests/test_provider_contract_fidelity.py tests/test_platform_provider.py tests/test_web_push.py tests/test_mcp_connector.py
340 passed in 21.20s

python3 -m pytest -q tests/test_mcp_http.py tests/test_mcp_startup.py tests/test_mcp_registration.py tests/test_mcp_catalog_persistence.py tests/test_transport_deadline.py
188 passed in 18.28s
```

The first new-proxy-only run also passed: `12 passed, 56 deselected in 2.19s`. Full Ruff still reports exactly the seven pre-existing findings recorded above; the scoped check ignoring those existing rule categories passes. Python 3.10 AST parsing, UTF-8/no-BOM/LF/final-newline checks and scoped `git diff --check` pass. The unchanged `fleet_core/http_transport.py` SHA256 remains `d5a7f1f65ca204e2acf3e868178cb02f5c00405187366ed3e5bfebc66a7fbfa9`.

These are local loopback integration results, not a claim of compatibility with every enterprise proxy, Python 3.10 runtime or Windows CI. The timing bounds retain the original OS scheduling limitations. This follow-up adds transport coverage only; provider settlement and higher-level delegation cancellation remain separate work.

## Root independent integration review — 2026-12-03

Root inspected the fixed-deadline ownership, current socket swap before TLS,
observer cleanup, cancellation/timeout error classification and shared DNS-slot
behavior. An independent read-only review found no confirmed P0–P2 defect before
the proxy follow-up; the twelve follow-up cases close the identified HTTP-proxy
and CONNECT coverage gap without changing transport production code.

Root independently reran the seven-module compatibility command above after the
follow-up froze: **340 passed in 21.31s**, no failures or skips. The test proxy
forwards actual HTTP bytes and TLS tunnel bytes to a separate loopback origin;
the origin credential and proxy credential assertions cover their respective
transport boundaries. Existing relative-timeout callers remain on `open_http`.

This checkpoint supplies the absolute-deadline HTTP primitive only. It does not
connect E1a's fixture owner to a provider, establish total-token upper bounds,
authenticate a durable Task ledger or qualify a production G execution adapter.
