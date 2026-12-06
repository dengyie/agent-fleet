"""Application assembly for the hub Flask process."""

import time
from typing import Any

from flask import Flask

from hub.config import FleetConfig

#: Raw rows are a bounded, expiring extra (the redacted stream is the durable
#: transcript).  Under disk pressure the transcript retention worker expires
#: the stale raw backlog early instead of letting the SQLite file grow until
#: the volume fills.  Redacted rows are never touched by this valve.
DISK_PRESSURE_FREE_BYTES = 4 * 1024 ** 3
DISK_PRESSURE_REUSABLE_BYTES = 512 * 1024 ** 2
DISK_PRESSURE_WARN_FREE_BYTES = 6 * 1024 ** 3
DISK_PRESSURE_KEEP_DAYS = 2
PURGE_BATCHES_PER_CYCLE = 200


def _platform_retention(config, platform_repository, session_search=None):
    """Bounded platform-table retention, run hourly by the lease reconciler.

    Also prunes ``redacted_events``, transcript ``audit`` and
    ``policy_signals`` in the transcript DB when session/adoption repositories
    are enabled (they live in their own SQLite file), the session search index
    when search is enabled, and finished tasks plus task audit in the task DB.
    History horizons follow ``config.history_retention_days``.
    """
    platform_db = config.platform_db if platform_repository is not None else None
    transcript_db = None
    if (getattr(config, "session_repositories_enabled", False)
            or getattr(config, "adoption_repositories_enabled", False)):
        transcript_db = getattr(config, "session_transcript_root", None)
    task_db = getattr(config, "task_db", None) if getattr(config, "tasks_enabled", False) else None
    if platform_db is None and transcript_db is None and task_db is None and session_search is None:
        return None
    from hub.infrastructure.platform_retention import PlatformRetention, RetentionPolicy
    policy = RetentionPolicy.with_history_days(
        float(getattr(config, "history_retention_days", 90.0)))
    return PlatformRetention(platform_db, policy, transcript_db=transcript_db,
                             task_db=task_db, session_search=session_search)


