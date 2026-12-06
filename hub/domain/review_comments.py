"""Strict values for immutable-result comments; no HTTP or persistence I/O."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import re
import unicodedata

from fleet_core.prompt_queue import canonical_bytes

MAX_BODY_CHARS = 2000
MAX_BODY_BYTES = 8000
MAX_UNSENT = 50
BODY_RETENTION_S = 7 * 86400
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,255}\Z')
_HEX = re.compile(r'[a-f0-9]{64}\Z')
_COMMENT = re.compile(r'rc_[a-f0-9]{32}\Z')
_FILE = re.compile(r'rf_[a-f0-9]{32}\Z')
_REVISION = re.compile(r'[1-9][0-9]{0,15}\Z')


class ReviewCommentError(ValueError):
    def __init__(self, code='invalid_review_comment', status=400):
        self.code, self.status = code, status
        super().__init__(code)


def canonical_digest(value):
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def valid_digest(value):
    return type(value) is str and _HEX.fullmatch(value) is not None


def validate_token(value):
    if (type(value) is not str or not 1 <= len(value) <= 128 or value != value.strip()
            or any(unicodedata.category(char) in {'Cc', 'Cs'} for char in value)):
        raise ReviewCommentError('invalid_review_token')
    return value


def token_digest(value):
    return hashlib.sha256(validate_token(value).encode('utf-8')).hexdigest()


def validate_body(value):
    if (type(value) is not str or not value.strip() or not 1 <= len(value) <= MAX_BODY_CHARS
            or any(unicodedata.category(char) == 'Cs' or
                   (unicodedata.category(char) == 'Cc' and char not in '\n\t') for char in value)):
        raise ReviewCommentError('invalid_review_body')
    if len(value.encode('utf-8')) > MAX_BODY_BYTES:
        raise ReviewCommentError('invalid_review_body')
    return value


def validate_revision(value):
    if (type(value) is not str or _REVISION.fullmatch(value) is None
            or int(value) >= 2**53):
        raise ReviewCommentError('invalid_review_revision')
    return value


def validate_comment_id(value):
    if type(value) is not str or _COMMENT.fullmatch(value) is None:
        raise ReviewCommentError('invalid_review_comment_id')
    return value


def _exact(raw, keys):
    if not isinstance(raw, Mapping) or set(raw) != set(keys):
        raise ReviewCommentError('invalid_payload')


@dataclass(frozen=True, repr=False)
class ReviewScope:
    actor: str
    session_id: str
    command_id: str
    machine_id: str
    attempt_id: str
    source_digest: str
    queue_target_digest: str = ''

    def __post_init__(self):
        if (type(self.actor) is not str or not 1 <= len(self.actor) <= 256
                or self.actor != self.actor.strip()
                or any(unicodedata.category(char) in {'Cc', 'Cs'} for char in self.actor)
                or any(type(value) is not str or _ID.fullmatch(value) is None for value in
                       (self.session_id, self.command_id, self.machine_id, self.attempt_id))
                or not valid_digest(self.source_digest)
                or (self.queue_target_digest != '' and not valid_digest(self.queue_target_digest))):
            raise ReviewCommentError('invalid_review_scope')


@dataclass(frozen=True, repr=False)
class CreateComment:
    client_token: str
    result_digest: str
    file_key: str
    hunk_digest: str
    side: str
    start_line: int
    end_line: int
    body: str

    def __post_init__(self):
        validate_token(self.client_token)
        validate_body(self.body)
        if (not valid_digest(self.result_digest) or not valid_digest(self.hunk_digest)
                or type(self.file_key) is not str or _FILE.fullmatch(self.file_key) is None
                or type(self.side) is not str or self.side not in {'old', 'new'}
                or type(self.start_line) is not int or type(self.end_line) is not int
                or not 1 <= self.start_line <= self.end_line < 2**31
                or self.end_line - self.start_line >= 50):
            raise ReviewCommentError('invalid_review_selection')

    @classmethod
    def parse(cls, raw):
        _exact(raw, cls.__dataclass_fields__)
        return cls(**raw)


@dataclass(frozen=True, repr=False)
class EditComment:
    client_token: str
    expected_revision: str
    body: str

    def __post_init__(self):
        validate_token(self.client_token)
        validate_revision(self.expected_revision)
        validate_body(self.body)

    @classmethod
    def parse(cls, raw):
        _exact(raw, cls.__dataclass_fields__)
        return cls(**raw)


@dataclass(frozen=True)
class CommentRevision:
    comment_id: str
    revision: str

    def __post_init__(self):
        validate_comment_id(self.comment_id)
        validate_revision(self.revision)

    def wire(self):
        return {'comment_id': self.comment_id, 'revision': self.revision}


@dataclass(frozen=True, repr=False)
class DeliverComments:
    client_token: str
    comments: tuple[CommentRevision, ...]

    def __post_init__(self):
        validate_token(self.client_token)
        if (type(self.comments) is not tuple or not 1 <= len(self.comments) <= MAX_UNSENT
                or any(type(value) is not CommentRevision for value in self.comments)
                or len({value.comment_id for value in self.comments}) != len(self.comments)):
            raise ReviewCommentError('invalid_review_delivery')
        for value in self.comments:
            value.__post_init__()

    @classmethod
    def parse(cls, raw):
        _exact(raw, {'client_token', 'comments'})
        if type(raw['comments']) is not list or not 1 <= len(raw['comments']) <= MAX_UNSENT:
            raise ReviewCommentError('invalid_review_delivery')
        members = []
        for value in raw['comments']:
            _exact(value, {'comment_id', 'revision'})
            members.append(CommentRevision(**value))
        return cls(raw['client_token'], tuple(members))


def parse_lookup(raw):
    _exact(raw, {'client_token'})
    return validate_token(raw['client_token'])
