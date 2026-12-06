# Linux fixed-test live qualification

This runbook describes the supported ways to collect real Linux evidence
for the fixed-test sandbox. The independent bubblewrap probe module is
[`tests/test_workflow_dag_fixed_test_linux.py`](../../../tests/test_workflow_dag_fixed_test_linux.py).
The operator wrapper is
[`tools/dev/linux_fixed_test_live_probe.py`](../../../tools/dev/linux_fixed_test_live_probe.py).
The original retained-controller suite is
[`tests/test_linux_sandbox_controller_live.py`](../../../tests/test_linux_sandbox_controller_live.py);
it has its own invocation below and is not selected by the bubblewrap wrapper.

The wrapper performs a bounded, read-only prerequisite check. It does not
create or remove cgroups, install Python or pytest, download bubblewrap, alter
systemd delegation, or decide that production execution is qualified. The
delegated parent cgroup must be opened by an administrator or service
supervisor and passed as an inherited directory FD. Supplying a path in place
of that FD is intentionally unsupported.

The wrapper's outer pytest process is also bounded. It removes host
`PYTEST_*` and Python injection variables, disables plugin autoload, and only
accepts selectors naming one of the fixed probes in
`tests/test_workflow_dag_fixed_test_linux.py`. Selectors cannot add pytest
options, change the test module, or run an arbitrary path. A report path must
be absolute, already reside directly in the owner-only evidence directory, and
is created once with `O_EXCL`, `O_NOFOLLOW` and owner-only file permissions.
Existing files, including hard links, are never truncated or overwritten.
The report parent FD is retained before the probe starts and used for the
final create, so renaming/replacing that parent path cannot redirect the report.
The delegated FD
is checked as a real cgroup v2 directory, with `cpu`, `memory`, and `pids`
present in both the available and enabled controller sets; `cgroup.kill` must
be writable. `cgroup.events` must contain exactly one `populated 0` entry.
These checks fail closed before the live pytest process starts.

## Required host recipe

Use a dedicated disposable Linux node and a private owner-only evidence
directory. The runtime used by `python3 -m pytest` must be the same runtime
registered for the node. It must contain pytest with plugin autoload disabled
by the fixed recipe. The node must provide:

- Linux with cgroup v2 and delegated `cpu`, `memory`, and `pids` controllers;
- an inherited directory FD for that delegated parent cgroup;
- an absolute executable `bubblewrap` path;
- loadable `libseccomp` (`libseccomp.so.2` on the Debian-family node);
- a portable Python installation whose prefix is outside the broad host roots;
- all ELF interpreter, library, and CPython extension files discoverable by
  `fleet_core.process.linux_runtime_inventory`;
- a dedicated source/evidence filesystem with no production data.

The independent probe uses `linux_launcher.py` and bubblewrap with user, PID,
network, and mount namespaces, `no-new-privs`, a seccomp filter and read-only
source. This older launcher mounts system library directories and binds private
host scratch paths; it does not establish the complete production controller's
exact runtime inventory or disk quota boundary.

`LinuxSandboxController` is a separate retained-controller path. It retains
exact runtime files and lexical aliases, rejects a broad `/usr` or `/lib`
bind, and invokes `linux_sandbox_keeper_exec.py` to create bounded writable
tmpfs mounts. It independently re-observes keeper procfs, mountinfo and cgroup
facts. Passing the wrapper's independent bubblewrap probes does not imply this
full path has passed.

## Commands

From the repository root, first run the prerequisite check. Replace `3` with
the FD supplied by the administrator or service supervisor:

```sh
python3 tools/dev/linux_fixed_test_live_probe.py check \
  --delegated-cgroup-fd 3 \
  --evidence-dir /var/lib/agent-fleet/linux-qualification-evidence
```

Only after the check succeeds, run the existing opt-in probes:

```sh
python3 tools/dev/linux_fixed_test_live_probe.py run \
  --delegated-cgroup-fd 3 \
  --evidence-dir /var/lib/agent-fleet/linux-qualification-evidence \
  --report /var/lib/agent-fleet/linux-qualification-evidence/wrapper-report.json
```

The wrapper passes the FD through to pytest and sets
`FLEET_LIVE_SANDBOX_TESTS=1`, `FLEET_BWRAP`, and
`FLEET_LINUX_QUALIFICATION_EVIDENCE`. A non-zero exit is retained as failure
evidence. A zero exit means that the selected independent probes passed; the
JSON report always keeps `qualified=false` and
`qualification_decision=external_review_required`.

Each invocation creates its own private `run-*` directory and outer
`pytest-results.xml`. A zero pytest exit alone is insufficient: the wrapper
requires the exact selected case set and rejects any skipped, failed, errored,
missing or unexpected case. `probe_scope` records `selected_subset` versus
`complete_fixed_probe_module`; only the latter with all five cases is complete
probe evidence. Intentional failing inner recipes remain expected evidence
inside their passing outer test. Report paths must be fresh on every run.

