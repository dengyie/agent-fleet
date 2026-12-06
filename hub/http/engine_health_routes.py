"""Bounded node facts and operator-only registered health explanations."""
from __future__ import annotations

import functools
import sqlite3
from dataclasses import asdict
from datetime import datetime, timezone

from flask import Blueprint, current_app, g, jsonify, request

from fleet_core.engine_health import EngineHealthError, parse_engine_account_health
from hub.auth import require_operator, require_platform_node
from hub.domain.capability import (
    CapabilityError,
    CapabilityStoreError,
    digest,
    identifier,
)
from hub.domain.workflow_errors import WorkflowValidationError
from hub.domain.workflow_json import decode_snapshot
from hub.http.errors import ApplicationError, error_response
from hub.infrastructure.engine_health_schema import EngineHealthStoreError

bp = Blueprint('platform_engine_health', __name__, url_prefix='/api/platform/v1')
_MAX_REPORT = 4096
_MACHINE_HEADERS = ('X-Agent-Fleet-Token', 'X-Runner-Credential', 'X-Supervisor-Credential',
    'X-Platform-Node-Credential', 'Authorization')
_CONFLICTS = frozenset({'credential_revoked', 'node_unregistered', 'engine_health_boot_retired',
    'engine_health_report_regressed', 'engine_health_report_conflict', 'engine_health_receipt_regressed'})


@bp.before_request
def boundary():
    report = request.endpoint == 'platform_engine_health.report'
    gate = 'REPORTING' if report else 'EXPLAIN'
    if current_app.config.get(f'PLATFORM_ENGINE_HEALTH_{gate}_ENABLED') is not True:
        return error_response(ApplicationError('not_found', '', 404))
    if not report and any(header in request.headers for header in _MACHINE_HEADERS):
        return error_response(ApplicationError('unauthorized', 'operator identity required', 401))
    return None


@bp.after_request
def private_response(response):
    response.headers['Cache-Control'] = 'no-store'
    return response


def _invoke(view):
    @functools.wraps(view)
    def wrapper(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except ApplicationError as exc:
            return error_response(exc)
        except (EngineHealthError, CapabilityError, WorkflowValidationError) as exc:
            return error_response(ApplicationError(exc.code, '', 400))
        except (EngineHealthStoreError, CapabilityStoreError) as exc:
            status = 409 if exc.code in _CONFLICTS else 503
            if exc.code == 'engine_health_registration_missing':
                status = 404
            return error_response(ApplicationError(exc.code, '', status))
        except (sqlite3.Error, OSError):
            return error_response(ApplicationError('engine_health_unavailable', '', 503))
    return wrapper


@bp.post('/nodes/engine-health')
@require_platform_node
@_invoke
def report():
    if request.args:
        raise ApplicationError('invalid_engine_health_query', '', 400)
    if not request.is_json:
        raise ApplicationError('invalid_json', '', 400)
    if request.content_length is not None and request.content_length > _MAX_REPORT:
        raise ApplicationError('engine_health_report_limit', '', 413)
    raw = request.stream.read(_MAX_REPORT + 1)
    if len(raw) > _MAX_REPORT:
        raise ApplicationError('engine_health_report_limit', '', 413)
    health = parse_engine_account_health(decode_snapshot(raw, max_bytes=_MAX_REPORT))
    fleet = current_app.extensions.get('fleet', {})
    repository = fleet.get('repositories', {}).get('engine_health')
    clock = fleet.get('engine_health_clock')
    if repository is None or not callable(clock):
        raise ApplicationError('engine_health_unavailable', '', 503)
    saved = repository.record(g.platform_node_owner, g.platform_node_id, health,
        credential_fingerprint=g.platform_node_credential_fingerprint, now=clock())
    observation = saved.observation
    return jsonify({'ok': True, 'report': {'node_id': g.platform_node_id, 'family': health.family,
        'account_ref': health.account_ref, 'revision': observation.revision,
        'received_at': datetime.fromtimestamp(observation.received_s, timezone.utc).isoformat().replace('+00:00', 'Z')}})  # noqa: UP017


@bp.get('/engine-health/explain')
@require_operator
@_invoke
def explain():
    required = {'workspace_id', 'definition_digest', 'step_key'}
    if (set(request.args) != required or any(len(request.args.getlist(key)) != 1 for key in required)
            or request.content_length not in (None, 0)):
        raise ApplicationError('invalid_engine_health_query', '', 400)
    workspace, definition, step = (request.args[key] for key in ('workspace_id', 'definition_digest', 'step_key'))
    identifier(workspace)
    digest(definition)
    identifier(step)
    service = current_app.extensions.get('fleet', {}).get('services', {}).get('engine_health_explain')
    if service is None:
        raise ApplicationError('engine_health_unavailable', '', 503)
    explanation = service.explain(g.operator, workspace, definition, step).health
    return jsonify({'ok': True, 'explanation': {'selected': None if explanation.selected is None else asdict(explanation.selected),
        'proposals': [asdict(item) for item in explanation.proposals],
        'exclusions': [asdict(item) for item in explanation.exclusions]}})
