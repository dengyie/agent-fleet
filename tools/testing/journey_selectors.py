"""Exact pytest module selectors and existing test/parameter selectors."""
from pathlib import PurePosixPath


def is_module_selector(selector):
    return (isinstance(selector, str) and selector.startswith('tests/')
            and selector.endswith('.py') and '::' not in selector
            and not any(char in selector for char in '\\*?[]')
            and '..' not in PurePosixPath(selector).parts)


def valid_selector(selector):
    return (isinstance(selector, str) and selector.startswith('tests/')
            and ('::test_' in selector or is_module_selector(selector)))


def matches_selector(nodeid, selector):
    if is_module_selector(selector):
        return nodeid.startswith(selector + '::')
    return nodeid == selector or nodeid.startswith(selector + '[')