def create_app(
    config: FleetConfig,
    *,
    repositories: dict[str, Any] | None = None,
    publisher: Any | None = None,
) -> Flask:
    """Assemble a hub app from explicit configuration and optional adapters.

    Thin orchestrator over :mod:`hub.composition`: stores and services are
    built first (each step raises on a misconfigured enabled gate), then the
    Flask app is configured, the ``fleet`` extension is published and the
    HTTP surface is registered.  The step order is the historical order.
    """
    from hub.composition.app_config import configure_app, init_task_store
    from hub.composition.control_plane import build_control_plane
    from hub.composition.core import build_core
    from hub.composition.extensions import register_fleet_extension
    from hub.composition.platform import build_platform
    from hub.composition.routes import register_http
    from hub.composition.sessions import build_sessions
    from hub.composition.workflows import assert_workflow_visibility, wire_workflows
    from hub.composition.runtime_input import prepare_runtime_input, wire_runtime_input
    from hub.composition.review_comments import prepare_review_comments, wire_review_comments
    from hub.composition.collaboration import validate_collaboration_config, wire_collaboration
    from hub.composition.engine_health import wire_engine_health
    from hub.composition.notifications import prepare_notifications, wire_notifications

    notification_transport = prepare_notifications(config)
    qualification_enabled = config.platform_workflow_fixed_test_qualification_enabled
    if type(qualification_enabled) is not bool:
        raise ValueError('invalid fixed-test qualification gate')
    if qualification_enabled and not (
            config.platform_enabled is True and config.platform_workflows_enabled is True):
        raise ValueError('fixed-test qualification requires original platform and workflow stores')
    validate_collaboration_config(config)
    if (repositories or {}).get('collaboration_presets') and config.platform_collaboration_enabled is not True:
        raise ValueError('collaboration presets require collaboration gate')
    health_gates = tuple(getattr(config, f'platform_engine_health_{name}_enabled', False)
        for name in ('reporting', 'migration', 'routing', 'explain'))
    if any(type(value) is not bool for value in health_gates):
        raise ValueError('invalid engine health gate')
    if any(health_gates) and not (config.platform_enabled is True
            and config.platform_workflows_enabled is True and config.platform_capability_routing_enabled is True):
        raise ValueError('engine health requires original platform, workflow and capability stores')
    runtime_input_repository = prepare_runtime_input(config)
    review_comment_repository = prepare_review_comments(config)

    if ((config.platform_workflows_enabled and not config.platform_enabled)
            or (config.platform_workflow_dispatch_enabled and not config.platform_workflows_enabled)):
        raise ValueError("workflow gate dependencies")
    if config.platform_artifact_transfer_enabled and not (config.platform_enabled and config.platform_workflows_enabled):
        raise ValueError("artifact transfer gate dependencies")
    if config.platform_capability_routing_enabled and not config.platform_workflows_enabled:
        raise ValueError("capability routing gate dependencies")
    if ((getattr(config, 'workbench_muse_enabled', False)
         or getattr(config, 'workbench_muse_migrations_enabled', False))
            and not config.platform_enabled):
        raise ValueError('workbench Muse requires platform source')
    assert_workflow_visibility(
        config.platform_db or config.root / "var" / "platform" / "platform.db",
        enabled=config.platform_workflows_enabled,
    )

    repositories = repositories or {}
    platform = build_platform(config, repositories)
    sessions = build_sessions(config, repositories)
    core = build_core(config, repositories, publisher, sessions, platform)
    control = build_control_plane(config, repositories, core, sessions)

    app = Flask(__name__, template_folder=None, static_folder=None)
    configure_app(app, config, platform, sessions, control)
    init_task_store(app, core.task_repository)
    register_fleet_extension(
        app, config, repositories, core, platform, sessions, control,
        retention=_platform_retention(config, platform.platform_repository,
                                      sessions.session_search_service),
    )
    if config.platform_workflows_enabled:
        workflow_dependencies = dict(repositories)
        workflow_dependencies["task_repository"] = core.task_repository
        workflow_dependencies = wire_workflows(app, config, workflow_dependencies)
        wire_collaboration(app, config, workflow_dependencies)
        wire_engine_health(app, config, workflow_dependencies)
    from hub.composition.prompt_queue import wire_prompt_queue
    wire_prompt_queue(app, config)
    from hub.composition.task_recovery import wire_task_recovery
    wire_task_recovery(app, config)
    from hub.composition.workbench_inbox import wire_workbench_inbox
    wire_workbench_inbox(app, config)
    wire_notifications(app, config, transport=notification_transport)
    from hub.composition.workbench_receipts import wire_workbench_receipts
    wire_workbench_receipts(app, config)
    wire_runtime_input(app, config, runtime_input_repository)
    wire_review_comments(app, config, review_comment_repository)
    register_http(app, config, platform, sessions, control)
    from hub.composition.assistant_management import wire_assistant_management
    wire_assistant_management(app, config, platform, sessions, core, control)
    return app


