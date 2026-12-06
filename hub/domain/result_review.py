"""Trusted coordinates from immutable, bounded continuation results.

No filesystem or Git operations occur here. Unsupported or ambiguous saved
patches remain display data; a comment can only select a fully verified hunk.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
import hashlib
import json
import re
import unicodedata

from fleet_core.continuation_result import validate_result

MAX_FILES = 128
MAX_HUNKS = 512
MAX_LINES = 10_000
MAX_SELECTION_LINES = 50
_MAX_LINE = 2**31 - 1
_HUNK = re.compile(r'@@ -(\d{1,10})(?:,(\d{1,10}))? \+(\d{1,10})(?:,(\d{1,10}))? @@(?: .*)?\Z')
_INDEX = re.compile(r'index [a-f0-9]{4,64}\.\.[a-f0-9]{4,64}(?: [0-7]{6})?\Z')
_MODE = re.compile(r'(new file mode|deleted file mode|old mode|new mode) ([0-7]{6})\Z')
_SIMILARITY = re.compile(r'similarity index (100|[0-9]{1,2})%\Z')
_MARKER = '\\ No newline at end of file'


class ResultReviewError(ValueError):
    """A bounded, public reason without patch content."""


class _Untrusted(Exception):
    def __init__(self, reason):
        self.reason = reason


@dataclass(frozen=True)
class ReviewLine:
    side: str
    number: int
    text: str
    no_newline: bool = False


@dataclass(frozen=True)
class ReviewHunk:
    hunk_digest: str
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: tuple[ReviewLine, ...]
    commentable: bool = True
    reason_code: str | None = None


@dataclass(frozen=True)
class ReviewFile:
    file_key: str
    path: str
    old_path: str | None
    status: str
    hunks: tuple[ReviewHunk, ...]
    commentable: bool
    reason_code: str | None = None


@dataclass(frozen=True)
class ReviewSelection:
    result_digest: str
    file_key: str
    hunk_digest: str
    side: str
    start_line: int
    end_line: int
    quote: str
    quote_digest: str


@dataclass(frozen=True)
class ResultReview:
    result_digest: str
    files: tuple[ReviewFile, ...]
    read_only_reason: str | None = None


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()


def _quoted(value, start=0):
    """Decode exactly Git's C-quoted UTF-8 byte string, returning end offset."""
    if start >= len(value) or value[start] != '"':
        raise _Untrusted('uncertain_path')
    data = bytearray()
    i = start + 1
    escapes = {'a': 7, 'b': 8, 't': 9, 'n': 10, 'v': 11, 'f': 12,
               'r': 13, '"': 34, '\\': 92}
    while i < len(value):
        char = value[i]
        i += 1
        if char == '"':
            try:
                return data.decode('utf-8'), i
            except UnicodeError:
                raise _Untrusted('uncertain_path') from None
        if char != '\\':
            data.extend(char.encode('utf-8'))
            continue
        if i == len(value):
            break
        char = value[i]
        i += 1
        if char in escapes:
            data.append(escapes[char])
        elif char in '01234567' and i + 2 <= len(value) and all(c in '01234567' for c in value[i:i+2]):
            octet = int(char + value[i:i+2], 8)
            if octet > 255:
                raise _Untrusted('uncertain_path')
            data.append(octet)
            i += 2
        else:
            raise _Untrusted('uncertain_path')
    raise _Untrusted('uncertain_path')


def _safe_path(value):
    # A path is display metadata, never an argument for open()/Git. Still reject
    # platform-dependent/escaping names so a later layer cannot reinterpret it.
    if (not value or len(value.encode('utf-8')) > 1024 or value.startswith(('/', '~'))
            or '\\' in value or ':' in value
            or any(part in {'', '.', '..'} for part in value.split('/'))
            or any(unicodedata.category(char) in {'Cc', 'Cs'} for char in value)):
        raise _Untrusted('unsafe_path')
    return value


