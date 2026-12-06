from __future__ import annotations

import hashlib
import json

import pytest

from hub.domain.result_review import ResultReviewError, parse_result_review, select_review_lines


def result(**changes):
    value = {
        'command_id': 'cmd_review_1', 'session_id': 'sess_review_1', 'task_id': 'task_review',
        'execution_state': 'succeeded', 'collection_state': 'complete', 'collection_reason': '',
        'exit_code': 0, 'duration_s': 1.0, 'finished_at': '2026-12-02T08:00:00Z',
        'diff_stat': ' 1 file changed\n', 'diff_patch': '', 'diff_truncated': False,
        'stat_truncated': False, 'redacted': False, 'test_summary': None,
    }
    value.update(changes)
    return value


def test_parse_modified_added_deleted_rename_and_coordinates():
    patch = '''diff --git a/src/app.py b/src/app.py
index 1111111..2222222 100644
--- a/src/app.py
+++ b/src/app.py
@@ -1,2 +1,3 @@
 keep
-old
+new
+tail
diff --git a/new.txt b/new.txt
new file mode 100644
--- /dev/null
+++ b/new.txt
@@ -0,0 +1,2 @@
+one
+two
diff --git a/old.txt b/old.txt
deleted file mode 100644
--- a/old.txt
+++ /dev/null
@@ -1,2 +0,0 @@
-old
-file
diff --git a/a.txt b/b.txt
similarity index 95%
rename from a.txt
rename to b.txt
'''
    review = parse_result_review(result(diff_patch=patch))
    assert review.read_only_reason is None
    assert len(review.files) == 4
    changed = next(item for item in review.files if item.path == 'src/app.py')
    assert changed.status == 'modified'
    assert [(line.side, line.number, line.text) for line in changed.hunks[0].lines] == [
        ('old', 1, 'keep'), ('new', 1, 'keep'), ('old', 2, 'old'), ('new', 2, 'new'), ('new', 3, 'tail')]
    assert next(item for item in review.files if item.path == 'new.txt').status == 'added'
    assert next(item for item in review.files if item.path == 'old.txt').status == 'deleted'
    renamed = next(item for item in review.files if item.path == 'b.txt')
    assert renamed.old_path == 'a.txt' and renamed.status == 'renamed' and not renamed.hunks


