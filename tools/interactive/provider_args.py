"""A small reviewed grammar for terminal provider options.

Policy comes from the shared profile registry. Unknown switches fail closed,
including abbreviations and attached short config/cwd selectors. Prompt text
is kept literally; shell=False makes shell punctuation ordinary text.
"""
from __future__ import annotations

from collections.abc import Sequence

from agent_profiles import PROFILES, canonical_family

MAX_ARG_COUNT = 128
MAX_ARG_LENGTH = 4096
MAX_ARG_BYTES = 32768
# Native CLI subcommands can authenticate, spawn servers or choose a different
# session. A prompt equal to one of these must follow a provider-level ``--``.
_SUBCOMMANDS = frozenset({
    'login', 'logout', 'auth', 'setup-token', 'mcp', 'mcp-server', 'app-server',
    'app', 'exec', 'e', 'run', 'resume', 'continue', 'fork', 'sessions', 'session',
    'config', 'configure', 'settings', 'profile', 'account', 'accounts', 'install',
    'uninstall', 'update', 'upgrade', 'doctor', 'debug', 'completion', 'completions',
    'sandbox', 'cloud', 'features', 'apply', 'review', 'migrate', 'acp',
})


class ProviderArgumentError(ValueError):
    code = 'invalid_provider_option'

    def __init__(self):
        super().__init__(self.code)


def validate_provider_argv(family: str, args: Sequence[str], *, resume: bool = False) -> tuple[str, ...]:
    """Return the original argv only after its option grammar is admitted.

    Free-form resume selectors remain forbidden even with ``resume=True``:
    the retained identity adapter constructs those selectors itself.
    """
    profile = PROFILES.get(canonical_family(family))
    if (profile is None or not profile.executable or not isinstance(args, Sequence)
            or isinstance(args, (str, bytes)) or len(args) > MAX_ARG_COUNT):
        raise ProviderArgumentError()
    total = 0
    for arg in args:
        if not isinstance(arg, str) or not arg or len(arg) > MAX_ARG_LENGTH or '\x00' in arg:
            raise ProviderArgumentError()
        try:
            total += len(arg.encode('utf-8'))
        except UnicodeEncodeError:
            raise ProviderArgumentError() from None
    if total > MAX_ARG_BYTES:
        raise ProviderArgumentError()
    values, switches = set(profile.interactive_value_options), set(profile.interactive_switches)
    index, positional, literal = 0, False, False
    while index < len(args):
        arg = args[index]
        if literal:
            index += 1
            continue
        if arg == '--':
            literal = True
            index += 1
            continue
        if not arg.startswith('-'):
            if positional or arg.lower() in _SUBCOMMANDS:
                raise ProviderArgumentError()
            positional = True
            index += 1
            continue
        flag, separator, inline = arg.partition('=')
        if flag in values:
            if separator:
                value = inline
            else:
                index += 1
                value = args[index] if index < len(args) else ''
            if not value or value.startswith('-') or any(ord(c) < 32 for c in value):
                raise ProviderArgumentError()
        elif flag not in switches or separator:
            raise ProviderArgumentError()
        index += 1
    return tuple(args)
