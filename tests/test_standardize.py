################################################################################
### test_standardize.py
### Copyright (c) 2026, Joshua J Hamilton
### Unit tests for the shared standardize layer: the shared report schema,
### the generic CSV read/write and album-list resolution built on it, and
### the dispatcher that routes a `standardize` invocation to
### standardize_classical.py or standardize_popular.py by --mode, then
### --library-type.
################################################################################

################################################################################
### Import packages
################################################################################

import csv
from argparse import Namespace

import pytest

from src.standardize import (
    SHARED_FIELDNAMES,
    read_report_file_list,
    resolve_album_list,
    run,
    write_report_csv,
    _validate_standardize_args,
)

FIELDNAMES = SHARED_FIELDNAMES + ['extra']

################################################################################
### write_report_csv
################################################################################

def test_write_report_csv_skips_skipped_rows(tmp_path):
    out = tmp_path / "report.csv"
    rows = [
        {'path': '/a', 'type': 'album', 'status': 'flagged', 'flag_reason': 'x', 'new_path': '', 'extra': '1'},
        {'path': '/b', 'type': 'album', 'status': 'skipped', 'flag_reason': '', 'new_path': '', 'extra': '2'},
        {'path': '/c', 'type': 'album', 'status': 'planned', 'flag_reason': '', 'new_path': '/c2', 'extra': '3'},
    ]
    write_report_csv(rows, FIELDNAMES, str(out))

    with open(out, newline='', encoding='utf-8-sig') as f:
        written = list(csv.DictReader(f))
    assert [r['path'] for r in written] == ['/a', '/c']
    assert list(written[0].keys()) == FIELDNAMES


