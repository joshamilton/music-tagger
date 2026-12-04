################################################################################
### test_cleanup.py
### Copyright (c) 2026, Joshua J Hamilton
################################################################################

################################################################################
### Import packages
################################################################################

import csv
import os
from argparse import Namespace

import mutagen.id3
import pytest
from mutagen.flac import Padding, Picture

from src.cleanup import (
    apply_flac_fixes,
    discover_files,
    run,
    scan_flac_files,
    write_padding_report,
    write_tag_report,
)
from src.schema import get_schema

from tests.conftest import POPULAR_FRAMES, make_mp3

################################################################################
### Helpers
################################################################################

def _front_cover():
    """A small front-cover picture block, as embedded by a ripper."""
    picture = Picture()
    picture.type = 3
    picture.mime = 'image/jpeg'
    picture.data = b'\xff\xd8\xff\xe0 fake jpeg'
    return picture


class FakeAudio:
    """Minimal stand-in for mutagen FLAC for scan_flac_files / apply_flac_fixes."""

    def __init__(self, tags, metadata_blocks=None, pictures=None):
        self.tags = tags
        self.metadata_blocks = metadata_blocks if metadata_blocks is not None else []
        self.pictures = pictures if pictures is not None else []

    def __setitem__(self, key, value):
        self.tags[key] = value

    def delete(self):
        self.tags = {}

    def clear_pictures(self):
        self.pictures = []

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
    assert tag_actions == [{'path': str(track), 'tag_type': 'Vorbis', 'tag': 'ENCODER'}]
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


def test_scan_flac_files_flags_embedded_picture(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'Album': ['Test Album']}, metadata_blocks=[Padding()], pictures=[_front_cover()])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    tag_actions, padding_paths, errors = scan_flac_files([str(track)], get_schema('popular'))

    assert errors == []
    assert tag_actions == [{'path': str(track), 'tag_type': 'Picture', 'tag': 'COVER_FRONT'}]


