"""Resolve known locally installed CLI launchers without Windows batch parsing.

Only family defaults are resolved. Custom commands retain their exact meaning.
The prompt is never inspected, shell-interpreted or read to select a path.
"""
from __future__ import annotations

import os
import platform as host_platform
import shutil
from pathlib import Path

_NPM = {
    'codex': ('codex', (('@openai/codex', 'bin/codex.js'),)),
    'claude_code': ('claude', (('@anthropic-ai/claude-code', 'cli.js'),)),
    'pi': ('pi', (('@earendil-works/pi-coding-agent', 'dist/bundle/cli.js'),
                  ('@mariozechner/pi-coding-agent', 'dist/cli.js'))),
}


def _member(root, relative):
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def resolve_command(family, command, environment, *, platform=None):
    """Return an argv template using existing, family-specific local files."""
    result = list(command)
    if not result:
        return result
    platform = os.name if platform is None else platform
    if family == 'zcode' and result[0] == 'zcode' and platform != 'nt':
        if shutil.which('zcode', path=environment.get('PATH')):
            return result
        script = Path('/Applications/ZCode.app/Contents/Resources/glm/zcode.cjs')
        node = shutil.which('node', path=environment.get('PATH'))
        if script.is_file() and node:
            return [node, str(script), *result[1:]]
    definition = _NPM.get(family)
    if platform != 'nt' or not definition or result[0] != definition[0]:
        return result
    name, packages = definition
    found = shutil.which(name, path=environment.get('PATH'))
    if found and Path(found).suffix.lower() not in {'.cmd', '.bat'}:
        return [found, *result[1:]]
    roots = []
    if found:
        roots.append(Path(found).parent / 'node_modules')
    if environment.get('APPDATA'):
        roots.append(Path(environment['APPDATA']) / 'npm/node_modules')
    for base in roots:
        for package, entry in packages:
            root = base / package
            binaries = ['bin/claude.exe'] if family == 'claude_code' else []
            if family == 'codex':
                arch = 'arm64' if host_platform.machine().lower() in {'arm64', 'aarch64'} else 'x64'
                triple = 'aarch64' if arch == 'arm64' else 'x86_64'
                binaries = [f'node_modules/@openai/codex-win32-{arch}/vendor/{triple}-pc-windows-msvc/bin/codex.exe',
                            f'vendor/{triple}-pc-windows-msvc/bin/codex.exe']
            for relative in binaries:
                binary = _member(root, relative)
                if binary:
                    return [str(binary), *result[1:]]
            script = _member(root, entry)
            node = shutil.which('node', path=environment.get('PATH'))
            if script and node:
                return [node, str(script), *result[1:]]
    return result


class InteractiveCommandError(ValueError):
    """Only fixed codes cross the local CLI boundary."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def resolve_interactive_command(family, entry, environment, *, platform=None):
    """Resolve a reviewed terminal recipe without reinterpreting batch flags.

    A customized batch wrapper has no generally safe interactive equivalent.
    Its node administrator must configure a separate ``interactive_command``.
    No executable or recipe can be supplied by a browser or provider argv.
    """
    from agent_profiles import PROFILES, canonical_family
    family = canonical_family(family)
    profile = PROFILES.get(family)
    if profile is None or not profile.executable:
        raise InteractiveCommandError('unknown_agent_family')
    if family == 'agy':
        raise InteractiveCommandError('agy_acp_terminal_required')
    if not profile.interactive_terminal:
        raise InteractiveCommandError('terminal_unsupported')
    if not isinstance(entry, dict):
        raise InteractiveCommandError('invalid_agent_command')
    if 'interactive_command' in entry:
        command = entry['interactive_command']
    elif 'command' in entry:
        batch = entry['command']
        if batch is None:
            raise InteractiveCommandError('agent_command_unavailable')
        if (not isinstance(batch, (tuple, list)) or not profile.default_command
                or list(batch) != list(profile.default_command)):
            raise InteractiveCommandError('interactive_command_required')
        command = profile.interactive_command
    else:
        command = profile.interactive_command
    if not command:
        raise InteractiveCommandError('agent_command_unavailable')
    if (not isinstance(command, (list, tuple)) or len(command) > 128
            or any(not isinstance(arg, str) or not arg or len(arg) > 4096
                   or '\x00' in arg or '{instruction}' in arg for arg in command)):
        raise InteractiveCommandError('invalid_agent_command')
    result = resolve_command(family, command, environment, platform=platform)
    target_platform = os.name if platform is None else platform
    if target_platform == 'nt':
        resolved = shutil.which(result[0], path=environment.get('PATH')) or result[0]
        if Path(resolved).suffix.lower() in {'.cmd', '.bat'}:
            raise InteractiveCommandError('windows_batch_unsupported')
    return result
