################################################################################
### test_convert_flac_to_flac.py
### Copyright (c) 2026, Joshua J Hamilton
### Unit tests for convert_flac_to_flac's report names and report folder. FLAC reads and
### sox calls are mocked; the FLAC files are placeholders in a temporary
### folder.
################################################################################

################################################################################
### Import packages
################################################################################

import csv
from argparse import Namespace

import pytest

from src.convert_flac_to_flac import (
    CONVERT_REPORT,
    ERROR_REPORT,
    FAILURE_REPORT,
    WARNING_REPORT,
    resolve_output_dir,
    run,
)

################################################################################
### Helpers
################################################################################

def _popular_library(tmp_path):
    """A popular library root with three placeholder FLACs in one album."""
    root = tmp_path / "Lossless"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1959] Kind of Blue"
    album.mkdir(parents=True)
    paths = {}
    for name in ("hires", "cd", "broken"):
        path = album / f"{name}.flac"
        path.write_bytes(b"x" * 100)
        paths[name] = str(path)
    return root, paths


def _mock_metadata(mocker, paths):
    """check_flac_metadata: one 24/96 file, one 16/44.1 file, one unreadable."""
    metadata = {paths['hires']: (24, 96000), paths['cd']: (16, 44100), paths['broken']: None}
    mocker.patch('src.convert_flac_to_flac.check_flac_metadata', side_effect=lambda path: metadata[path])


def _args(**overrides):
    fields = {'library_type': 'popular', 'dir': None, 'file_list': None, 'dry_run': False,
              'overwrite': False, 'output_dir': None}
    fields.update(overrides)
    return Namespace(**fields)


def _rows(path):
    with open(path, newline='', encoding='utf-8-sig') as f:
        return list(csv.reader(f))

################################################################################
### resolve_output_dir
################################################################################

def test_resolve_output_dir_prefers_output_dir(tmp_path):
    assert resolve_output_dir(_args(dir=str(tmp_path), output_dir='/reports')) == '/reports'


def test_resolve_output_dir_finds_the_popular_library_root_from_dir(tmp_path):
    root, _paths = _popular_library(tmp_path)
    assert resolve_output_dir(_args(dir=str(root / "Jazz" / "Bebop"))) == str(root)


def test_resolve_output_dir_classical_is_dir_itself(tmp_path):
    album = tmp_path / "Lossless-Classical" / "Some Album"
    album.mkdir(parents=True)
    assert resolve_output_dir(_args(library_type='classical', dir=str(album))) == str(album)


def test_resolve_output_dir_with_only_a_file_list_is_its_folder(tmp_path):
    file_list = tmp_path / "lists" / "convert.csv"
    file_list.parent.mkdir()
    file_list.write_text("file_path,bit_depth,sample_rate\n")
    assert resolve_output_dir(_args(file_list=str(file_list))) == str(tmp_path / "lists")

################################################################################
### run: report names
################################################################################

def test_run_dry_run_writes_convert_and_failure_reports_to_the_library_root(tmp_path, mocker):
    root, paths = _popular_library(tmp_path)
    _mock_metadata(mocker, paths)

    run(_args(dir=str(root / "Jazz"), dry_run=True))

    assert _rows(root / CONVERT_REPORT) == [
        ['file_path', 'bit_depth', 'sample_rate'], [paths['hires'], '24', '96000'],
    ]
    assert _rows(root / FAILURE_REPORT) == [['file_path'], [paths['broken']]]
    assert not (root / "Jazz" / "convert.csv").exists()
    assert not (root / "failure.csv").exists()


def test_run_dry_run_writes_to_output_dir(tmp_path, mocker):
    root, paths = _popular_library(tmp_path)
    _mock_metadata(mocker, paths)
    reports = tmp_path / "reports"
    reports.mkdir()

    run(_args(dir=str(root), dry_run=True, output_dir=str(reports)))

    assert sorted(p.name for p in reports.iterdir()) == [CONVERT_REPORT, FAILURE_REPORT]
    assert not (root / CONVERT_REPORT).exists()