def test_select_returns_server_quote_and_digest_for_one_side_contiguous_range():
    patch = '''diff --git a/a.txt b/a.txt
--- a/a.txt
+++ b/a.txt
@@ -10,1 +10,3 @@
 old
+added
+last
'''
    review = parse_result_review(result(diff_patch=patch))
    file = review.files[0]
    hunk = file.hunks[0]
    selection = select_review_lines(review, file.file_key, 'new', 11, 12, hunk.hunk_digest)
    assert selection.quote == 'added\nlast'
    assert selection.result_digest == review.result_digest
    assert selection.quote_digest == hashlib.sha256(json.dumps({
        'result_digest': review.result_digest, 'file_key': file.file_key,
        'hunk_digest': hunk.hunk_digest, 'side': 'new', 'start_line': 11,
        'end_line': 12, 'quote': 'added\nlast'}, sort_keys=True,
        ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    with pytest.raises(ResultReviewError):
        select_review_lines(review, file.file_key, 'new', 9, 12, hunk.hunk_digest)


@pytest.mark.parametrize('patch', [
    'diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-old\n+new\n\\ No newline at end of file\n',
    'diff --git a/a.txt b/a.txt\nnew file mode 100644\n',
    'diff --git a/a.txt b/a.txt\nindex 1111..2222 100644\nBinary files a/a.txt and b/a.txt differ\n',
])
def test_no_newline_mode_only_and_binary_are_browsable_but_not_trusted(patch):
    review = parse_result_review(result(diff_patch=patch))
    assert review.files
    if 'Binary files' in patch or 'new file mode' in patch:
        assert review.files[0].commentable is False
    else:
        assert review.files[0].hunks[0].commentable is True


def test_git_binary_payload_is_never_parsed_as_text_lines():
    saved = ('diff --git a/image.png b/image.png\nindex 1111..2222 100644\n'
             'GIT binary patch\nliteral 3\nabc\n')
    # The original saved-result contract rejects reconstructable binary data
    # before this parser can project it. Only Git's plain notice is browsable.
    with pytest.raises(ValueError, match='invalid_continuation_result'):
        parse_result_review(result(diff_patch=saved))


def test_paths_are_metadata_only_and_malformed_counts_fail_closed():
    unsafe = 'diff --git a/../../secret.txt b/../../secret.txt\n--- a/../../secret.txt\n+++ b/../../secret.txt\n@@ -1 +1 @@\n-a\n+b\n'
    review = parse_result_review(result(diff_patch=unsafe))
    assert review.files[0].commentable is False
    assert review.files[0].reason_code == 'unsafe_path'
    malformed = 'diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1,3 +1,1 @@\n-a\n+b\n'
    review = parse_result_review(result(diff_patch=malformed))
    assert review.files[0].commentable is False
    assert review.files[0].reason_code == 'malformed_hunk'


def test_redacted_truncated_partial_and_unavailable_are_read_only():
    for flags in (
        {'redacted': True}, {'diff_truncated': True}, {'collection_state': 'partial'},
        {'collection_state': 'unavailable', 'diff_patch': '', 'diff_stat': ''},
    ):
        review = parse_result_review(result(**flags))
        assert review.read_only_reason
        assert all(not file.commentable for file in review.files)


def test_digest_ignores_transport_cursor_but_changes_body():
    base = result(diff_patch='diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-a\n+b\n')
    one = parse_result_review({**base, 'cursor': '1'})
    two = parse_result_review({**base, 'cursor': '2'})
    changed = parse_result_review({**base, 'diff_patch': base['diff_patch'] + '\n'})
    assert one.result_digest == two.result_digest
    assert one.result_digest != changed.result_digest


def test_limits_and_cross_hunk_selection():
    patch = 'diff --git a/a.txt b/a.txt\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-a\n+b\n@@ -10 +10 @@\n-c\n+d\n'
    review = parse_result_review(result(diff_patch=patch))
    with pytest.raises(ResultReviewError):
        select_review_lines(review, review.files[0].file_key, 'new', 1, 10, review.files[0].hunks[0].hunk_digest)
    oversized = result(diff_patch='x' * 102401)
    with pytest.raises(ValueError):
        parse_result_review(oversized)


def patch(body='-old\n+new\n', header='@@ -1 +1 @@', path='app.txt', metadata=''):
    return f'diff --git a/{path} b/{path}\n{metadata}--- a/{path}\n+++ b/{path}\n{header}\n{body}'


def selectable(review):
    return [file for file in review.files if file.commentable]


@pytest.mark.parametrize('name', ['README', '.github/workflows/ci.yml', 'src/deep/nested/folder/file.rs', 'file with spaces.txt', '中文.py'])
def test_relative_source_paths_have_no_extension_or_depth_allowlist(name):
    review = parse_result_review(result(diff_patch=patch(path=name)))
    assert review.files[0].path == name and review.files[0].commentable


@pytest.mark.parametrize('name', ['../x', '/root/x', 'x/../../y', 'a//b', 'C:/x', r'C:\x', './x', 'x/./y', 'x\\y', '~/.ssh/x', 'x\x00y', 'x\ty'])
def test_unsafe_paths_cannot_create_any_selectable_coordinates(name):
    review = parse_result_review(result(diff_patch=patch(path=name)))
    assert not selectable(review)
    assert review.files[0].reason_code in {'unsafe_path', 'redacted', 'uncertain_path'}
    assert review.files[0].hunks == ()


def test_c_quoted_utf8_paths_are_decoded_exactly():
    quoted = r'"a/\344\270\255\346\226\207.py"'
    new = r'"b/\344\270\255\346\226\207.py"'
    saved = f'diff --git {quoted} {new}\n--- {quoted}\n+++ {new}\n@@ -1 +1 @@\n-a\n+b\n'
    review = parse_result_review(result(diff_patch=saved))
    assert review.files[0].path == '中文.py'
    assert review.files[0].commentable


@pytest.mark.parametrize('bad', [r'"a/\x20.py"', r'"a/\377.py"', r'"a/\777.py"', r'"a/\1.py"', r'"a/a.py"junk', '"a/unclosed.py'])
def test_uncertain_c_quoting_fails_closed(bad):
    saved = f'diff --git {bad} b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-a\n+b\n'
    assert not selectable(parse_result_review(result(diff_patch=saved)))


@pytest.mark.parametrize('header', ['@@ -0 +1 @@', '@@ -1 +0 @@', '@@ -1,0 +1,0 @@',
    '@@ -9999999999,1 +1 @@', '@@ -1,999999999999999999999999 +1 @@',
    '@@ -1,-1 +1 @@', '@@@ -1 +1 @@@', '@@ -1 +1 @@junk'])
def test_invalid_or_huge_ranges_are_bounded_read_only(header):
    review = parse_result_review(result(diff_patch=patch(header=header)))
    assert not selectable(review)
    assert not review.files[0].hunks


@pytest.mark.parametrize('suffix', [
    '\ntrailing junk\n', '\n', '\\ No newline at end of file\n\\ No newline at end of file\n',
    'diff --combined a/app.txt\n', '+extra\n',
])
def test_trailing_junk_empty_frames_and_extra_content_invalidate_block(suffix):
    review = parse_result_review(result(diff_patch=patch()+suffix))
    assert not selectable(review)
    assert review.files[0].hunks == ()


def test_crlf_and_unicode_line_separator_are_literal_content():
    review = parse_result_review(result(diff_patch=patch('-old\r\n+new\r\n+line\u2028separator\n', '@@ -1 +1,2 @@')))
    file = review.files[0]
    assert file.commentable
    chosen = select_review_lines(review, file.file_key, 'new', 1, 2, file.hunks[0].hunk_digest)
    assert chosen.quote == 'new\r\nline\u2028separator'


@pytest.mark.parametrize('suffix', [
    '@@ -1 +5 @@\n-a\n+b\n', '@@ -5 +1 @@\n-a\n+b\n',
    '@@ -1 +1 @@\n-a\n+b\n', '@@ -0,0 +1 @@\n+b\n',
])
def test_overlapping_or_reversed_side_coordinates_are_not_trusted(suffix):
    review = parse_result_review(result(diff_patch=patch()+suffix))
    assert not selectable(review)
    assert review.files[0].hunks == ()


def test_rename_with_text_hunk_binds_both_paths_and_header_evidence():
    saved = ('diff --git a/before.txt b/after.txt\nsimilarity index 90%\n'
             'rename from before.txt\nrename to after.txt\n--- a/before.txt\n+++ b/after.txt\n@@ -1 +1 @@\n-a\n+b\n')
    review = parse_result_review(result(diff_patch=saved))
    file = review.files[0]
    assert file.commentable and file.old_path == 'before.txt' and file.path == 'after.txt'
    assert file.status == 'renamed'
    for forged in (saved.replace('rename from before.txt', 'rename from other.txt'),
                   saved.replace('--- a/before.txt', '--- a/other.txt'),
                   saved.replace('rename to after.txt\n', '')):
        assert not selectable(parse_result_review(result(diff_patch=forged)))


@pytest.mark.parametrize('transform', [
    lambda text: text.replace('--- a/app.txt', '--- a/app.txt\n--- a/app.txt'),
    lambda text: text.replace('+++ b/app.txt', '+++ b/other.txt'),
    lambda text: text.replace('+++ b/app.txt\n', ''),
    lambda text: text.replace('--- a/app.txt\n', ''),
    lambda text: text.replace('--- a/app.txt\n+++ b/app.txt\n', ''),
    lambda text: text.replace('@@ -1 +1 @@', 'unknown vendor metadata\n@@ -1 +1 @@'),
])
def test_unverified_or_duplicate_headers_cannot_choose_a_path(transform):
    assert not selectable(parse_result_review(result(diff_patch=transform(patch()))))


def test_duplicate_path_blocks_entire_review_even_with_different_old_path():
    review = parse_result_review(result(diff_patch=patch()+patch()))
    assert review.read_only_reason == 'duplicate_path' and not selectable(review)
    assert len(review.files) == 2
    assert review.files[0].file_key != review.files[1].file_key


def test_full_result_and_hunk_digests_bind_identity_and_no_newline_semantics():
    one = parse_result_review(result(diff_patch=patch()))
    for changed in (result(command_id='cmd_other', diff_patch=patch()),
                    result(diff_patch=patch()+'\\ No newline at end of file\n')):
        two = parse_result_review(changed)
        assert one.result_digest != two.result_digest
        assert one.files[0].file_key != two.files[0].file_key
        assert one.files[0].hunks[0].hunk_digest != two.files[0].hunks[0].hunk_digest


@pytest.mark.parametrize('change', [{'redacted': True}, {'diff_truncated': True},
    {'stat_truncated': True}, {'collection_state': 'partial'}])
def test_source_read_only_flags_propagate_to_every_hunk(change):
    review = parse_result_review(result(diff_patch=patch(), **change))
    assert review.read_only_reason and review.files
    assert not review.files[0].commentable
    assert all(not hunk.commentable for hunk in review.files[0].hunks)


def test_actual_secret_redaction_disables_coordinates_without_leaking_secret():
    review = parse_result_review(result(diff_patch=patch('-old\n+Authorization: Bearer sk-fixture-private-0123456789\n')))
    assert review.read_only_reason == 'redacted'
    assert 'sk-fixture-private-0123456789' not in repr(review)
    assert not selectable(review)


def test_no_disk_or_subprocess_lookup_and_frozen_values(tmp_path, monkeypatch):
    from dataclasses import FrozenInstanceError
    import pathlib
    import subprocess
    def forbidden(*_args, **_kwargs):
        pytest.fail('review parser touched mutable state')
    monkeypatch.setattr(pathlib.Path, 'read_text', forbidden)
    monkeypatch.setattr(subprocess, 'run', forbidden)
    review = parse_result_review(result(diff_patch=patch()))
    assert review.files[0].commentable
    with pytest.raises(FrozenInstanceError):
        review.files[0].path = 'new.txt'
    with pytest.raises(FrozenInstanceError):
        review.files[0].hunks[0].lines[0].number = 12


@pytest.mark.parametrize('side,start,end', [('left',1,1), ([],1,1), ('new',True,1),
    ('new',1,False), ('new',0,1), ('new',2,1), ('new',1,51), ('old',1,2)])
def test_selection_is_strict_and_cannot_escape_saved_hunk(side, start, end):
    review = parse_result_review(result(diff_patch=patch()))
    file = review.files[0]
    with pytest.raises(ResultReviewError):
        select_review_lines(review, file.file_key, side, start, end, file.hunks[0].hunk_digest)


def test_bounds_for_files_hunks_and_lines_fail_closed():
    too_many_files = ''.join(patch(path=f'{n}.txt') for n in range(129))
    review = parse_result_review(result(diff_patch=too_many_files))
    assert review.read_only_reason == 'review_limit_exceeded'
    too_many_hunks = 'diff --git a/a b/a\n--- a/a\n+++ b/a\n'+''.join(
        f'@@ -{n} +{n} @@\n-a\n+b\n' for n in range(1,514))
    review = parse_result_review(result(diff_patch=too_many_hunks))
    assert not selectable(review)
    too_many_lines = patch((' x\n'*5001)+'-a\n+b\n', '@@ -1,5002 +1,5002 @@')
    review = parse_result_review(result(diff_patch=too_many_lines))
    assert not selectable(review)


def test_hunk_gaps_must_describe_equal_unchanged_content_on_both_sides():
    impossible = patch() + '@@ -10 +20 @@\n-x\n+y\n'
    assert not selectable(parse_result_review(result(diff_patch=impossible)))
    possible = patch('-old\n+new\n+added\n', '@@ -1 +1,2 @@') + '@@ -10 +11 @@\n-x\n+y\n'
    assert selectable(parse_result_review(result(diff_patch=possible)))


def test_eof_marker_cannot_be_followed_by_more_content_on_that_side():
    invalid = patch() + '\\ No newline at end of file\n@@ -10 +10 @@\n-x\n+y\n'
    assert not selectable(parse_result_review(result(diff_patch=invalid)))


def test_50_lines_allowed_and_51_rejected_and_foreign_hunk_identity_rejected():
    saved = patch(''.join('+x\n' for _ in range(51)), '@@ -0,0 +1,51 @@')
    # Zero old count at beginning is a valid insertion in an existing file.
    review = parse_result_review(result(diff_patch=saved))
    file = review.files[0]
    chosen = select_review_lines(review, file.file_key, 'new', 1, 50, file.hunks[0].hunk_digest)
    assert len(chosen.quote.split('\n')) == 50
    with pytest.raises(ResultReviewError):
        select_review_lines(review, file.file_key, 'new', 1, 51, file.hunks[0].hunk_digest)
    with pytest.raises(ResultReviewError):
        select_review_lines(review, file.file_key, 'new', 1, 1, '0'*64)
    with pytest.raises(ResultReviewError):
        select_review_lines(review, '../app.txt', 'new', 1, 1, file.hunks[0].hunk_digest)
