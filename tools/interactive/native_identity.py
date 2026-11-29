"""Exact local native identity for interactive launches; never newest-file matching.

A Claude launch reserves a UUID and its exact transcript. A Pi launch reserves
an explicit transcript path. Codex accepts only an already retained exact
rollout; new unbound terminals remain observation-only. All local paths stay in
the existing private capture/continuation records, never public DTOs.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid

MAX_IDENTITY_BYTES = 1 << 20


def _same_path(left, right):
    try:
        return os.path.normcase(os.path.realpath(left)) == os.path.normcase(os.path.realpath(right))
    except (OSError, ValueError, TypeError):
        return False


def new_identity(family, cwd, env):
    token = str(uuid.uuid4())
    home = Path(env.get('HOME') or Path.home())
    if family == 'claude_code':
        root = Path(env.get('CLAUDE_CONFIG_DIR') or home / '.claude')
        project = re.sub(r'[^a-zA-Z0-9]', '-', str(Path(cwd).resolve()))
        path = root / 'projects' / project / (token + '.jsonl')
        options = ['--session-id', token]
    elif family == 'pi':
        root = Path(env.get('PI_CODING_AGENT_DIR') or home / '.pi/agent')
        project = 'agf-' + hashlib.sha256(str(Path(cwd).resolve()).encode()).hexdigest()[:24]
        path = root / 'sessions' / project / (token + '.jsonl')
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        options = ['--session', str(path)]
        # Pi resume token is the exact transcript path, not the header id.
        token = str(path)
    else:
        return None, []
    return {'family': family, 'cwd': str(Path(cwd).resolve()),
            'native_file_path': str(path.resolve()), 'resume_token': token}, options


def verify_identity(identity, *, family, cwd):
    """Validate native facts independently against a reserved local identity."""
    if (not isinstance(identity, dict) or identity.get('family') != family
            or not isinstance(identity.get('cwd'), str) or not _same_path(identity['cwd'], cwd)
            or not isinstance(identity.get('native_file_path'), str)
            or not isinstance(identity.get('resume_token'), str)):
        return None
    path, token = Path(identity['native_file_path']), identity['resume_token']
    if (not path.is_absolute() or not token or len(token) > 4096
            or len(str(path)) > 4096 or '\0' in str(path) or '\0' in token):
        return None
    if family not in {'claude_code', 'codex', 'pi'}:
        return None
    # Bound bytes and rows: identity belongs at the head of the transcript.
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return None
        with path.open('rb') as stream:
            raw = stream.read(MAX_IDENTITY_BYTES + 1)
        rows = raw[:MAX_IDENTITY_BYTES].splitlines()[:128]
        for line in rows:
            try: row = json.loads(line)
            except (ValueError, UnicodeError): continue
            if not isinstance(row, dict): continue
            if family == 'claude_code':
                matches = (path.stem == token and row.get('sessionId') == token
                           and isinstance(row.get('cwd'), str) and _same_path(row['cwd'], cwd))
            elif family == 'codex':
                payload = row.get('payload')
                matches = (row.get('type') == 'session_meta' and isinstance(payload, dict)
                    and payload.get('id') == token and path.stem.endswith('-' + token)
                    and isinstance(payload.get('cwd'), str) and _same_path(payload['cwd'], cwd))
            else:
                matches = (row.get('type') == 'session' and isinstance(row.get('id'), str)
                    and row['id'] and _same_path(token, path)
                    and isinstance(row.get('cwd'), str) and _same_path(row['cwd'], cwd))
            if matches:
                return {**identity, 'verified': True}
    except (OSError, ValueError):
        return None
    return None
