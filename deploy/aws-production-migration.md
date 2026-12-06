# AWS production migration

Agent Fleet's production Hub moved from Hong Kong to the existing Oregon host on
2026-11-29. The public hostname is unchanged. Application code, persistent data,
signing material, account sessions and client identities were preserved.

## Current ownership

- `agent-fleet.service` owns the `agent-fleet-runtime` container. Its canonical
  launcher starts one Hub and one guardian. Do not start another Hub against a
  copy of these databases.
- The existing runtime image is reused; the messaging gateway on the former host
  remains an independent service. Do not start that gateway again on AWS.
- Runtime paths retain their original absolute locations, including the Hub,
  Hermes context, Pi runtime and workspaces. Resolve those paths from the private
  deployment configuration and operational runbook.
- The Hub publishes only `127.0.0.1:8790`. Nginx listens on loopback and mesh port
  `18090`; the dedicated Cloudflare Tunnel forwards the public hostname there.
  Existing services on ports 80 and 443 are unaffected.
- Execution Nodes use the dedicated AWS mesh TLS ingress on port `18790`. The
  two Linux Node configurations now select the AWS address and trust its
  certificate; their credentials, signing key, journals and workspaces stay
  unchanged. Keep the former mesh endpoint forwarding during transition so an
  old client configuration cannot reach the stopped Hub.
- `cloudflared-agent-fleet.service` owns the dedicated connector, using HTTP/2,
  IPv4 and a root-readable token file. Runtime and connector units are enabled
  for boot and restart on failure.

## Deployments

The [existing deployment transaction](auto-deploy.md) remains authoritative.
GitHub's `production` environment now targets the AWS host and pins the host key
read through an existing trusted connection. The dedicated CI key still has a
forced receiver command and cannot open an arbitrary shell.

The installed receiver is outside application releases. Its configuration selects
`agent-fleet-runtime`, the original launcher and the persistent databases. Verify
the installed receiver separately when changing receiver source. Before the first
deployment on a new host, run restricted `check` with an artifact from a successful
production workflow; then follow a real main deployment through its receipt and
public resource verification.

An old success record can refer to a backup directory on the former host. It is
not proof that the same backup exists on AWS. The first actual AWS deployment
creates its own local rollback snapshot; verify that directory before relying on
it. Preserve the former host's backups until the replacement recovery path has
been independently checked.

## Cutover and data verification

The migration used a seed copy, a source deployment lock and maintenance barrier,
an idle recheck, a precise Hub/guardian stop, and a final synchronization before
activating AWS. File content hashes, sizes, owners, modes and symlinks matched the
frozen source. Enabled core SQLite databases passed integrity and foreign-key
checks, and table counts matched.

Two historical boundaries are recorded explicitly: the root `cache.db` already
failed SQLite reads on the source and was preserved unchanged; the extensionless
transcript database matched byte-for-byte, but its expensive deep/quick scans were
stopped because they competed with production I/O. Neither is recorded as a
passing whole-history integrity check. Diagnose historical corruption on a copy;
do not remove history or run another unbounded scan on the serving database.

Accept the migration using the original login cookie, baseline session IDs,
Mac/Windows history and event reads, fresh node heartbeats, assistant catalogs,
SSE, tool details and desktop/mobile pages. Independently compare public assets
with the exact successful workflow's frontend artifact. Account probes do not
prove external model or Google OAuth behavior; do not initiate OAuth during
deployment or replay an uncertain task for a green result.

## Former host and recovery

Hong Kong retains a frozen recovery tree and forwards old DNS traffic to AWS.
Its application maintenance marker prevents the old guardian from restarting.
The old CI and temporary transfer authorizations were retired after the first
AWS production deployment passed acceptance, while
other SSH identities and the independent messaging gateway remain intact.

**Once AWS has accepted writes, the frozen Hong Kong databases are stale.** A
rollback must transfer current ownership and data together:

1. Block new work on AWS and verify active runs, tasks and remote receipts before
   stopping its sole Hub/guardian. Preserve a recovery snapshot first.
2. Synchronize the current AWS data and sidecars back under a maintenance barrier;
   verify hashes, database integrity and compatible code/configuration.
3. Start and verify exactly one replacement Hub, including account/readiness and
   original session access, before changing routing.
4. Restore DNS and Nginx only after those checks pass. Keep the former owner
   stopped; never activate both copies.

Private evidence holds the before/after DNS, configuration, image and home
archives, file manifests, database comparisons, deployment receipts and browser
results. Credentials, cookies, private recovery archives and private evidence do
not belong in the repository. Revoke the exact temporary read-only transfer key
after acceptance; preserve current production data and required rollback copies.