The optional `--select` argument may be repeated only with these fixed probe
names: `test_live_fixed_recipe_namespace_network_source_and_scratch_boundary`,
`test_live_failing_pytest_retains_failure_evidence`,
`test_live_cgroup_stop_owns_detached_descendant`, and
`test_live_fixed_recipe_stop_proves_empty_original_domain`. Omitting it runs
the complete fixed probe module. The selector and report checks are wrapper
input checks; they do not make a local host fixture equivalent to a Linux
qualification authority.

## What the probe proves

`test_live_fixed_recipe_namespace_network_source_and_scratch_boundary` checks
the fixed pytest recipe, user/mount/PID/network namespaces, capability and
seccomp status, `no-new-privs`, process limits, host/sibling/source/symlink and
network denial, and the bounded writable HOME/TMP roots.

`test_live_cgroup_stop_owns_detached_descendant` starts a detached child,
requires `confirm_closed()` to reject a populated domain, then stops the
retained cgroup and confirms closure. The cancel/timeout parametrized case
proves that a long-running fixed recipe is physically stopped and the original
cgroup closes before its result is collected.

The failing pytest case verifies that a real failed recipe produces bounded
JUnit evidence without being mistaken for a successful execution.

## Evidence still required before release

These probes are necessary but insufficient for the production gate. A release
review still needs authenticated source materialization, exact runtime and
mount inventory, disk quota ownership, NodeJournal first-claim and restart
recovery, terminal receipt and execution-witness publication, Hub/Node identity
binding, retained physical-stop lineage, provider-zero evidence, settlement,
capability release, and writer lease release. None of those authorities may be
inferred from a subprocess exit code, an HTTP acknowledgement, an empty usage
record, or a lease expiry.

The detached-descendant and timeout probes retain evidence that the original
Linux cgroup was stopped and observed closed for that probe instance. They are
physical-stop evidence inside the independent probe, not L3 production
qualification or release authority. The wrapper never upgrades either a
selector result or a JSON report into provider registration, execution,
settlement, or capability-release authority.

## 2026-12-06 isolated host preparation (not qualification)

Canonical infrastructure lookup identified `authorized-linux-node` as a Debian 12
network node, separate from the production Agent Fleet Hub on AWS Oregon.
Read-only inspection observed kernel `6.1.0-35-amd64`, cgroup v2 with
`cpu memory pids` available/enabled at the root, and `libseccomp.so.2`.
The system Python lacked pytest and bubblewrap was absent; those observations
are historical prerequisites, not the present status of the private runtime.

The task created only
`/var/tmp/agent-fleet-linux-qualification-20261206-06924dc2` on this host.
Its private Python 3.11 copy reports that directory's runtime as both prefix
and base prefix. Pytest 8.3.4 and bubblewrap 0.8.0 are installed only there;
downloaded packages were each below 10 MB. The fixed source archive identifies
commit `06924dc21fa7cc41959f83af255e49097696e7ba`, with SHA-256
`18a5e3fdbee83c350297363a460563341c62656d9b918eadfac85ce9263fa34d`.
Later source changes require their own recorded diff/hash and fresh run.
Preparation, a successful bubblewrap smoke command, and a transient unit's
exit are not live qualification. The retained stop API additionally requires
an in-flight original execute send, an explicit cancel/timeout, control-stream
EOF after that request, and original cgroup/keeper closure; caller-created or
copied evidence and ordinary socket failures cannot authenticate it.

## 2026-12-06 real independent probe result

The task ran the actual five-case module on that private Debian 12 runtime,
without kernel/controller monkeypatches. A transient systemd service with
`Delegate=yes` moved its driver to its own child, enabled `cpu memory pids`
only in its delegated subtree, and passed an open empty `probes` directory FD
to the wrapper. No production Agent Fleet service or database was changed.

| Attempt | Observed result | Meaning |
| --- | --- | --- |
| `attempt-1` | 5 failed, 0 skipped; `cgroup_claim_unconfirmed` | Original trampoline file had no `__main__` entry, so real `python -I file.py` exited without executing `claim_self` or readiness. |
| `attempt-2-diagnostic` | Original `claim_self` succeeded in the same delegated setup | Kernel delegation and private runtime were available. |
| `attempt-3` | 5 passed in 1.55 s, 0 skipped/errors/failures | After adding the trampoline entry, all independent namespace, failed-recipe, descendant, cancel and timeout probes passed. |

The original failure remains retained. The trampoline fix has a regression
using a real isolated subprocess, which first observed exit 0 instead of the
required rejection 126. Each probe's own JSON records original cgroup closure;
the driver observed `populated 0` and an empty `cgroup.procs` after the run.

Remote evidence root:
`/var/tmp/agent-fleet-linux-qualification-20261206-06924dc2/evidence`.
Local retained copy:
`<private-evidence-root>/linux-qualification-20261206-06924dc2/remote-evidence`.
The passing outer JUnit is
`attempt-3/run-hjr8z_tu/pytest-results.xml`, SHA-256
`4b212f3710ee68c8b17728049ae4c6e70a2d3ddb2e7c9bb8cfd91b7eadca2326`.
The source manifest and patch for attempt 3 record the changes on top of
`06924dc21fa7cc41959f83af255e49097696e7ba`. The Python executable SHA-256 is
`9bee109da0dce17a7c9eeaca9f420cc6770a9fe143b9382d73bd22fe59b21a5f`;
the extracted bubblewrap executable SHA-256 is
`85580dd52ed366ece8844e90fa75ac7c4de8802963071344e123221fb9f6f11e`.
The wrapper continues to report `qualified=false`,
`execution_authorized=false` and `external_review_required`.