def test_run_live_writes_error_and_warning_reports(tmp_path, mocker):
    root, paths = _popular_library(tmp_path)
    extra = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1959] Kind of Blue" / "loud.flac"
    extra.write_bytes(b"x" * 100)
    file_list = tmp_path / "convert.csv"
    with open(file_list, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['file_path', 'bit_depth', 'sample_rate'])
        writer.writerow([paths['hires'], 24, 96000])
        writer.writerow([str(extra), 24, 96000])

    def fake_convert(file_path, output_path):
        if file_path == paths['hires']:
            return "sox FAIL", None
        with open(output_path, 'wb') as f:
            f.write(b"y" * 50)
        return None, "dither clipped 3 samples"

    mocker.patch('src.convert_flac_to_flac.convert_flac', side_effect=fake_convert)

    run(_args(file_list=str(file_list)))

    assert _rows(tmp_path / ERROR_REPORT) == [['file_path', 'error'], [paths['hires'], 'sox FAIL']]
    assert _rows(tmp_path / WARNING_REPORT) == [
        ['file_path', 'warning'], [str(extra), 'dither clipped 3 samples'],
    ]
    assert not (tmp_path / "errors.csv").exists()
    assert not (tmp_path / "warnings.csv").exists()


def test_run_replaces_stale_reports_with_empty_ones(tmp_path, mocker):
    root = tmp_path / "Lossless"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1959] Kind of Blue"
    album.mkdir(parents=True)
    track = album / "01.flac"
    track.write_bytes(b"x" * 100)
    for name in (FAILURE_REPORT, ERROR_REPORT, WARNING_REPORT):
        (root / name).write_text("a row from an earlier run\n")
    mocker.patch('src.convert_flac_to_flac.check_flac_metadata', return_value=(24, 96000))

    def fake_convert(file_path, output_path):
        with open(output_path, 'wb') as f:
            f.write(b"y" * 50)
        return None, None

    mocker.patch('src.convert_flac_to_flac.convert_flac', side_effect=fake_convert)

    run(_args(dir=str(root)))

    assert _rows(root / FAILURE_REPORT) == [['file_path']]
    assert _rows(root / ERROR_REPORT) == [['file_path', 'error']]
    assert _rows(root / WARNING_REPORT) == [['file_path', 'warning']]


def test_run_dry_run_leaves_error_and_warning_reports_alone(tmp_path, mocker):
    # A dry run converts nothing, so it has no errors or warnings to report;
    # the reports of the last run that converted stay.
    root, paths = _popular_library(tmp_path)
    _mock_metadata(mocker, paths)
    (root / ERROR_REPORT).write_text("file_path,error\nx,sox FAIL\n")

    run(_args(dir=str(root), dry_run=True))

    assert (root / ERROR_REPORT).read_text() == "file_path,error\nx,sox FAIL\n"
    assert not (root / WARNING_REPORT).exists()


@pytest.mark.parametrize('overwrite', [False, True])
@pytest.mark.parametrize('sox_fails', [False, True])
def test_run_never_writes_over_an_uppercase_extension_input(tmp_path, mocker, overwrite, sox_fails):
    # A .FLAC input once became its own output path: sox wrote over it, and
    # the cleanup after an error deleted it.
    album = tmp_path / "Lossless.flac files"
    album.mkdir()
    track = album / "01.FLAC"
    track.write_bytes(b"x" * 100)
    mocker.patch('src.convert_flac_to_flac.check_flac_metadata', return_value=(24, 96000))
    outputs = []

    def fake_convert(file_path, output_path):
        outputs.append(output_path)
        with open(output_path, 'wb') as f:
            f.write(b"y" * 50)
        return ("sox FAIL" if sox_fails else None), None

    mocker.patch('src.convert_flac_to_flac.convert_flac', side_effect=fake_convert)

    run(_args(library_type='classical', dir=str(album), overwrite=overwrite))

    assert outputs == [str(album / "01_converted.flac")]
    replaced = overwrite and not sox_fails
    assert track.read_bytes() == (b"y" * 50 if replaced else b"x" * 100)
    assert (album / "01_converted.flac").exists() == (not overwrite and not sox_fails)
