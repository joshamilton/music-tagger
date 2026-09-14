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
    apply_flac_fixes,
    discover_files,
    run,
    scan_flac_files,
    write_padding_report,
    write_tag_report,
)
from src.schema import get_schema

################################################################################
### Helpers
################################################################################

class FakeAudio:
    """Minimal stand-in for mutagen FLAC for scan_flac_files / apply_flac_fixes."""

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
### scan_flac_files
################################################################################

def test_scan_flac_files_flags_unrecognized_tag(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'Album': ['Test Album'], 'ENCODER': ['some ripper']}, metadata_blocks=[Padding()])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    tag_actions, padding_paths, errors = scan_flac_files([str(track)], get_schema('classical'))

    assert errors == []
    assert tag_actions == [{'path': str(track), 'tag': 'ENCODER'}]
    assert padding_paths == []


def test_scan_flac_files_case_insensitive_keeps_allowed(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'album': ['Test Album']}, metadata_blocks=[Padding()])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    tag_actions, padding_paths, errors = scan_flac_files([str(track)], get_schema('classical'))

    assert errors == []
    assert tag_actions == []


def test_scan_flac_files_popular_strips_compilation_and_replaygain(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({
        'ARTIST': ['Cropper, Steve'],
        'ALBUMARTIST': ['Cropper, Steve and Felix Cavaliere'],
        'ALBUM': ['Nudge It Up a Notch'],
        'COMPILATION': ['0'],
        'REPLAYGAIN_TRACK_GAIN': ['-4.79 dB'],
    }, metadata_blocks=[Padding()])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    tag_actions, padding_paths, errors = scan_flac_files([str(track)], get_schema('popular'))

    assert errors == []
    flagged = {a['tag'] for a in tag_actions}
    assert flagged == {'COMPILATION', 'REPLAYGAIN_TRACK_GAIN'}


def test_scan_flac_files_flags_missing_padding_block(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'Album': ['Test Album']}, metadata_blocks=[])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    tag_actions, padding_paths, errors = scan_flac_files([str(track)], get_schema('classical'))

    assert errors == []
    assert padding_paths == [str(track)]


def test_scan_flac_files_skips_file_with_padding_block(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'Album': ['Test Album']}, metadata_blocks=[Padding()])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    tag_actions, padding_paths, errors = scan_flac_files([str(track)], get_schema('classical'))

    assert errors == []
    assert padding_paths == []


def test_scan_flac_files_reports_open_failure(mocker):
    mocker.patch('src.cleanup.FLAC', side_effect=Exception("bad file"))

    tag_actions, padding_paths, errors = scan_flac_files(['somepath.flac'], get_schema('classical'))

    assert tag_actions == []
    assert padding_paths == []
    assert len(errors) == 1
    assert 'somepath.flac' in errors[0]

################################################################################
### write_tag_report / write_padding_report
################################################################################