## Original retained-controller suite

The second suite exercises `LinuxSandboxController` and its namespace keeper
without substituting a controller, kernel observation or subprocess result.
It requires the same inherited delegated FD and owner-only evidence root:

```sh
FLEET_LIVE_SANDBOX_TESTS=1 \
FLEET_DELEGATED_CGROUP_FD=3 \
FLEET_LINUX_QUALIFICATION_EVIDENCE=/var/lib/agent-fleet/retained-evidence \
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
python3 -m pytest -q --tb=short \
  tests/test_linux_sandbox_controller_live.py \
  --junitxml=/var/lib/agent-fleet/retained-evidence/pytest-results.xml
```

Use a fresh evidence directory for each run and explicitly inherit FD 3 from
the supervisor. Four outer cases cover:

1. Fixed pytest success after original acquire and observation, no visible
   host `/proc`, denied host/source access, denied network sockets, a functional
   exact `/dev/null`, and observed 4 MiB HOME/TMP tmpfs quotas.
2. A deliberately failing fixed recipe with a real failure in bounded JUnit.
3. Explicit cancel while the fixed recipe and its detached descendant occupy
   the original cgroup, followed by stopped evidence and closure.
4. Host deadline expiry followed by explicit timeout stop, with the same
   retained original domain and evidence checks.

The stopped cases call `request_stop(reason)` only after a marker proves the
fixed recipe entered the namespace. They require original control-stream EOF,
`confirm_stopped_execution()`, identity equality with `confirm_closed()`,
rejection of copied evidence and eventual release. They do not treat an
ordinary protocol error, no-start or post-result observation race as an
authenticated stop. Source content is fixed and synthetic; this suite does
not exercise authenticated Hub source delivery or grant production authority.

### Retained-controller findings and fixes

The real runs exposed implementation gaps beyond fixture coverage. Each
failure was retained and followed by a focused regression and fresh run:

- The cgroup trampoline lacked its script entry point. Direct isolated Python
  invocation now executes the claim/readiness protocol.
- Cgroup inherited-FD limits did not accommodate the bounded exact runtime
  inventory. The limit now covers 128 runtime objects plus control, source,
  scratch and the single null device; excess, duplicated and ancestor
  descriptors remain rejected.
- An inherited descriptor still referenced the parent namespace's vfsmount.
  Kernel `MS_BIND` returned `EINVAL`. The keeper now walks the original
  descriptor's canonical path from its new namespace root using `O_NOFOLLOW`
  at every component, compares the exact original object/version and binds
  only that new handle. Replacements, symlink parents and deleted paths fail.
- Linux 6.1 exposes two unreachable IPv6 null-route sentinels even with `lo`
  down. Only their exact zero-address, no-gateway, `NONEXTHOP|REJECT` shape is
  accepted. Forwardable routes or other interfaces remain rejected.
- Pytest's fixed default FD capture requires `/dev/null`. A single retained
  character device with major/minor `1:3` is now bound read-only with
  `nosuid/noexec`, explicitly observed in the exact mount inventory and
  checked again before closure. No host `/dev` directory is mounted.
- Helper failures retain bounded operation/errno information and a bounded
  stderr tail when pytest cannot produce JUnit. Such diagnostics never turn
  an error into execution or closure authority.

Attempt 14 completed the original acquire → execute → post-observation →
stop → closure → release chain with one passing inner pytest and JUnit SHA-256
`de6f814e2d85342ee18c79bc9b1e36170f126295c7189458735a801473489c84`.
Attempts 15 and 16 completed all four retained-suite cases with no skips:
4 passed in 29.80 s and 4 passed in 27.86 s respectively. Attempt 16's outer
JUnit SHA-256 is
`585c86a8e0db5bd233c31cc617ef1f4243b1cf4e9b4ae3f403ff3fe3bd94e1d0`.
Attempt 17 additionally started a detached descendant in both stopped cases
and observed at least four processes in the original cgroup before requesting
stop. It passed all four cases in 28.98 s with zero skips, failures or errors;
its outer JUnit SHA-256 is
`9e45abfe67007356991990688c66e9b97cf7eb234b613769c1d0576fd397f135`.
The final retained copy is under the local evidence root's
`final-live-evidence/evidence/attempt-17-retained-suite`; `attempt-17-source.json`
and `attempt-17-overlay.tar.gz` pin all changed source bytes, including the new
live test module. Every retained-suite JSON records `closure=confirmed` and
`released=true`, while the driver records an empty original probes subtree.
These are isolated controller qualification inputs, not an assertion that the
full Hub/Node production release chain is enabled.
