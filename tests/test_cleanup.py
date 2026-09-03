################################################################################
### test_cleanup.py
### Copyright (c) 2026, Joshua J Hamilton
################################################################################

################################################################################
### Import packages
################################################################################

import csv
from argparse import Namespace

from mutagen.flac import Padding

from src.cleanup import (
    apply_padding_repair,
    apply_tag_actions,
    find_disallowed_tags,
    find_missing_padding,
    run,
    write_padding_report,
    write_tag_report,
)
from src.schema import get_schema

################################################################################
### Helpers
################################################################################

class FakeAudio:
    """Minimal stand-in for mutagen FLAC for find_disallowed_tags / apply_tag_actions."""

    def __init__(self, tags, metadata_blocks=None):
        self.tags = tags
        self.metadata_blocks = metadata_blocks if metadata_blocks is not None else []

    def __setitem__(self, key, value):
        self.tags[key] = value

    def delete(self):
        self.tags = {}

    def save(self):
        if not any(isinstance(block, Padding) for block in self.metadata_blocks):
            self.metadata_blocks.append(Padding())

################################################################################
### find_disallowed_tags
################################################################################

def test_find_disallowed_tags_flags_unrecognized(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'Album': ['Test Album'], 'ENCODER': ['some ripper']})
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    actions, errors = find_disallowed_tags(str(tmp_path), get_schema('classical'))

    assert errors == []
    assert actions == [{'path': str(track), 'tag': 'ENCODER'}]


def test_find_disallowed_tags_case_insensitive_keeps_allowed(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'album': ['Test Album']})
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    actions, errors = find_disallowed_tags(str(tmp_path), get_schema('classical'))

    assert errors == []
    assert actions == []

################################################################################
### write_tag_report
################################################################################

def test_write_tag_report_writes_csv(tmp_path):
    actions = [{'path': '/a/track.flac', 'tag': 'ENCODER'}]
    write_tag_report(actions, str(tmp_path))

    with open(tmp_path / "tags.csv", newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert rows == [{'path': '/a/track.flac', 'tag': 'ENCODER'}]

################################################################################
### apply_tag_actions
################################################################################

def test_apply_tag_actions_removes_disallowed_keeps_allowed(mocker):
    audio = FakeAudio({'Album': ['Keep'], 'ENCODER': ['Remove me']})
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    errors = apply_tag_actions([{'path': 'somepath.flac', 'tag': 'ENCODER'}])

    assert errors == []
    assert audio.tags == {'Album': ['Keep']}

################################################################################
### run
################################################################################

def test_run_dry_run_writes_tags_csv_without_modifying(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'Album': ['Keep'], 'ENCODER': ['Remove me']})
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    run(Namespace(dir=str(tmp_path), dry_run=True, library_type='classical'))

    with open(tmp_path / "tags.csv", newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert rows == [{'path': str(track), 'tag': 'ENCODER'}]
    assert audio.tags == {'Album': ['Keep'], 'ENCODER': ['Remove me']}


def test_run_live_removes_disallowed_tags(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'Album': ['Keep'], 'ENCODER': ['Remove me']})
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    run(Namespace(dir=str(tmp_path), dry_run=False, library_type='classical'))

    assert audio.tags == {'Album': ['Keep']}


def test_find_disallowed_tags_popular_strips_compilation_and_replaygain(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({
        'ARTIST': ['Cropper, Steve'],
        'ALBUMARTIST': ['Cropper, Steve and Felix Cavaliere'],
        'ALBUM': ['Nudge It Up a Notch'],
        'COMPILATION': ['0'],
        'REPLAYGAIN_TRACK_GAIN': ['-4.79 dB'],
    })
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    actions, errors = find_disallowed_tags(str(tmp_path), get_schema('popular'))

    assert errors == []
    flagged = {a['tag'] for a in actions}
    assert flagged == {'COMPILATION', 'REPLAYGAIN_TRACK_GAIN'}


def test_run_popular_removes_only_disallowed_tags(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({
        'ARTIST': ['Cropper, Steve'],
        'ALBUMARTIST': ['Cropper, Steve and Felix Cavaliere'],
        'ALBUM': ['Nudge It Up a Notch'],
        'DATE': ['2008'],
        'COMPILATION': ['0'],
        'REPLAYGAIN_TRACK_GAIN': ['-4.79 dB'],
    })
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    run(Namespace(dir=str(tmp_path), dry_run=False, library_type='popular'))

    assert audio.tags == {
        'ARTIST': ['Cropper, Steve'],
        'ALBUMARTIST': ['Cropper, Steve and Felix Cavaliere'],
        'ALBUM': ['Nudge It Up a Notch'],
        'DATE': ['2008'],
    }


def test_run_does_not_write_missing_files_report(tmp_path, mocker):
    # The missing LOG/CUE report was removed: albums added from streaming
    # sources have no LOG or CUE file, so the report was just noise.
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'Album': ['Keep']})
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    run(Namespace(dir=str(tmp_path), dry_run=True, library_type='classical'))
    assert not (tmp_path / "missing.csv").exists()

    run(Namespace(dir=str(tmp_path), dry_run=False, library_type='classical'))
    assert not (tmp_path / "missing.csv").exists()

################################################################################
### find_missing_padding
################################################################################

def test_find_missing_padding_flags_file_with_no_padding_block(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'Album': ['Test Album']}, metadata_blocks=[])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    paths, errors = find_missing_padding(str(tmp_path))

    assert errors == []
    assert paths == [str(track)]


def test_find_missing_padding_skips_file_with_padding_block(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'Album': ['Test Album']}, metadata_blocks=[Padding()])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    paths, errors = find_missing_padding(str(tmp_path))

    assert errors == []
    assert paths == []

################################################################################
### write_padding_report
################################################################################

def test_write_padding_report_writes_csv(tmp_path):
    write_padding_report(['/a/track.flac'], str(tmp_path))

    with open(tmp_path / "padding.csv", newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert rows == [{'path': '/a/track.flac'}]

################################################################################
### apply_padding_repair
################################################################################

def test_apply_padding_repair_saves_and_adds_padding_block(mocker):
    audio = FakeAudio({'Album': ['Test Album']}, metadata_blocks=[])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    errors = apply_padding_repair(['somepath.flac'])

    assert errors == []
    assert any(isinstance(block, Padding) for block in audio.metadata_blocks)

################################################################################
### run: padding repair integration
################################################################################

def test_run_dry_run_writes_padding_csv_without_modifying(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'Album': ['Keep']}, metadata_blocks=[])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    run(Namespace(dir=str(tmp_path), dry_run=True, library_type='classical'))

    with open(tmp_path / "padding.csv", newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert rows == [{'path': str(track)}]
    assert audio.metadata_blocks == []


def test_run_live_adds_padding_block_when_missing(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'Album': ['Keep']}, metadata_blocks=[])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    run(Namespace(dir=str(tmp_path), dry_run=False, library_type='classical'))

    assert any(isinstance(block, Padding) for block in audio.metadata_blocks)


def test_run_live_leaves_existing_padding_block_untouched(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    padding_block = Padding()
    audio = FakeAudio({'Album': ['Keep']}, metadata_blocks=[padding_block])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    run(Namespace(dir=str(tmp_path), dry_run=False, library_type='classical'))

    with open(tmp_path / "padding.csv", newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert rows == []
    assert audio.metadata_blocks == [padding_block]
