################################################################################
### test_lossy_convert.py
### Copyright (c) 2026, Joshua J Hamilton
### Tests for src/lossy_convert.py. Most tests replace ffmpeg and the length
### check; one test encodes a real FLAC file when ffmpeg has the LAME encoder.
################################################################################

################################################################################
### Import packages
################################################################################

import subprocess
from pathlib import Path

import mutagen.id3
import pytest

from src import lossy_convert
from src.lossy_convert import (
    TEMP_SUFFIX,
    TrackTask,
    build_ffmpeg_command,
    check_encoder,
    convert_album,
    convert_track,
    find_extras,
    find_flac_files,
    temporary_path,
)

################################################################################
### Builders
################################################################################

@pytest.fixture
def roots(tmp_path):
    lossless, lossy = tmp_path / 'Lossless', tmp_path / 'Lossy'
    lossless.mkdir()
    lossy.mkdir()
    return lossless, lossy


def touch(path: Path, content: bytes = b'') -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


@pytest.fixture
def fake_ffmpeg(monkeypatch):
    """ffmpeg writes its output file; every length matches. Returns the list of commands run."""
    commands = []

    def fake_run(command, **kwargs):
        commands.append(command)
        Path(command[-1]).write_bytes(b'mp3')
        return subprocess.CompletedProcess(command, 0, stdout='', stderr='')

    monkeypatch.setattr(lossy_convert.subprocess, 'run', fake_run)
    monkeypatch.setattr(lossy_convert, 'lengths_match', lambda source, candidate: True)
    return commands

################################################################################
### Small functions
################################################################################

def test_temporary_path_is_short_and_stays_in_the_folder(tmp_path):
    destination = tmp_path / ('01 - ' + 'x' * 240 + '.mp3')
    temporary = temporary_path(destination)
    assert temporary.parent == tmp_path
    assert temporary.name.endswith(TEMP_SUFFIX) and len(temporary.name) < 40
    assert temporary_path(destination) == temporary

def test_ffmpeg_command_writes_v0_with_tags_and_no_cover_art(tmp_path):
    command = build_ffmpeg_command(tmp_path / 'a.flac', tmp_path / 'tmp')
    assert command[command.index('-q:a') + 1] == '0'
    assert command[command.index('-map') + 1] == '0:a:0'
    assert command[command.index('-write_id3v1') + 1] == '0'
    assert command[-1] == str(tmp_path / 'tmp')

def test_find_flac_files_includes_disc_folders(roots):
    lossless, _ = roots
    touch(lossless / 'A' / 'Disc 1' / '01 - x.flac')
    touch(lossless / 'A' / 'Disc 2' / '01 - y.FLAC')
    touch(lossless / 'A' / 'cover.jpg')
    assert [path.name for path in find_flac_files(lossless / 'A')] == ['01 - x.flac', '01 - y.FLAC']

def test_find_extras_finds_the_files_the_lossy_library_keeps(roots):
    lossless, _ = roots
    for name in ['Booklet.pdf', 'README.txt', 'Setlist Info.txt', 'notes.txt', 'a.cue']:
        touch(lossless / 'A' / name)
    assert [path.name for path in find_extras(lossless / 'A')] == ['Booklet.pdf', 'README.txt', 'Setlist Info.txt']

################################################################################
### Convert a track
################################################################################

def test_convert_track_writes_the_mp3_under_its_final_name(tmp_path, fake_ffmpeg):
    task = TrackTask(tmp_path / 'a.flac', tmp_path / 'out' / 'a.mp3')
    _, outcome, reason = convert_track(task)
    assert (outcome, reason) == ('converted', '')
    assert task.destination.read_bytes() == b'mp3'
    assert [path.name for path in task.destination.parent.iterdir()] == ['a.mp3']

def test_convert_track_keeps_a_finished_mp3(tmp_path, fake_ffmpeg):
    destination = touch(tmp_path / 'a.mp3', b'old')
    _, outcome, _ = convert_track(TrackTask(tmp_path / 'a.flac', destination))
    assert outcome == 'skipped'
    assert destination.read_bytes() == b'old' and fake_ffmpeg == []

def test_convert_track_does_not_overwrite_an_mp3_of_the_wrong_length(tmp_path, fake_ffmpeg, monkeypatch):
    monkeypatch.setattr(lossy_convert, 'lengths_match', lambda source, candidate: False)
    destination = touch(tmp_path / 'a.mp3', b'old')
    _, outcome, reason = convert_track(TrackTask(tmp_path / 'a.flac', destination))
    assert outcome == 'failed' and 'not overwritten' in reason
    assert destination.read_bytes() == b'old'

def test_convert_track_reports_an_ffmpeg_failure_and_leaves_no_temporary_file(tmp_path, monkeypatch):
    def failing_run(command, **kwargs):
        Path(command[-1]).write_bytes(b'half')
        return subprocess.CompletedProcess(command, 1, stdout='', stderr='\nBad file\nmore')
    monkeypatch.setattr(lossy_convert.subprocess, 'run', failing_run)
    task = TrackTask(tmp_path / 'a.flac', tmp_path / 'a.mp3')
    _, outcome, reason = convert_track(task)
    assert outcome == 'failed' and 'Bad file' in reason
    assert list(tmp_path.iterdir()) == []