def _single_path(value, prefix=None):
    if prefix is not None and value == '/dev/null':
        return None
    if value.startswith('"'):
        decoded, end = _quoted(value)
        if end != len(value):
            raise _Untrusted('uncertain_path')
        value = decoded
    if prefix is not None:
        if not value.startswith(prefix + '/'):
            raise _Untrusted('uncertain_path')
        value = value[2:]
    return _safe_path(value)


def _diff_paths(header):
    value = header[len('diff --git '):]
    if value.startswith('"'):
        left, end = _quoted(value)
        if value[end:end+1] != ' ':
            raise _Untrusted('uncertain_path')
        tail = value[end+1:]
        if tail.startswith('"'):
            right, end = _quoted(tail)
            if end != len(tail):
                raise _Untrusted('uncertain_path')
        else:
            right = tail
    else:
        # An unquoted Git path may contain spaces. Only one possible a/b
        # boundary is trusted; ---/+++ must subsequently agree exactly.
        candidates = [match.start() for match in re.finditer(' b/', value)]
        if len(candidates) != 1:
            raise _Untrusted('uncertain_path')
        at = candidates[0]
        left, right = value[:at], value[at+1:]
    return _single_path(left, 'a'), _single_path(right, 'b')


def _parse_hunk(lines, i, file_key):
    match = _HUNK.fullmatch(lines[i])
    if match is None:
        raise _Untrusted('malformed_hunk')
    values = tuple(int(match[n]) if match[n] is not None else 1 for n in range(1, 5))
    os, oc, ns, nc = values
    if (any(number > _MAX_LINE for number in values) or oc + nc > MAX_LINES
            or (oc and os == 0) or (nc and ns == 0) or oc + nc == 0
            or os + oc > _MAX_LINE or ns + nc > _MAX_LINE):
        raise _Untrusted('malformed_hunk')
    old, new = os, ns
    body = []
    last_indices = ()
    marked_sides = set()
    changed = False
    i += 1
    while i < len(lines) and not lines[i].startswith('@@'):
        line = lines[i]
        if line == _MARKER:
            if not last_indices:
                raise _Untrusted('malformed_hunk')
            for at in last_indices:
                body[at] = replace(body[at], no_newline=True)
                marked_sides.add(body[at].side)
            last_indices = ()
            i += 1
            continue
        if not line or line[0] not in ' +-':
            raise _Untrusted('malformed_hunk')
        kind, text = line[0], line[1:]
        if '\x00' in text:
            raise _Untrusted('malformed_hunk')
        sides = ('old', 'new') if kind == ' ' else ('old',) if kind == '-' else ('new',)
        if marked_sides.intersection(sides):
            raise _Untrusted('malformed_hunk')
        last_indices = tuple(range(len(body), len(body)+len(sides)))
        for side in sides:
            body.append(ReviewLine(side, old if side == 'old' else new, text))
        if 'old' in sides:
            old += 1
        if 'new' in sides:
            new += 1
        if old > os + oc or new > ns + nc:
            raise _Untrusted('malformed_hunk')
        changed |= kind != ' '
        i += 1
    if old != os + oc or new != ns + nc or not changed:
        raise _Untrusted('malformed_hunk')
    payload = {'file_key': file_key, 'range': values,
        'lines': [(row.side, row.number, row.text, row.no_newline) for row in body]}
    return ReviewHunk(_digest(payload), os, oc, ns, nc, tuple(body)), i


