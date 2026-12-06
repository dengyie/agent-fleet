"""The notification module worker is the same bounded static release asset."""
from pathlib import Path

from hub.bootstrap import create_app
from hub.config import FleetConfig

ROOT = Path(__file__).resolve().parents[1]
WORKER = '/workbench-notification-sw.js'


def test_worker_exact_module_bytes_type_and_cache_without_api_authority(tmp_path):
    app = create_app(FleetConfig.from_root(tmp_path, frontend_dir=ROOT / 'frontend'))
    response = app.test_client().get(WORKER)
    assert response.status_code == 200
    assert response.data == (ROOT / 'frontend/workbench-notification-sw.js').read_bytes()
    assert response.mimetype in {'text/javascript', 'application/javascript'}
    assert response.headers['Cache-Control'] == 'no-cache'
    assert response.headers['X-Content-Type-Options'] == 'nosniff'
    assert 'Service-Worker-Allowed' not in response.headers
    assert 'notifications' not in app.extensions['fleet']['services']


def test_worker_is_not_an_api_only_spa_fallback_or_symlink_escape(tmp_path):
    disabled = create_app(FleetConfig.from_root(tmp_path / 'disabled', serve_frontend=False))
    assert disabled.test_client().get(WORKER).status_code == 404
    release = tmp_path / 'release'
    release.mkdir()
    (release / 'index.html').write_text('SPA must not be served as worker', encoding='utf-8')
    app = create_app(FleetConfig.from_root(tmp_path / 'state', frontend_dir=release))
    assert app.test_client().get(WORKER).status_code == 404
    outside = tmp_path / 'outside.js'
    outside.write_text('private fixture', encoding='utf-8')
    (release / WORKER[1:]).symlink_to(outside)
    assert app.test_client().get(WORKER).status_code == 404


def test_nginx_worker_has_exact_404_module_and_revalidation_boundary():
    config = (ROOT / 'deploy/nginx-frontend-backend.example.conf').read_text(encoding='utf-8')
    block = config.split('location = /workbench-notification-sw.js {', 1)[1].split('}', 1)[0]
    assert 'try_files $uri =404;' in block
    assert 'default_type application/javascript;' in block
    assert 'Cache-Control "no-cache"' in block
    assert 'X-Content-Type-Options "nosniff"' in block
    assert 'Service-Worker-Allowed' not in block