def test_convert_track_discards_an_mp3_of_the_wrong_length(tmp_path, fake_ffmpeg, monkeypatch):
    monkeypatch.setattr(lossy_convert, 'lengths_match', lambda source, candidate: False)
    task = TrackTask(tmp_path / 'a.flac', tmp_path / 'a.mp3')
    _, outcome, _ = convert_track(task)
    assert outcome == 'failed'
    assert list(tmp_path.iterdir()) == []

################################################################################
### Convert an album
################################################################################

def test_convert_album_keeps_the_path_disc_folders_and_extras(roots, fake_ffmpeg):
    lossless, lossy = roots
    album = lossless / 'Rock' / 'Rock' / 'Yes' / '[1971] Album'
    touch(album / 'Disc 1' / '01 - A.flac')
    touch(album / 'Disc 2' / '01 - B.flac')
    touch(album / 'Booklet.pdf', b'pdf')
    result = convert_album(album, lossless, lossy, jobs=2)

    destination = lossy / 'Rock' / 'Rock' / 'Yes' / '[1971] Album'
    assert sorted(path.relative_to(destination).as_posix() for path in destination.rglob('*') if path.is_file()) == [
        'Booklet.pdf', 'Disc 1/01 - A.mp3', 'Disc 2/01 - B.mp3',
    ]
    assert result.complete
    assert (result.tracks_converted, result.tracks_skipped, result.extras_copied) == (2, 0, 1)
    assert sorted(result.mp3_paths) == [str(destination / 'Disc 1' / '01 - A.mp3'), str(destination / 'Disc 2' / '01 - B.mp3')]

def test_convert_album_a_second_time_skips_the_finished_tracks(roots, fake_ffmpeg):
    lossless, lossy = roots
    album = lossless / 'A' / 'B' / 'C' / 'D'
    touch(album / '01 - A.flac')
    convert_album(album, lossless, lossy)
    again = convert_album(album, lossless, lossy)
    assert (again.tracks_converted, again.tracks_skipped, again.extras_copied) == (0, 1, 0)
    assert again.complete and len(fake_ffmpeg) == 1

def test_convert_album_removes_a_leftover_temporary_file(roots, fake_ffmpeg):
    lossless, lossy = roots
    album = lossless / 'A' / 'B' / 'C' / 'D'
    touch(album / '01 - A.flac')
    leftover = touch(lossy / 'A' / 'B' / 'C' / 'D' / f'.0123456789abcdef{TEMP_SUFFIX}', b'half')
    result = convert_album(album, lossless, lossy)
    assert result.complete and not leftover.exists()

def test_convert_album_with_a_failed_track_is_not_complete(roots, monkeypatch):
    lossless, lossy = roots
    album = lossless / 'A' / 'B' / 'C' / 'D'
    touch(album / '01 - A.flac')
    monkeypatch.setattr(
        lossy_convert.subprocess, 'run',
        lambda command, **kwargs: subprocess.CompletedProcess(command, 1, stdout='', stderr='boom'),
    )
    result = convert_album(album, lossless, lossy)
    assert not result.complete and result.tracks_failed == 1 and 'boom' in result.notes[0]
    assert result.mp3_paths == []

def test_convert_album_refuses_an_album_outside_the_lossless_root(roots, tmp_path):
    lossless, lossy = roots
    result = convert_album(tmp_path / 'Elsewhere', lossless, lossy)
    assert not result.complete and 'not inside' in result.notes[0]

def test_convert_album_without_flac_files_is_not_complete(roots):
    lossless, lossy = roots
    (lossless / 'A' / 'B' / 'C' / 'D').mkdir(parents=True)
    result = convert_album(lossless / 'A' / 'B' / 'C' / 'D', lossless, lossy)
    assert not result.complete and result.notes == ['no FLAC files found']

################################################################################
### Real ffmpeg
################################################################################

@pytest.mark.skipif(check_encoder() is not None, reason='ffmpeg with libmp3lame is not installed')
def test_convert_album_with_the_real_encoder_carries_the_tags(roots):
    lossless, lossy = roots
    album = lossless / 'A' / 'B' / 'C' / 'D'
    album.mkdir(parents=True)
    flac = album / '01 - Tone.flac'
    subprocess.run(
        ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=2',
         '-metadata', 'TITLE=Tone', '-metadata', 'ARTIST=Tester', str(flac)],
        check=True,
    )
    result = convert_album(album, lossless, lossy)
    assert result.complete
    tag = mutagen.id3.ID3(lossy / 'A' / 'B' / 'C' / 'D' / '01 - Tone.mp3')
    assert str(tag['TIT2']) == 'Tone' and str(tag['TPE1']) == 'Tester'