def _parse_file(block, index, result_digest, global_reason):
    file_key = 'rf_' + _digest({'result_digest': result_digest, 'index': index})[:32]
    old_path = new_path = None
    status = 'unknown'
    hunks = []
    try:
        old_path, new_path = _diff_paths(block[0])
        status = 'renamed' if old_path != new_path else 'modified'
        metadata = {}
        old_header = new_header = False
        text_old = text_new = None
        binary = False
        i = 1
        while i < len(block) and not block[i].startswith('@@'):
            line = block[i]
            if line == 'GIT binary patch':
                binary = True
                break
            elif line.startswith('--- '):
                if old_header or new_header:
                    raise _Untrusted('uncertain_path')
                old_header = True
                text_old = _single_path(line[4:], 'a')
            elif line.startswith('+++ '):
                if not old_header or new_header:
                    raise _Untrusted('uncertain_path')
                new_header = True
                text_new = _single_path(line[4:], 'b')
            elif line.startswith('Binary files ') and line.endswith(' differ'):
                binary = True
            elif _INDEX.fullmatch(line):
                if 'index' in metadata:
                    raise _Untrusted('unsupported_diff')
                metadata['index'] = line
            elif (match := _MODE.fullmatch(line)):
                if match[1] in metadata:
                    raise _Untrusted('unsupported_diff')
                metadata[match[1]] = match[2]
            elif _SIMILARITY.fullmatch(line):
                if 'similarity' in metadata:
                    raise _Untrusted('unsupported_diff')
                metadata['similarity'] = line
            elif line.startswith(('rename from ', 'rename to ')):
                kind = 'rename from' if line.startswith('rename from ') else 'rename to'
                if kind in metadata:
                    raise _Untrusted('uncertain_path')
                metadata[kind] = _single_path(line[len(kind)+1:])
            else:
                raise _Untrusted('unsupported_diff')
            i += 1
        if binary:
            if i != len(block):
                raise _Untrusted('unsupported_diff')
            raise _Untrusted('binary')
        if ('rename from' in metadata or 'rename to' in metadata):
            if metadata.get('rename from') != old_path or metadata.get('rename to') != new_path:
                raise _Untrusted('uncertain_path')
        elif old_path != new_path:
            raise _Untrusted('uncertain_path')
        if old_header != new_header:
            raise _Untrusted('uncertain_path')
        if old_header:
            if text_old is None:
                if text_new != new_path or old_path != new_path or 'new file mode' not in metadata:
                    raise _Untrusted('uncertain_path')
                old_path, status = None, 'added'
            elif text_new is None:
                if text_old != old_path or old_path != new_path or 'deleted file mode' not in metadata:
                    raise _Untrusted('uncertain_path')
                new_path, status = None, 'deleted'
            elif text_old != old_path or text_new != new_path:
                raise _Untrusted('uncertain_path')
        if i == len(block):
            if not metadata:
                raise _Untrusted('unsupported_diff')
            raise _Untrusted('mode_only')
        if not old_header:
            raise _Untrusted('uncertain_path')
        while i < len(block):
            hunk, i = _parse_hunk(block, i, file_key)
            if len(hunks) >= MAX_HUNKS or sum(len(h.lines) for h in hunks) + len(hunk.lines) > MAX_LINES:
                raise _Untrusted('review_limit_exceeded')
            if (status == 'added' and (hunk.old_start != 0 or hunk.old_count != 0)
                    or status == 'deleted' and (hunk.new_start != 0 or hunk.new_count != 0)):
                raise _Untrusted('malformed_hunk')
            if hunks:
                previous = hunks[-1]
                if any(row.no_newline and getattr(hunk, row.side+'_count')
                       for row in previous.lines):
                    raise _Untrusted('malformed_hunk')
                for side in ('old', 'new'):
                    start, count = getattr(hunk, side+'_start'), getattr(hunk, side+'_count')
                    last, size = getattr(previous, side+'_start'), getattr(previous, side+'_count')
                    if start < last + size or start == last and (count == 0 or size == 0):
                        raise _Untrusted('overlapping_hunk')
            old_boundary = hunk.old_start - (1 if hunk.old_count else 0)
            new_boundary = hunk.new_start - (1 if hunk.new_count else 0)
            if hunks:
                previous = hunks[-1]
                old_end = previous.old_start + previous.old_count - (1 if previous.old_count else 0)
                new_end = previous.new_start + previous.new_count - (1 if previous.new_count else 0)
            else:
                old_end = new_end = 0
            if old_boundary - old_end != new_boundary - new_end:
                raise _Untrusted('malformed_hunk')
            hunks.append(hunk)
        reason = global_reason
    except _Untrusted as exc:
        reason = global_reason or exc.reason
        hunks = []
    if reason:
        hunks = [replace(hunk, commentable=False, reason_code=reason) for hunk in hunks]
    return ReviewFile(file_key, new_path or old_path or '', old_path, status,
                      tuple(hunks), bool(hunks) and reason is None, reason)


