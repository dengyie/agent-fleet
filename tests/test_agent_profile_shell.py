"""Independent W2 route and account-lifetime shell integration."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def test_profile_route_is_exact_and_admin_only():
    result = subprocess.run(['node', '--input-type=module'], cwd=ROOT, text=True,
        capture_output=True, timeout=25, input=r"""
import assert from 'node:assert/strict';
globalThis.window={FleetConfig:{apiBaseUrl:'/api'},sessionStorage:{getItem(){return null;}}};
const {resolveRoute,isPageAllowedForAccount}=await import('./frontend/assets/shell/navigation.js');
assert.deepEqual(resolveRoute(new URL('https://fleet.test/agent-profiles')), {page:'agent-profiles',id:null});
for(const suffix of ['/agent-profiles/private','/agent-profiles?machine=other','/agent-profiles?enabled=1'])
 assert.equal(resolveRoute(new URL('https://fleet.test'+suffix)).page,'invalid');
assert.equal(isPageAllowedForAccount('agent-profiles',{id:'u',role:'user'}),false);
assert.equal(isPageAllowedForAccount('agent-profiles',{id:'a',role:'admin'}),true);
assert.equal(isPageAllowedForAccount('agent-profiles',null),true);
""")
    assert result.returncode == 0, result.stdout + result.stderr


def test_profile_cleanup_belongs_to_shell_identity_even_after_view_eviction():
    app = (ROOT / 'frontend/assets/app.js').read_text(encoding='utf-8')
    dispose = app[app.index('function disposeView('):app.index('async function requireLogin(')]
    assert 'clearProfileJournalAccount({apiOrigin, accountId: account.id})' in dispose
    assert dispose.index('lifetime?.abort()') < dispose.index('clearProfileJournalAccount(')
    assert dispose.index('clearProfileJournalAccount(') < dispose.index('routeViews.clear()')
    assert 'Promise.allSettled([' in dispose
    assert "route.page === 'agent-profiles'" in app
    assert 'api: client, account, identitySignal: identityLifetime.signal' in app
