# Browser and Static Release Preflight Reverification

> 2026-12-05 · O5b local browser/release evidence refresh. This checkpoint
> does not enable notification gates, contact a push provider, or authorize a
> production release.

## Scope

Re-run the existing browser and static release boundary tests together on the
current feature branch. The selection covers:

- the public frontend verifier's exact versioned bytes and manifest checks;
- the notification service worker's actual unversioned registration URL;
- JavaScript MIME, `nosniff`, cache and redirect/fallback rejection;
- notification workbench shell integration through the original Hub composition;
- 1440px/390px browser behavior, identity fencing, lost-response recovery and
  no-business-POST behavior;
- static release layout, asset allowlist, credential redlines and packaging
  contracts.

## Exact verification

The host used the already installed Playwright module; no browser or package
was downloaded:

```sh
FLEET_PLAYWRIGHT_MODULE=/opt/homebrew/lib/node_modules/@playwright/mcp/node_modules/playwright \
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_verify_frontend_release.py \
  tests/test_release_layout.py \
  tests/test_notification_workbench_integration.py \
  tests/test_workbench_notifications_frontend.py \
  tests/test_workbench_notifications_ui.py \
  -q -p no:cacheprovider --tb=short
```

Fresh result: **70 passed, 2 subtests passed in 30.28s**.

The same run exercises deliberate HTTP failures for stale bytes, stale entry,
wrong version, missing assets, SPA fallback, incorrect worker MIME, cache
headers and missing `nosniff`; each is rejected by the verifier. The shell
integration uses isolated local Flask/SQLite compositions and fake browser
ports. It does not create a device subscription, send a push, call a provider,
or perform a business mutation from a notification click.

## Evidence boundary

This is L1/L2 local evidence for the static release and browser shell. It does
not prove a real PushSubscription, service-worker delivery on a phone OS,
provider acceptance, external origin behavior, production deployment,
rollback, or any Q/W/N/R/C/D/G/S execution gate. Notification gates remain
strictly disabled by default. The temporary browser output is diagnostic; the
test fixtures and this record are the reproducible artifacts.