def parse_result_review(raw: Mapping) -> ResultReview:
    """Validate original DTO and project bounded, immutable Git text hunks."""
    if not isinstance(raw, Mapping):
        raise ResultReviewError('invalid_result')
    source = dict(raw)
    source.pop('cursor', None)
    value = validate_result(source)
    result_digest = _digest(value)
    reason = None
    if value['collection_state'] != 'complete':
        reason = 'collection_' + value['collection_state']
    elif value['diff_truncated'] or value['stat_truncated']:
        reason = 'diff_truncated'
    elif value['redacted']:
        reason = 'redacted'
    patch = value['diff_patch']
    if not patch:
        return ResultReview(result_digest, (), reason)
    # Split only on Git's framing LF. Unicode line separators and CR in file
    # content are text, not invented patch boundaries.
    lines = patch.split('\n')
    if lines[-1] == '':
        lines.pop()
    starts = [i for i, line in enumerate(lines) if line.startswith('diff --git ')]
    if not starts or starts[0] != 0:
        return ResultReview(result_digest, (), reason or 'invalid_diff')
    if len(starts) > MAX_FILES:
        return ResultReview(result_digest, (), reason or 'review_limit_exceeded')
    files = []
    for pos, start in enumerate(starts):
        end = starts[pos+1] if pos+1 < len(starts) else len(lines)
        files.append(_parse_file(lines[start:end], pos, result_digest, reason))
    seen = set()
    duplicate = False
    for file in files:
        paths = {path for path in (file.path, file.old_path) if path}
        duplicate |= bool(seen.intersection(paths))
        seen.update(paths)
    if duplicate:
        reason = reason or 'duplicate_path'
    if sum(len(file.hunks) for file in files) > MAX_HUNKS or sum(
            len(hunk.lines) for file in files for hunk in file.hunks) > MAX_LINES:
        reason = reason or 'review_limit_exceeded'
    if reason:
        files = [replace(file, commentable=False, reason_code=reason,
            hunks=tuple(replace(hunk, commentable=False, reason_code=reason) for hunk in file.hunks)) for file in files]
    return ResultReview(result_digest, tuple(files), reason)


def select_review_lines(review: ResultReview, file_key: str, side: str, start_line: int,
                        end_line: int, hunk_digest: str) -> ReviewSelection:
    if (type(review) is not ResultReview or side not in ('old', 'new')
            or type(start_line) is not int or type(end_line) is not int
            or not 1 <= start_line <= end_line <= _MAX_LINE
            or end_line - start_line + 1 > MAX_SELECTION_LINES or review.read_only_reason):
        raise ResultReviewError('invalid_selection')
    file = next((item for item in review.files if item.file_key == file_key), None)
    if file is None or not file.commentable:
        raise ResultReviewError('selection_unavailable')
    hunk = next((item for item in file.hunks if item.hunk_digest == hunk_digest), None)
    if hunk is None or not hunk.commentable:
        raise ResultReviewError('selection_unavailable')
    selected = [line for line in hunk.lines if line.side == side and start_line <= line.number <= end_line]
    if [line.number for line in selected] != list(range(start_line, end_line+1)):
        raise ResultReviewError('selection_unavailable')
    quote = '\n'.join(line.text for line in selected)
    quote_digest = _digest({'result_digest': review.result_digest, 'file_key': file_key,
        'hunk_digest': hunk_digest, 'side': side, 'start_line': start_line,
        'end_line': end_line, 'quote': quote})
    return ReviewSelection(review.result_digest, file_key, hunk_digest, side, start_line,
                           end_line, quote, quote_digest)
