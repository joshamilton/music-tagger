################################################################################
### test_convert_flac_to_mp3.py
### Copyright (c) 2026, Joshua J Hamilton
### Tests for src/convert_flac_to_mp3.py. Most tests replace ffmpeg and the
### length check; the last one runs the real encoder.
################################################################################

################################################################################
### Import packages
################################################################################

import csv
import shutil
from argparse import Namespace
from pathlib import Path

import pytest
from mutagen.mp3 import MP3

from src import convert_flac_to_mp3
from src.convert_flac_to_mp3 import DRY_RUN_REPORT, ERROR_REPORT, read_file_list, run

SAMPLE_FLAC = Path(__file__).parent / 'fixtures' / 'sample.flac'

################################################################################
### Helpers
################################################################################

def _album(tmp_path, *names):
    """A folder of placeholder FLAC files."""
    album = tmp_path / 'album'
    album.mkdir()
    for name in names:
        (album / name).write_bytes(b'flac')
    return album


def _args(**overrides):
    fields = {'library_type': 'classical', 'dir': None, 'file_list': None, 'dry_run': False,
              'overwrite': False, 'output_dir': None, 'jobs': 2}
    fields.update(overrides)
    return Namespace(**fields)


def _rows(path):
    with open(path, newline='', encoding='utf-8-sig') as f:
        return list(csv.reader(f))


@pytest.fixture
def fake_encoder(monkeypatch):
    """ffmpeg that writes a placeholder, and fails for a source named bad*."""
    lossy = convert_flac_to_mp3.lossy_convert

    def fake_run(command, **_kwargs):
        source = Path(command[command.index('-i') + 1])
        if source.name.startswith('bad'):
            return Namespace(returncode=1, stderr='invalid residual')
        Path(command[-1]).write_bytes(b'mp3')
        return Namespace(returncode=0, stderr='')

    monkeypatch.setattr(lossy, 'check_encoder', lambda: None)
    monkeypatch.setattr(lossy.subprocess, 'run', fake_run)
    monkeypatch.setattr(lossy, 'lengths_match', lambda source, candidate: True)

################################################################################
### Tests
################################################################################

def test_run_writes_each_mp3_next_to_its_flac_and_keeps_the_flac(tmp_path, fake_encoder):
    album = _album(tmp_path, '01.flac', '02.FLAC')

    run(_args(dir=str(album)))

    assert sorted(p.name for p in album.glob('*.*')) == [
        '01.flac', '01.mp3', '02.FLAC', '02.mp3', ERROR_REPORT,
    ]
    assert _rows(album / ERROR_REPORT) == [['file_path', 'error']]


def test_run_dry_run_writes_only_the_report_even_with_overwrite(tmp_path):
    album = _album(tmp_path, '01.flac', '02.flac')
    (album / '02.mp3').write_bytes(b'mp3')

    run(_args(dir=str(album), dry_run=True, overwrite=True))

    assert _rows(album / DRY_RUN_REPORT)[1:] == [
        [str(album / '01.flac'), str(album / '01.mp3'), 'convert'],
        [str(album / '02.flac'), str(album / '02.mp3'), 'exists'],
    ]
    assert (album / '01.flac').exists() and (album / '02.flac').exists()
    assert not (album / '01.mp3').exists()


def test_run_overwrite_deletes_only_flacs_with_a_finished_mp3(tmp_path, fake_encoder):
    album = _album(tmp_path, '01.flac', '02.flac', 'bad.flac')
    (album / '02.mp3').write_bytes(b'mp3')

    with pytest.raises(RuntimeError):
        run(_args(dir=str(album), overwrite=True))

    assert sorted(p.name for p in album.glob('*.*')) == ['01.mp3', '02.mp3', 'bad.flac', ERROR_REPORT]
    assert _rows(album / ERROR_REPORT)[1] == [str(album / 'bad.flac'), 'ffmpeg failed: invalid residual']


def test_run_keeps_the_flac_when_an_existing_mp3_has_the_wrong_length(tmp_path, fake_encoder, monkeypatch):
    album = _album(tmp_path, '01.flac')
    (album / '01.mp3').write_bytes(b'short')
    monkeypatch.setattr(convert_flac_to_mp3.lossy_convert, 'lengths_match', lambda source, candidate: False)

    with pytest.raises(RuntimeError):
        run(_args(dir=str(album), overwrite=True))

    assert (album / '01.flac').exists()
    assert (album / '01.mp3').read_bytes() == b'short'


def test_run_with_a_file_list_converts_a_repeated_path_once(tmp_path, fake_encoder):
    album = _album(tmp_path, '01.flac', '02.flac')
    file_list = tmp_path / 'list.csv'
    file_list.write_text(f"file_path,bit_depth\n{album / '01.flac'},24\n{album / '01.flac'},24\n")

    run(_args(file_list=str(file_list), overwrite=True))

    assert sorted(p.name for p in album.iterdir()) == ['01.mp3', '02.flac']


@pytest.mark.parametrize('text', ['path\nx.flac\n', 'file_path\nx.mp3\n', 'file_path\n\n,\n'])
def test_read_file_list_refuses_a_missing_column_or_a_non_flac_path(tmp_path, text):
    file_list = tmp_path / 'list.csv'
    file_list.write_text(text)

    with pytest.raises(ValueError):
        read_file_list(str(file_list))


@pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='ffmpeg is not installed')
def test_run_with_the_real_encoder_makes_a_readable_mp3(tmp_path):
    album = tmp_path / 'album'
    album.mkdir()
    shutil.copy(SAMPLE_FLAC, album / '01.flac')

    run(_args(dir=str(album), overwrite=True))

    assert MP3(album / '01.mp3').info.length > 0
    assert not (album / '01.flac').exists()