def test_write_tag_report_writes_csv(tmp_path):
    actions = [{'path': '/a/track.flac', 'tag': 'ENCODER'}]
    write_tag_report(actions, str(tmp_path))

    with open(tmp_path / "tags.csv", newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert rows == [{'path': '/a/track.flac', 'tag': 'ENCODER'}]


def test_write_padding_report_writes_csv(tmp_path):
    write_padding_report(['/a/track.flac'], str(tmp_path))

    with open(tmp_path / "padding.csv", newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert rows == [{'path': '/a/track.flac'}]

################################################################################
### apply_flac_fixes
################################################################################

def test_apply_flac_fixes_removes_disallowed_tags(mocker):
    audio = FakeAudio({'Album': ['Keep'], 'ENCODER': ['Remove me']}, metadata_blocks=[Padding()])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    errors = apply_flac_fixes([{'path': 'somepath.flac', 'tag': 'ENCODER'}], [])

    assert errors == []
    assert audio.tags == {'Album': ['Keep']}


def test_apply_flac_fixes_adds_padding_block(mocker):
    audio = FakeAudio({'Album': ['Test Album']}, metadata_blocks=[])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    errors = apply_flac_fixes([], ['somepath.flac'])

    assert errors == []
    assert any(isinstance(block, Padding) for block in audio.metadata_blocks)


def test_apply_flac_fixes_removes_tags_and_adds_padding_in_one_save(mocker):
    audio = FakeAudio({'Album': ['Keep'], 'ENCODER': ['Remove me']}, metadata_blocks=[])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    errors = apply_flac_fixes(
        [{'path': 'somepath.flac', 'tag': 'ENCODER'}], ['somepath.flac'],
    )

    assert errors == []
    assert audio.tags == {'Album': ['Keep']}
    assert any(isinstance(block, Padding) for block in audio.metadata_blocks)


def test_apply_flac_fixes_reports_open_failure(mocker):
    mocker.patch('src.cleanup.FLAC', side_effect=Exception("bad file"))

    errors = apply_flac_fixes([], ['somepath.flac'])

    assert len(errors) == 1
    assert 'somepath.flac' in errors[0]

################################################################################
### run
################################################################################

def test_run_dry_run_writes_tags_csv_without_modifying(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'Album': ['Keep'], 'ENCODER': ['Remove me']}, metadata_blocks=[Padding()])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    run(Namespace(dir=str(tmp_path), dry_run=True, library_type='classical'))

    with open(tmp_path / "tags.csv", newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert rows == [{'path': str(track), 'tag': 'ENCODER'}]
    assert audio.tags == {'Album': ['Keep'], 'ENCODER': ['Remove me']}


def test_run_live_removes_disallowed_tags(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'Album': ['Keep'], 'ENCODER': ['Remove me']}, metadata_blocks=[Padding()])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    run(Namespace(dir=str(tmp_path), dry_run=False, library_type='classical'))

    assert audio.tags == {'Album': ['Keep']}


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
    }, metadata_blocks=[Padding()])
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
    audio = FakeAudio({'Album': ['Keep']}, metadata_blocks=[Padding()])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    run(Namespace(dir=str(tmp_path), dry_run=True, library_type='classical'))
    assert not (tmp_path / "missing.csv").exists()

    run(Namespace(dir=str(tmp_path), dry_run=False, library_type='classical'))
    assert not (tmp_path / "missing.csv").exists()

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

################################################################################
### run: --file-list / --file-list-out
################################################################################

def test_run_file_list_out_writes_discovered_paths(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'Album': ['Keep']}, metadata_blocks=[Padding()])
    mocker.patch('src.cleanup.FLAC', return_value=audio)
    out = tmp_path / "files.txt"

    run(Namespace(dir=str(tmp_path), dry_run=True, library_type='classical',
                  file_list=None, file_list_out=str(out)))

    assert out.read_text().strip().splitlines() == [str(track)]


def test_run_file_list_skips_discovery_and_uses_cached_paths(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'Album': ['Keep'], 'ENCODER': ['Remove me']}, metadata_blocks=[Padding()])
    mocker.patch('src.cleanup.FLAC', return_value=audio)
    file_list = tmp_path / "files.txt"
    file_list.write_text(f"{track}\n")

    run(Namespace(dir=str(tmp_path), dry_run=True, library_type='classical',
                  file_list=str(file_list), file_list_out=None))

    with open(tmp_path / "tags.csv", newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert rows == [{'path': str(track), 'tag': 'ENCODER'}]

################################################################################
### discover_files: Synology @eaDir exclusion
################################################################################

def test_discover_files_skips_synology_eadir(tmp_path):
    # Synology mirrors every indexed folder into a hidden @eaDir sibling
    # full of sidecar files (e.g. "Track.flac@SynoResource"); none of it is
    # library content and it must never be walked or reported as a delete
    # candidate.
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    eadir = tmp_path / "@eaDir"
    eadir.mkdir()
    (eadir / "01 - Track.flac@SynoResource").write_text("dummy")

    assert discover_files(str(tmp_path)) == [str(track)]


def test_run_dry_run_delete_report_excludes_synology_eadir(tmp_path):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    eadir = tmp_path / "@eaDir"
    eadir.mkdir()
    (eadir / "01 - Track.flac@SynoResource").write_text("dummy")

    run(Namespace(dir=str(tmp_path), dry_run=True, library_type='classical',
                  file_list=None, file_list_out=None))

    delete_report = (tmp_path / "delete.txt").read_text()
    assert "@eaDir" not in delete_report