def test_scan_flac_files_no_picture_no_row(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio({'Album': ['Test Album']}, metadata_blocks=[Padding()])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    tag_actions, padding_paths, errors = scan_flac_files([str(track)], get_schema('popular'))

    assert errors == []
    assert tag_actions == []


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
    actions = [{'path': '/a/track.flac', 'tag_type': 'Vorbis', 'tag': 'ENCODER'}]
    write_tag_report(actions, str(tmp_path))

    with open(tmp_path / "cleanup_tags.csv", newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert rows == [{'path': '/a/track.flac', 'tag_type': 'Vorbis', 'tag': 'ENCODER'}]


def test_write_padding_report_writes_csv(tmp_path):
    write_padding_report(['/a/track.flac'], str(tmp_path))

    with open(tmp_path / "cleanup_padding.csv", newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert rows == [{'path': '/a/track.flac'}]

################################################################################
### apply_flac_fixes
################################################################################

def test_apply_flac_fixes_removes_disallowed_tags(mocker):
    audio = FakeAudio({'Album': ['Keep'], 'ENCODER': ['Remove me']}, metadata_blocks=[Padding()])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    errors = apply_flac_fixes([{'path': 'somepath.flac', 'tag_type': 'Vorbis', 'tag': 'ENCODER'}], [])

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
        [{'path': 'somepath.flac', 'tag_type': 'Vorbis', 'tag': 'ENCODER'}], ['somepath.flac'],
    )

    assert errors == []
    assert audio.tags == {'Album': ['Keep']}
    assert any(isinstance(block, Padding) for block in audio.metadata_blocks)


def test_apply_flac_fixes_removes_picture_and_keeps_tags_and_padding(mocker):
    padding = Padding()
    audio = FakeAudio({'Album': ['Keep']}, metadata_blocks=[padding], pictures=[_front_cover()])
    mocker.patch('src.cleanup.FLAC', return_value=audio)

    errors = apply_flac_fixes([{'path': 'somepath.flac', 'tag_type': 'Picture', 'tag': 'COVER_FRONT'}], [])

    assert errors == []
    assert audio.pictures == []
    assert audio.tags == {'Album': ['Keep']}
    assert audio.metadata_blocks == [padding]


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

    with open(tmp_path / "cleanup_tags.csv", newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert rows == [{'path': str(track), 'tag_type': 'Vorbis', 'tag': 'ENCODER'}]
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

    run(Namespace(dir=str(tmp_path), dry_run=False, library_type='popular', library_format='lossless'))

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

    with open(tmp_path / "cleanup_padding.csv", newline='', encoding='utf-8-sig') as f:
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

    with open(tmp_path / "cleanup_padding.csv", newline='', encoding='utf-8-sig') as f:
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

    with open(tmp_path / "cleanup_tags.csv", newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert rows == [{'path': str(track), 'tag_type': 'Vorbis', 'tag': 'ENCODER'}]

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

    delete_report = (tmp_path / "cleanup_delete.txt").read_text()
    assert "@eaDir" not in delete_report

################################################################################
### MP3 builders
################################################################################

def _junk_frames():
    return (
        mutagen.id3.APIC(encoding=3, mime='image/jpeg', type=3, desc='cover', data=b'jpeg'),
        mutagen.id3.TXXX(encoding=3, desc='replaygain_track_gain', text=['-4.79 dB']),
        mutagen.id3.COMM(encoding=3, lang='eng', desc='', text=['ripped by someone']),
    )


def _v2_frames(path):
    """Frame keys of the file's ID3v2 tag alone (no ID3v1 read-through), or None."""
    try:
        return sorted(mutagen.id3.ID3(path, load_v1=False).keys())
    except mutagen.id3.ID3NoHeaderError:
        return None


def _v2_text(path):
    """{frame id: first text value} of the file's ID3v2 tag alone."""
    tag = mutagen.id3.ID3(path, load_v1=False)
    return {key: str(tag[key].text[0]) for key in tag.keys()}


def _ends_in_id3v1(path):
    with open(path, 'rb') as f:
        return f.read()[-128:][:3] == b'TAG'


def _read_csv(path):
    with open(path, newline='', encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def _delete_report(output_dir):
    """Paths listed in cleanup_delete.txt (after its header line)."""
    lines = (output_dir / "cleanup_delete.txt").read_text().splitlines()
    return sorted(lines[1:])


def _lossy_args(dir_path, dry_run, **extra):
    return Namespace(dir=str(dir_path), dry_run=dry_run, library_type='popular',
                     library_format='lossy', **extra)

################################################################################
### run: allow-lists come from --library-format
################################################################################

def test_run_lossy_keeps_mp3_and_deletes_flac_cue_log(tmp_path):
    album = tmp_path / "Album"
    mp3 = make_mp3(album / "01 - Little Faces.mp3", POPULAR_FRAMES)
    for name in ("02 - Stray.flac", "Album.cue", "Album.log", "Scans.pdf", "README.txt", "Setlist Info.txt"):
        (album / name).write_text("x")

    run(_lossy_args(tmp_path, dry_run=False))

    assert sorted(os.listdir(album)) == ["01 - Little Faces.mp3", "README.txt", "Scans.pdf", "Setlist Info.txt"]
    assert os.path.exists(mp3)


def test_run_lossless_deletes_mp3(tmp_path, mocker):
    album = tmp_path / "Album"
    album.mkdir()
    (album / "01 - Track.flac").write_text("dummy")
    (album / "01 - Track.mp3").write_text("dummy")
    mocker.patch('src.cleanup.FLAC', return_value=FakeAudio({'ARTIST': ['A']}, metadata_blocks=[Padding()]))

    run(Namespace(dir=str(tmp_path), dry_run=True, library_type='popular', library_format='lossless'))

    assert _delete_report(tmp_path) == [str(album / "01 - Track.mp3")]


def test_run_classical_without_library_format_works_as_lossless(tmp_path, mocker):
    album = tmp_path / "Album"
    album.mkdir()
    (album / "01 - Track.flac").write_text("dummy")
    (album / "01 - Track.mp3").write_text("dummy")
    (album / "Album.cue").write_text("dummy")
    mocker.patch('src.cleanup.FLAC', return_value=FakeAudio({'Album': ['A']}, metadata_blocks=[Padding()]))

    run(Namespace(dir=str(tmp_path), dry_run=True, library_type='classical'))

    assert _delete_report(tmp_path) == [str(album / "01 - Track.mp3")]


def test_run_popular_without_library_format_raises(tmp_path):
    with pytest.raises(ValueError, match="--library-format is required with --library-type popular"):
        run(Namespace(dir=str(tmp_path), dry_run=True, library_type='popular'))


def test_run_classical_with_lossy_raises(tmp_path):
    with pytest.raises(ValueError, match="--library-type classical supports only --library-format lossless"):
        run(Namespace(dir=str(tmp_path), dry_run=True, library_type='classical', library_format='lossy'))


def test_run_lossy_renames_uppercase_mp3_and_scans_it(tmp_path):
    upper = make_mp3(tmp_path / "Album" / "01 - Little Faces.MP3", POPULAR_FRAMES, extra_frames=_junk_frames())

    run(_lossy_args(tmp_path, dry_run=False))

    lower = upper[:-4] + ".mp3"
    assert os.listdir(tmp_path / "Album") == ["01 - Little Faces.mp3"]
    assert _v2_frames(lower) == sorted(POPULAR_FRAMES)

################################################################################
### run: files directly in the library root are never deleted
################################################################################

def test_run_dry_run_never_lists_root_files_for_deletion(tmp_path, mocker):
    (tmp_path / "catalog-classical.db").write_text("db")
    (tmp_path / "Album").mkdir()
    (tmp_path / "Album" / "cover.jpg").write_text("x")
    mocker.patch('src.cleanup.FLAC', return_value=FakeAudio({}, metadata_blocks=[Padding()]))

    run(Namespace(dir=str(tmp_path), dry_run=True, library_type='classical'))

    assert _delete_report(tmp_path) == [str(tmp_path / "Album" / "cover.jpg")]


def test_run_live_keeps_root_files_and_its_own_reports(tmp_path):
    (tmp_path / "catalog-popular.db").write_text("db")
    (tmp_path / "catalog-popular.xlsx").write_text("xlsx")
    (tmp_path / "Album").mkdir()
    (tmp_path / "Album" / "cover.jpg").write_text("x")

    run(_lossy_args(tmp_path, dry_run=False))
    # A second run must not delete the reports the first run left in the root.
    run(_lossy_args(tmp_path, dry_run=False))

    assert (tmp_path / "catalog-popular.db").exists()
    assert (tmp_path / "catalog-popular.xlsx").exists()
    assert (tmp_path / "cleanup_delete.txt").exists()
    assert not (tmp_path / "Album" / "cover.jpg").exists()


def test_run_file_list_keeps_root_files(tmp_path):
    root_db = tmp_path / "catalog-popular.db"
    root_db.write_text("db")
    junk = tmp_path / "Album" / "cover.jpg"
    junk.parent.mkdir()
    junk.write_text("x")
    file_list = tmp_path / "Album" / "files.txt"
    file_list.write_text(f"{root_db}\n{junk}\n")

    run(_lossy_args(tmp_path, dry_run=False, file_list=str(file_list), file_list_out=None))

    assert root_db.exists()
    assert not junk.exists()


def test_run_popular_finds_root_above_a_super_genre_dir(tmp_path):
    # --dir is one Super-Genre folder; the root is its parent. Reports go to
    # the root, and a root file named in --file-list is still kept.
    library = tmp_path / "Lossy"
    super_genre = library / "Electronic"
    album = super_genre / "Electronic" / "Orb, The" / "[1991] The Orb's Adventures Beyond the Ultraworld"
    make_mp3(album / "01 - Little Fluffy Clouds.mp3", POPULAR_FRAMES)
    (super_genre / ".DS_Store").write_text("x")
    root_db = library / "catalog-lossy.db"
    root_db.write_text("db")
    file_list = tmp_path / "files.txt"
    file_list.write_text(f"{root_db}\n{super_genre / '.DS_Store'}\n")

    run(_lossy_args(super_genre, dry_run=False, file_list=str(file_list), file_list_out=None))

    assert root_db.exists()
    assert not (super_genre / ".DS_Store").exists()
    assert (library / "cleanup_delete.txt").exists()
    assert not (super_genre / "cleanup_delete.txt").exists()

################################################################################
### run: MP3 tags (disallowed ID3v2 frames)
################################################################################

def test_run_lossy_dry_run_lists_disallowed_frames_without_changing(tmp_path):
    mp3 = make_mp3(tmp_path / "Album" / "01 - Little Faces.mp3", POPULAR_FRAMES, extra_frames=_junk_frames())
    before = open(mp3, 'rb').read()

    run(_lossy_args(tmp_path, dry_run=True))

    rows = _read_csv(tmp_path / "cleanup_tags.csv")
    assert rows == [
        {'path': mp3, 'tag_type': 'ID3v2', 'tag': 'APIC:cover'},
        {'path': mp3, 'tag_type': 'ID3v2', 'tag': 'COMM::eng'},
        {'path': mp3, 'tag_type': 'ID3v2', 'tag': 'TXXX:replaygain_track_gain'},
    ]
    assert open(mp3, 'rb').read() == before


def test_run_lossy_live_removes_disallowed_frames_and_keeps_popular_values(tmp_path):
    mp3 = make_mp3(tmp_path / "Album" / "01 - Little Faces.mp3", POPULAR_FRAMES, extra_frames=_junk_frames())

    run(_lossy_args(tmp_path, dry_run=False))

    tag = mutagen.id3.ID3(mp3)
    assert sorted(tag.keys()) == sorted(POPULAR_FRAMES)
    assert {frame_id: str(tag[frame_id].text[0]) for frame_id in POPULAR_FRAMES} == POPULAR_FRAMES
    assert tag.version == (2, 4, 0)


def test_run_lossy_leaves_a_clean_id3v23_tag_alone(tmp_path):
    # cleanup does not check or convert the ID3v2 version; a file with
    # nothing to remove is not saved at all.
    mp3 = make_mp3(tmp_path / "Album" / "01 - Little Faces.mp3", POPULAR_FRAMES, v2_version=3)
    before = open(mp3, 'rb').read()

    run(_lossy_args(tmp_path, dry_run=False))

    assert open(mp3, 'rb').read() == before
    assert _read_csv(tmp_path / "cleanup_tags.csv") == []

################################################################################
### run: MP3 tags (ID3v1)
################################################################################

def test_run_lossy_dry_run_lists_id3v1_without_changing(tmp_path):
    mp3 = make_mp3(tmp_path / "Album" / "01 - Little Faces.mp3", POPULAR_FRAMES, v1=True)
    before = open(mp3, 'rb').read()

    run(_lossy_args(tmp_path, dry_run=True))

    assert _read_csv(tmp_path / "cleanup_tags.csv") == [{'path': mp3, 'tag_type': 'ID3v1', 'tag': '(entire tag)'}]
    assert open(mp3, 'rb').read() == before


def test_run_lossy_live_removes_id3v1_and_keeps_the_id3v2_values(tmp_path):
    # Every ID3v2 field is present, so the ID3v1 values fill nothing. The
    # file is saved once, as ID3v2.4.
    mp3 = make_mp3(tmp_path / "Album" / "01 - Little Faces.mp3", POPULAR_FRAMES, v1=True, v2_version=3)

    run(_lossy_args(tmp_path, dry_run=False))

    assert not _ends_in_id3v1(mp3)
    assert _v2_text(mp3) == POPULAR_FRAMES
    assert mutagen.id3.ID3(mp3).version == (2, 4, 0)
    assert _read_csv(tmp_path / "cleanup_tags.csv") == [{'path': mp3, 'tag_type': 'ID3v1', 'tag': '(entire tag)'}]


def test_run_lossy_live_turns_the_only_id3v1_tag_into_id3v2_4(tmp_path):
    mp3 = make_mp3(tmp_path / "Album" / "01 - Little Faces.mp3", frames=None, v1=True)

    run(_lossy_args(tmp_path, dry_run=False))

    assert not _ends_in_id3v1(mp3)
    assert mutagen.id3.ID3(mp3).version == (2, 4, 0)
    values = _v2_text(mp3)
    assert values['TIT2'] == 'Old Title'
    assert values['TPE1'] == 'Old Artist'
    assert values['TALB'] == 'Old Album'
    assert values['TDRC'] == '1999'


def test_run_lossy_fills_missing_id3v2_fields_from_id3v1(tmp_path):
    # A field the ID3v2 tag lacks takes the ID3v1 value; a field it has
    # keeps its own value. The disallowed frames and the ID3v1 tag go.
    mp3 = make_mp3(tmp_path / "Album" / "01 - Little Faces.mp3", {'TIT2': 'Little Faces'},
                    extra_frames=_junk_frames(), v1=True)

    run(_lossy_args(tmp_path, dry_run=True))
    assert {(row['tag_type'], row['tag']) for row in _read_csv(tmp_path / "cleanup_tags.csv")} == {
        ('ID3v2', 'APIC:cover'), ('ID3v2', 'COMM::eng'), ('ID3v2', 'TXXX:replaygain_track_gain'),
        ('ID3v1', '(entire tag)'),
    }

    run(_lossy_args(tmp_path, dry_run=False))
    values = _v2_text(mp3)
    assert values['TIT2'] == 'Little Faces'
    assert values['TPE1'] == 'Old Artist'
    assert not any(key.split(':')[0] in ('APIC', 'COMM', 'TXXX') for key in values)
    assert not _ends_in_id3v1(mp3)

################################################################################
### run: report names and --output-dir
################################################################################

def test_run_lossy_writes_cleanup_reports_and_no_padding_report(tmp_path):
    make_mp3(tmp_path / "Album" / "01 - Little Faces.mp3", POPULAR_FRAMES)

    run(_lossy_args(tmp_path, dry_run=True))

    written = sorted(name for name in os.listdir(tmp_path) if name.startswith("cleanup_"))
    assert written == ["cleanup_busy.txt", "cleanup_delete.txt", "cleanup_rename.txt", "cleanup_tags.csv"]


def test_run_lossless_writes_cleanup_reports_including_padding(tmp_path, mocker):
    (tmp_path / "Album").mkdir()
    (tmp_path / "Album" / "01 - Track.flac").write_text("dummy")
    mocker.patch('src.cleanup.FLAC', return_value=FakeAudio({'Album': ['A']}, metadata_blocks=[Padding()]))

    run(Namespace(dir=str(tmp_path), dry_run=True, library_type='classical'))

    written = sorted(name for name in os.listdir(tmp_path) if name.startswith("cleanup_"))
    assert written == ["cleanup_busy.txt", "cleanup_delete.txt", "cleanup_padding.csv",
                       "cleanup_rename.txt", "cleanup_tags.csv"]


def test_run_writes_reports_to_output_dir(tmp_path):
    library = tmp_path / "library"
    make_mp3(library / "Album" / "01 - Little Faces.mp3", POPULAR_FRAMES, v1=True)
    reports = tmp_path / "reports"
    reports.mkdir()

    run(_lossy_args(library, dry_run=True, output_dir=str(reports)))

    assert _read_csv(reports / "cleanup_tags.csv")[0]['tag_type'] == 'ID3v1'
    assert not any(name.startswith("cleanup_") for name in os.listdir(library))

################################################################################
### run: MP3 tags (APEv2)
################################################################################

def _add_apev2(path, items=None):
    import mutagen.apev2
    ape = mutagen.apev2.APEv2()
    for key, value in (items or {'REPLAYGAIN_TRACK_GAIN': '-4.79 dB', 'REPLAYGAIN_TRACK_PEAK': '0.98'}).items():
        ape[key] = value
    ape.save(path)
    return path


def _has_apev2(path):
    return b'APETAGEX' in open(path, 'rb').read()


def test_run_lossy_dry_run_lists_apev2_items_without_changing(tmp_path):
    mp3 = _add_apev2(make_mp3(tmp_path / "Album" / "01 - Little Faces.mp3", POPULAR_FRAMES))
    before = open(mp3, 'rb').read()

    run(_lossy_args(tmp_path, dry_run=True))

    assert _read_csv(tmp_path / "cleanup_tags.csv") == [
        {'path': mp3, 'tag_type': 'APEv2', 'tag': 'REPLAYGAIN_TRACK_GAIN'},
        {'path': mp3, 'tag_type': 'APEv2', 'tag': 'REPLAYGAIN_TRACK_PEAK'},
    ]
    assert open(mp3, 'rb').read() == before


def test_run_lossy_live_removes_apev2_and_leaves_a_clean_id3v2_tag_alone(tmp_path):
    # Only the APEv2 tag goes; the clean ID3v2.3 tag is not rewritten.
    mp3 = make_mp3(tmp_path / "Album" / "01 - Little Faces.mp3", POPULAR_FRAMES, v2_version=3)
    before = open(mp3, 'rb').read()
    _add_apev2(mp3)

    run(_lossy_args(tmp_path, dry_run=False))

    assert not _has_apev2(mp3)
    assert open(mp3, 'rb').read() == before


def test_run_lossy_live_removes_apev2_id3v1_and_frames_together(tmp_path):
    mp3 = make_mp3(tmp_path / "Album" / "01 - Little Faces.mp3", POPULAR_FRAMES, extra_frames=_junk_frames())
    _add_apev2(mp3)
    with open(mp3, 'ab') as f:
        from tests.conftest import id3v1_footer
        f.write(id3v1_footer())

    run(_lossy_args(tmp_path, dry_run=False))

    assert not _has_apev2(mp3)
    assert not _ends_in_id3v1(mp3)
    assert _v2_text(mp3) == POPULAR_FRAMES
    assert mutagen.id3.ID3(mp3).version == (2, 4, 0)

def test_run_lossy_removes_an_id3v1_tag_that_sits_before_an_apev2_tag(tmp_path):
    # [audio][ID3v1][APEv2], as mutagen writes it: both go in one run, and a
    # clean ID3v2 tag keeps its values.
    from tests.conftest import id3v1_footer
    mp3 = make_mp3(tmp_path / "Album" / "01 - Little Faces.mp3", POPULAR_FRAMES)
    with open(mp3, 'ab') as f:
        f.write(id3v1_footer())
    _add_apev2(mp3)

    run(_lossy_args(tmp_path, dry_run=True))
    assert [(row['tag_type'], row['tag']) for row in _read_csv(tmp_path / "cleanup_tags.csv")] == [
        ('APEv2', 'REPLAYGAIN_TRACK_GAIN'), ('APEv2', 'REPLAYGAIN_TRACK_PEAK'), ('ID3v1', '(entire tag)'),
    ]

    run(_lossy_args(tmp_path, dry_run=False))
    assert not _has_apev2(mp3)
    assert not _ends_in_id3v1(mp3)
    assert _v2_text(mp3) == POPULAR_FRAMES


################################################################################
### run: tag blocks on FLAC files (a FLAC keeps only its Vorbis comments)
################################################################################

def _flac_with_foreign_tags(path):
    """A FLAC with an ID3v2 tag in front and APEv2, ID3v1, and Lyrics3 tags after."""
    from tests.conftest import id3v1_footer, id3v2_tag_bytes, lyrics3v2_block, make_flac
    clean = open(make_flac(path, {'ALBUM': 'Ultraworld', 'ENCODER': 'some ripper'}), 'rb').read()
    with open(path, 'wb') as f:
        f.write(id3v2_tag_bytes({'TIT2': 'Wrong Title'}) + clean)
    _add_apev2(path)
    with open(path, 'ab') as f:
        f.write(lyrics3v2_block() + id3v1_footer())
    return clean


def _lossless_args(dir_path, dry_run):
    return Namespace(dir=str(dir_path), dry_run=dry_run, library_type='popular', library_format='lossless')


def test_run_lossless_dry_run_lists_every_foreign_tag_without_changing(tmp_path):
    flac = str(tmp_path / "Album" / "01 - Track.flac")
    _flac_with_foreign_tags(flac)
    before = open(flac, 'rb').read()

    run(_lossless_args(tmp_path, dry_run=True))

    assert [(row['tag_type'], row['tag']) for row in _read_csv(tmp_path / "cleanup_tags.csv")] == [
        ('APEv2', 'REPLAYGAIN_TRACK_GAIN'), ('APEv2', 'REPLAYGAIN_TRACK_PEAK'),
        ('ID3v1', '(entire tag)'), ('ID3v2', '(entire tag)'), ('Lyrics3', '(entire tag)'),
        ('Vorbis', 'encoder'),
    ]
    assert open(flac, 'rb').read() == before


def test_run_lossless_live_leaves_only_the_vorbis_comments(tmp_path):
    from mutagen.flac import FLAC
    from src.audio_backend import find_tag_blocks
    from tests.conftest import FAKE_FLAC_FRAMES
    flac = str(tmp_path / "Album" / "01 - Track.flac")
    _flac_with_foreign_tags(flac)

    run(_lossless_args(tmp_path, dry_run=False))

    data = open(flac, 'rb').read()
    assert data.startswith(b'fLaC')
    assert data.endswith(FAKE_FLAC_FRAMES)
    assert find_tag_blocks(flac).kinds() == []
    assert dict(FLAC(flac)) == {'album': ['Ultraworld']}


def test_run_lossless_trailing_tags_only_are_cut_off_without_a_save(tmp_path):
    # Nothing else to fix: the file is cut back to exactly its FLAC bytes.
    from tests.conftest import id3v1_footer, make_flac
    flac = make_flac(tmp_path / "Album" / "01 - Track.flac", {'ALBUM': 'Ultraworld'})
    clean = open(flac, 'rb').read()
    with open(flac, 'ab') as f:
        f.write(id3v1_footer())
    _add_apev2(flac)

    run(_lossless_args(tmp_path, dry_run=False))

    assert open(flac, 'rb').read() == clean

def _flac_with_picture(path):
    """A clean FLAC with one embedded front cover."""
    from mutagen.flac import FLAC
    from tests.conftest import make_flac
    make_flac(path, {'ALBUM': 'Ultraworld'})
    audio = FLAC(str(path))
    audio.add_picture(_front_cover())
    audio.save()
    return str(path)


def test_run_lossless_dry_run_lists_picture_without_changing(tmp_path):
    flac = _flac_with_picture(tmp_path / "Album" / "01 - Track.flac")
    before = open(flac, 'rb').read()

    run(_lossless_args(tmp_path, dry_run=True))

    assert _read_csv(tmp_path / "cleanup_tags.csv") == [
        {'path': flac, 'tag_type': 'Picture', 'tag': 'COVER_FRONT'},
    ]
    assert open(flac, 'rb').read() == before


def test_run_lossless_live_removes_picture(tmp_path):
    from mutagen.flac import FLAC
    flac = _flac_with_picture(tmp_path / "Album" / "01 - Track.flac")

    run(_lossless_args(tmp_path, dry_run=False))

    audio = FLAC(flac)
    assert audio.pictures == []
    assert dict(audio) == {'album': ['Ultraworld']}
    assert any(isinstance(block, Padding) for block in audio.metadata_blocks)

################################################################################
### run: other MP3 tag blocks (Lyrics3, extra and appended ID3v2)
################################################################################

def test_run_lossy_removes_lyrics3_and_id3v1(tmp_path):
    from tests.conftest import id3v1_footer, lyrics3v2_block
    mp3 = make_mp3(tmp_path / "Album" / "01 - Little Faces.mp3", POPULAR_FRAMES)
    with open(mp3, 'ab') as f:
        f.write(lyrics3v2_block() + id3v1_footer())

    run(_lossy_args(tmp_path, dry_run=True))
    assert [row['tag_type'] for row in _read_csv(tmp_path / "cleanup_tags.csv")] == ['ID3v1', 'Lyrics3']

    run(_lossy_args(tmp_path, dry_run=False))
    assert b'LYRICS' not in open(mp3, 'rb').read()
    assert not _ends_in_id3v1(mp3)
    assert _v2_text(mp3) == POPULAR_FRAMES


def test_run_lossy_removes_a_second_id3v2_tag_and_keeps_the_first(tmp_path):
    from src.audio_backend import mp3_audio_md5
    from tests.conftest import FAKE_MP3_AUDIO, id3v2_tag_bytes
    mp3 = str(tmp_path / "Album" / "01 - Little Faces.mp3")
    os.makedirs(os.path.dirname(mp3))
    with open(mp3, 'wb') as f:
        f.write(id3v2_tag_bytes(POPULAR_FRAMES) + id3v2_tag_bytes({'TIT2': 'Stale Title'}) + FAKE_MP3_AUDIO)
    checksum = mp3_audio_md5(mp3)

    run(_lossy_args(tmp_path, dry_run=True))
    assert _read_csv(tmp_path / "cleanup_tags.csv") == [{'path': mp3, 'tag_type': 'ID3v2', 'tag': '(entire tag)'}]

    run(_lossy_args(tmp_path, dry_run=False))
    data = open(mp3, 'rb').read()
    assert data.count(b'ID3') == 1
    assert _v2_text(mp3) == POPULAR_FRAMES
    assert data.endswith(FAKE_MP3_AUDIO)
    assert mp3_audio_md5(mp3) == checksum


def test_run_lossy_removes_an_id3v2_tag_appended_at_the_end(tmp_path):
    from tests.conftest import FAKE_MP3_AUDIO, id3v2_tag_bytes
    mp3 = make_mp3(tmp_path / "Album" / "01 - Little Faces.mp3", POPULAR_FRAMES)
    with open(mp3, 'ab') as f:
        f.write(id3v2_tag_bytes({'TIT2': 'Appended'}, appended=True))

    run(_lossy_args(tmp_path, dry_run=False))

    assert open(mp3, 'rb').read().endswith(FAKE_MP3_AUDIO)
    assert _v2_text(mp3) == POPULAR_FRAMES