def test_write_report_csv_missing_keys_default_to_blank(tmp_path):
    out = tmp_path / "report.csv"
    write_report_csv([{'path': '/a', 'status': 'flagged'}], FIELDNAMES, str(out))
    with open(out, newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert rows[0]['flag_reason'] == ''
    assert rows[0]['extra'] == ''

################################################################################
### read_report_file_list
################################################################################

def test_read_report_file_list_only_planned_rows(tmp_path):
    path = tmp_path / "plan.csv"
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerow({'path': '/a', 'type': 'album', 'status': 'planned', 'flag_reason': '', 'new_path': '/a2', 'extra': '1'})
        writer.writerow({'path': '/b', 'type': 'album', 'status': 'flagged', 'flag_reason': 'x', 'new_path': '', 'extra': '2'})
        writer.writerow({'path': '/c', 'type': 'album', 'status': '', 'flag_reason': '', 'new_path': '', 'extra': '3'})

    rows = read_report_file_list(str(path), FIELDNAMES)
    assert len(rows) == 1
    assert rows[0]['path'] == '/a'
    assert rows[0]['new_path'] == '/a2'


def test_read_report_file_list_strips_whitespace(tmp_path):
    path = tmp_path / "plan.csv"
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerow({'path': ' /a ', 'type': 'album', 'status': ' planned ', 'flag_reason': '', 'new_path': '', 'extra': ''})

    rows = read_report_file_list(str(path), FIELDNAMES)
    assert rows[0]['path'] == '/a'

################################################################################
### resolve_album_list
################################################################################

def test_resolve_album_list_discovers_under_dir(tmp_path):
    root = tmp_path / "lib"
    album = root / "Album"
    album.mkdir(parents=True)
    (album / "01.flac").write_text("dummy")

    albums = resolve_album_list(Namespace(dir=str(root), scope_file=None, album_list=None, album_list_out=None), '.flac')
    assert albums == [str(album)]


def test_resolve_album_list_scope_file_takes_priority(tmp_path):
    root = tmp_path / "lib"
    album = root / "Album"
    album.mkdir(parents=True)
    (album / "01.flac").write_text("dummy")

    scope_csv = tmp_path / "prior.csv"
    with open(scope_csv, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerow({'path': str(album), 'type': 'album', 'status': 'flagged', 'flag_reason': '', 'new_path': '', 'extra': ''})

    albums = resolve_album_list(Namespace(dir=str(root), scope_file=str(scope_csv), album_list=None, album_list_out=None), '.flac')
    assert albums == [str(album)]


def test_resolve_album_list_falls_back_to_album_list(tmp_path):
    root = tmp_path / "lib"
    album = root / "Album"
    album.mkdir(parents=True)

    album_list = tmp_path / "albums.txt"
    album_list.write_text(str(album) + "\n")

    albums = resolve_album_list(Namespace(dir=str(root), scope_file=None, album_list=str(album_list), album_list_out=None), '.flac')
    assert albums == [str(album)]


def test_resolve_album_list_discovers_mp3_albums_for_lossy(tmp_path):
    root = tmp_path / "lib"
    album = root / "Album"
    album.mkdir(parents=True)
    (album / "01.mp3").write_text("dummy")

    args = Namespace(dir=str(root), scope_file=None, album_list=None, album_list_out=None)
    assert resolve_album_list(args, '.mp3') == [str(album)]
    assert resolve_album_list(args, '.flac') == []


def test_resolve_album_list_writes_album_list_out(tmp_path):
    root = tmp_path / "lib"
    album = root / "Album"
    album.mkdir(parents=True)
    (album / "01.flac").write_text("dummy")
    out = tmp_path / "out.txt"

    resolve_album_list(Namespace(dir=str(root), scope_file=None, album_list=None, album_list_out=str(out)), '.flac')
    assert out.read_text().strip() == str(album)

################################################################################
### _validate_standardize_args
################################################################################

def test_validate_standardize_args_dry_run_requires_dir(tmp_path):
    with pytest.raises(ValueError, match="--dir is required"):
        _validate_standardize_args(Namespace(mode='dry-run', dir=None, file_list=None,
                                              scope_file=None, output_dir=None))


def test_validate_standardize_args_dry_run_rejects_missing_dir(tmp_path):
    with pytest.raises(ValueError, match="Invalid or missing directory"):
        _validate_standardize_args(Namespace(mode='dry-run', dir='/does/not/exist',
                                              file_list=None, scope_file=None, output_dir=None))


def test_validate_standardize_args_apply_requires_file_list(tmp_path):
    with pytest.raises(ValueError, match="--file-list is required"):
        _validate_standardize_args(Namespace(mode='apply', dir=None, file_list=None,
                                              scope_file=None, output_dir=None))


def test_validate_standardize_args_apply_rejects_missing_file_list(tmp_path):
    with pytest.raises(ValueError, match="Invalid or missing --file-list"):
        _validate_standardize_args(Namespace(mode='apply', dir=None, file_list='/does/not/exist.csv',
                                              scope_file=None, output_dir=None))


def test_validate_standardize_args_scope_file_must_exist(tmp_path):
    with pytest.raises(ValueError, match="Invalid or missing --scope-file"):
        _validate_standardize_args(Namespace(mode='live', dir=str(tmp_path), file_list=None,
                                              scope_file='/does/not/exist.csv', output_dir=None))


def test_validate_standardize_args_scope_file_rejects_apply_mode(tmp_path):
    scope_file = tmp_path / "scope.csv"
    scope_file.write_text("path,type,status\n")
    file_list = tmp_path / "x.csv"
    file_list.write_text("path,type,status\n")
    with pytest.raises(ValueError, match="Do not combine --scope-file"):
        _validate_standardize_args(Namespace(mode='apply', dir=None, file_list=str(file_list),
                                              scope_file=str(scope_file), output_dir=None))


def test_validate_standardize_args_output_dir_must_exist(tmp_path):
    with pytest.raises(ValueError, match="Invalid --output-dir"):
        _validate_standardize_args(Namespace(mode='live', dir=str(tmp_path), file_list=None,
                                              scope_file=None, output_dir='/does/not/exist'))


def test_validate_standardize_args_live_valid(tmp_path):
    _validate_standardize_args(Namespace(mode='live', dir=str(tmp_path), file_list=None,
                                          scope_file=None, output_dir=str(tmp_path)))

################################################################################
### run: mode dispatch
################################################################################

def _dispatch_args(tmp_path, mode, library_type, **overrides):
    """A valid Namespace for run()'s own _validate_standardize_args pass."""
    fields = {
        'mode': mode, 'library_type': library_type,
        'dir': str(tmp_path), 'file_list': None,
        'scope_file': None, 'output_dir': str(tmp_path),
    }
    fields.update(overrides)
    return Namespace(**fields)


def test_run_dispatches_classical_dry_run(tmp_path, mocker):
    # standardize.py's own top-level `import standardize_classical`
    # resolves the bare module name, not the src.-qualified one tests
    # otherwise import from -- pythonpath=src means the two are distinct
    # module objects, so the patch target has to match the one
    # standardize.py actually imported.
    run_dry_run = mocker.patch('standardize_classical.run_dry_run')
    run(_dispatch_args(tmp_path, 'dry-run', 'classical'))
    run_dry_run.assert_called_once()


def test_run_dispatches_classical_apply(tmp_path, mocker):
    run_apply = mocker.patch('standardize_classical.run_apply')
    file_list = tmp_path / "x.csv"
    file_list.write_text("path,type,status\n")
    args = _dispatch_args(tmp_path, 'apply', 'classical', dir=None,
                           file_list=str(file_list), output_dir=None)
    run(args)
    run_apply.assert_called_once_with(args)


def test_run_dispatches_classical_live(tmp_path, mocker):
    run_live = mocker.patch('standardize_classical.run_live')
    args = _dispatch_args(tmp_path, 'live', 'classical')
    run(args)
    run_live.assert_called_once_with(args)


def test_run_dispatches_popular_dry_run(tmp_path, mocker):
    run_dry_run = mocker.patch('standardize_popular.run_dry_run')
    run(_dispatch_args(tmp_path, 'dry-run', 'popular'))
    run_dry_run.assert_called_once()


def test_run_dispatches_popular_apply(tmp_path, mocker):
    run_apply = mocker.patch('standardize_popular.run_apply')
    file_list = tmp_path / "x.csv"
    file_list.write_text("path,type,status\n")
    args = _dispatch_args(tmp_path, 'apply', 'popular', dir=None,
                           file_list=str(file_list), output_dir=None)
    run(args)
    run_apply.assert_called_once_with(args)


def test_run_dispatches_popular_live(tmp_path, mocker):
    run_live = mocker.patch('standardize_popular.run_live')
    args = _dispatch_args(tmp_path, 'live', 'popular')
    run(args)
    run_live.assert_called_once_with(args)