def start_background_jobs(
    app,
    *,
    reconcile_interval_s=60,
    lease_reconciler_interval_s=60,
    transcript_retention_interval_s=300,
    browser_session_reconciliation_interval_s=60,
    browser_capture_staging_cleanup_interval_s=300,
    browser_capture_retention_interval_s=300,
):
    """Start the backend lifecycle daemons for the real hub process.

    Pulls the app-bound ``ReconciliationService`` from the fleet extension, runs
    one synchronous stale-observation sweep (preserving the legacy boot
    ``collect_all`` behavior), then starts the ingest-reconciler and
    lease-reconciler daemons with injected callbacks. Returns
    ``{"reconciliation": stop, "lease_reconciler": stop}`` so callers can stop
    them. Entrypoint-only: ``create_app`` itself spawns no threads.
    """
    from hub.application.reconciliation_service import (
        start_lease_reconciler,
        start_reconciliation,
        start_transcript_retention,
        start_browser_session_reconciliation,
        start_browser_capture_staging_cleanup,
        start_browser_capture_retention,
    )

    fleet = app.extensions.get("fleet", {})
    service = fleet.get("services", {}).get("reconciliation")
    if service is None:
        raise RuntimeError("reconciliation service not wired in fleet extensions")

    try:
        service.reconcile_observation()
    except Exception as exc:
        from hub.diagnostics import log_failure
        log_failure(app.logger, "initial_observation_reconciliation_failed", exc)

    lease_tick = service.reconcile_leases
    notification_worker = fleet.get('services', {}).get('notification_worker')
    if notification_worker is not None:
        def lease_tick():
            # Run leases first on the existing daemon. One delivery adds at
            # most one transport deadline plus bounded local reads/writes;
            # the next configured interval starts after this callback ends.
            result = service.reconcile_leases()
            try:
                notification_worker.tick(limit=1)
            except Exception:
                # Do not attach an opaque provider/storage exception to the
                # existing reconciliation diagnostic or change lease results.
                app.logger.warning('notification_tick_unavailable')
            return result

    stops = {
        "reconciliation": start_reconciliation(
            service.reconcile_observation, interval_s=reconcile_interval_s),
        "lease_reconciler": start_lease_reconciler(
            lease_tick, interval_s=lease_reconciler_interval_s),
    }
    fleet_config = fleet.get("config")
    transcript_enabled = bool(
        getattr(fleet_config, "session_repositories_enabled", False)
        or getattr(fleet_config, "adoption_repositories_enabled", False)
    )
    transcript_repo = (
        fleet.get("repositories", {}).get("transcript")
        if transcript_enabled else None
    )
    if transcript_repo is not None:
        from datetime import datetime, timedelta, timezone

        #: Throttle the standing-low-disk warning to once per hour.
        _last_pressure_log = [0.0]

        def purge_expired_transcript_batch():
            from hub.infrastructure.transcript_repository import (
                MAX_RAW_PURGE_BATCH_SIZE)

            now_dt = datetime.now(timezone.utc)
            now = now_dt.isoformat().replace("+00:00", "Z")
            try:
                metrics = transcript_repo.storage_metrics()
            except Exception:
                metrics = {}
            free = metrics.get("free_bytes")
            reusable = metrics.get("reusable_bytes")
            pressured = (
                (free is not None and free < DISK_PRESSURE_FREE_BYTES)
                or (reusable is not None
                    and reusable < DISK_PRESSURE_REUSABLE_BYTES)
            )
            horizon_dt = now_dt
            if pressured:
                horizon_dt = now_dt + timedelta(
                    days=max(0, transcript_repo.raw_retention_days
                             - DISK_PRESSURE_KEEP_DAYS))
            horizon = horizon_dt.isoformat().replace("+00:00", "Z")
            removed = 0
            # Only new, proven node-backed payloads participate. The signing
            # channel must be available before replacing any Hub payload.
            if getattr(fleet_config, 'supervisor_enabled', False):
                supervisor = fleet.get('services', {}).get('supervisor')
                if supervisor is not None and supervisor.public_key() is not None:
                    evict = getattr(transcript_repo, 'evict_native_payloads', None)
                    if evict is not None:
                        for _ in range(10):
                            if evict() < 200:
                                break
            # 2026-12-04 四十轮: locked 错误按指数退避重试(0.5/1/2s, 共3次额外机会)。
            # 此前一条 database is locked 打断整轮 purge(观测连续数日), 存量过期
            # 行永远清不掉; 业务写入高峰期 5s busy_timeout 不够, 重试窗口内多半能拿到锁。
            import sqlite3 as _sqlite3
            import time as _time

            def _purge_once():
                return transcript_repo.purge_expired_raw(
                    now=horizon, limit=MAX_RAW_PURGE_BATCH_SIZE)

            try:
                for _ in range(PURGE_BATCHES_PER_CYCLE):
                    for attempt in range(4):
                        try:
                            batch = _purge_once()
                            break
                        except Exception as exc:
                            locked = isinstance(getattr(exc, "__cause__", None),
                                                _sqlite3.OperationalError) and (
                                    "locked" in str(getattr(exc, "__cause__")).lower())
                            if not locked or attempt == 3:
                                raise
                            _time.sleep(0.5 * (2 ** attempt))
                    removed += len(batch)
                    if len(batch) < MAX_RAW_PURGE_BATCH_SIZE:
                        break
            except Exception as exc:
                logger = getattr(app, "logger", None)
                if logger is not None:
                    logger.warning(
                        "transcript_retention_probe cause=%r",
                        getattr(exc, "__cause__", None))
                raise
            logger = getattr(app, "logger", None)
            if logger is None:
                return removed
            free_mib = None if free is None else free // (1024 * 1024)
            reusable_mib = (None if reusable is None
                            else reusable // (1024 * 1024))
            if removed:
                logger.info(
                    "transcript_retention_raw_purged removed=%d pressure=%s"
                    " free_mib=%s reusable_mib=%s",
                    removed, pressured, free_mib, reusable_mib)
            elif (free is not None
                  and free < DISK_PRESSURE_WARN_FREE_BYTES):
                now_mono = time.monotonic()
                if now_mono - _last_pressure_log[0] >= 3600:
                    _last_pressure_log[0] = now_mono
                    logger.warning(
                        "transcript_disk_low free_mib=%s reusable_mib=%s"
                        " db_bytes=%s raw_retention_days=%s",
                        free_mib, reusable_mib, metrics.get("db_bytes"),
                        transcript_repo.raw_retention_days)
            return removed

        stops["transcript_retention"] = start_transcript_retention(
            purge_expired_transcript_batch,
            interval_s=transcript_retention_interval_s,
        )
    browser_reconciliation_enabled = bool(
        getattr(fleet_config, "platform_browser_enabled", False)
        and getattr(fleet_config, "platform_remote_execution_enabled", False)
        and getattr(fleet_config, "platform_require_command_signature", False)
    )
    browser_repo = fleet.get("repositories", {}).get("browser")
    if browser_reconciliation_enabled and browser_repo is not None:
        stops["browser_session_reconciliation"] = start_browser_session_reconciliation(
            browser_repo.reconcile_stale_sessions,
            interval_s=browser_session_reconciliation_interval_s,
        )
    artifact_store = fleet.get("services", {}).get("platform_artifacts")
    if browser_reconciliation_enabled and artifact_store is not None:
        stops["browser_capture_staging_cleanup"] = start_browser_capture_staging_cleanup(
            artifact_store.cleanup_staging,
            interval_s=browser_capture_staging_cleanup_interval_s,
        )
    capture_gc = fleet.get("repositories", {}).get("browser_capture_gc")
    if browser_reconciliation_enabled and capture_gc is not None:
        stops["browser_capture_retention"] = start_browser_capture_retention(
            capture_gc.cleanup_expired,
            interval_s=browser_capture_retention_interval_s,
        )
    muse_service = fleet.get("services", {}).get("muse")
    # Lazy persistence; only imported, explicitly opted-in accounts are
    # polled. A blank installation makes no outbound Muse requests.
    if muse_service is not None and muse_service.repository.path.exists():
        muse_service.start()
        stops["muse_approvals"] = muse_service.stop_event
    platform_monitoring = fleet.get("services", {}).get("platform_monitoring")
    if platform_monitoring is not None:
        stops["platform_monitoring"] = platform_monitoring.start()
    http_probe_monitoring = fleet.get("services", {}).get("http_probe_monitoring")
    if http_probe_monitoring is not None:
        stops["http_probe_monitoring"] = http_probe_monitoring.start()
    platform_schedules = fleet.get("services", {}).get("platform_schedules")
    if platform_schedules is not None:
        stops["platform_schedules"] = platform_schedules.start()
    if fleet.get("services", {}).get("platform_run_scheduler") is not None:
        stops["platform_run_scheduler"] = start_platform_run_scheduler(app)
    elif fleet.get("services", {}).get("platform_worker") is not None and app.config.get("DEV_OPERATOR"):
        stops["platform_worker"] = start_platform_worker(app)
    if fleet.get("services", {}).get("workflow_coordinator") is not None:
        stops["workflow_coordinator"] = start_platform_workflow_coordinator(app)
    queue_dispatcher = fleet.get("services", {}).get("prompt_queue_dispatcher")
    if queue_dispatcher is not None:
        from hub.application.prompt_queue_dispatcher import start_prompt_queue_dispatcher
        stops["prompt_queue"] = start_prompt_queue_dispatcher(queue_dispatcher,
            interval_s=fleet_config.prompt_queue_interval_s)
    from hub.composition.task_recovery import (
        start_task_recovery,
    )
    task_recovery_stop = start_task_recovery(app, fleet_config)
    if task_recovery_stop is not None:
        stops['task_cancel_recovery'] = task_recovery_stop
    return stops


def start_platform_worker(app, *, owner_id: str | None = None, interval_s: float | None = None, stop_event=None):
    """Explicitly start the local platform Run worker.

    The worker is deliberately separate from legacy reconciliation jobs and is
    never started by ``create_app``. A single-owner deployment supplies
    ``owner_id``; multi-owner deployments use ``start_platform_run_scheduler``.
    """
    import threading

    fleet = app.extensions.get("fleet", {})
    worker = fleet.get("services", {}).get("platform_worker")
    if worker is None:
        raise RuntimeError("platform worker is disabled")
    owner = owner_id or app.config.get("DEV_OPERATOR")
    if not owner:
        raise RuntimeError("platform worker requires owner_id")
    stop = stop_event or threading.Event()
    delay = float(interval_s if interval_s is not None else app.config.get("PLATFORM_WORKER_INTERVAL_S", 1.0))
    delay = max(0.1, min(60.0, delay))

    def loop():
        while not stop.is_set():
            try:
                worker.run_once(owner)
            except Exception as exc:
                from hub.diagnostics import log_failure
                log_failure(app.logger, 'platform_worker_tick_failed', exc,
                            worker_id=worker.worker_id)
            bridge = fleet.get("services", {}).get("legacy_task_bridge")
            if bridge is not None:
                try:
                    bridge.process_once(owner)
                except Exception as exc:
                    from hub.diagnostics import log_failure
                    log_failure(app.logger, 'platform_legacy_bridge_failed', exc,
                                worker_id=worker.worker_id)
            stop.wait(delay)

    thread = threading.Thread(target=loop, name="platform-run-worker", daemon=True)
    thread.start()

    def shutdown():
        stop.set()
        thread.join(timeout=max(1.0, delay * 2))

    return shutdown


def start_platform_run_scheduler(app, *, interval_s: float | None = None, stop_event=None):
    """Explicitly start the durable multi-owner Run scheduler."""
    fleet = app.extensions.get("fleet", {})
    scheduler = fleet.get("services", {}).get("platform_run_scheduler")
    if scheduler is None:
        raise RuntimeError("platform worker scheduler is disabled")
    if interval_s is not None:
        scheduler.interval_s = max(0.1, min(60.0, float(interval_s)))
    return scheduler.start(stop_event=stop_event)


def start_platform_workflow_coordinator(app):
    """Start only a coordinator already registered in the application assembly."""
    from hub.platform.assistant_worker import start_workflow_coordinator

    coordinator = app.extensions.get("fleet", {}).get("services", {}).get("workflow_coordinator")
    if coordinator is None:
        raise RuntimeError("workflow coordinator is disabled")
    return start_workflow_coordinator(coordinator, logger=app.logger)
