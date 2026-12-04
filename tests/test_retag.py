################################################################################
### test_retag.py
### Copyright (c) 2026, Joshua J Hamilton
### Unit tests for the shared bulk-retag engine (distinct-value export,
### --file-list kind detection, and bulk apply), independent of either
### standardize module. Kinds used here are local test fixtures, not the
### real classical/popular registrations.
################################################################################

################################################################################
### Import packages
################################################################################

import csv

import mutagen.id3
import pytest

from src.retag import (
    RetagGroup,
    RetagKind,
    add_track_to_uniques,
    apply_retag_mappings,
    compute_retag_updates,
    detect_file_list_kind,
    empty_unique_sets,
    load_retag_mappings,
    write_unique_tag_lists,
)

################################################################################
### Fake FLAC handle
################################################################################

class _FakeAudio:
    """Minimal writable stand-in for mutagen FLAC."""

    def __init__(self, tags):
        self.tags = dict(tags)
        self.saved = 0

    def __setitem__(self, key, value):
        for existing in [k for k in self.tags if k.lower() == key.lower() and k != key]:
            del self.tags[existing]
        self.tags[key] = list(value) if isinstance(value, list) else [value]

    def save(self):
        self.saved += 1

################################################################################
### Test fixtures: a scalar kind, a semicolon-splitting kind, and a kind
### pooling two Vorbis tags where only one of them is semicolon-split
################################################################################

def _normalize_upper(value):
    return value.upper()


ALBUM_KIND = RetagKind(
    key='album', original_col='original_album', new_col='new_album',
    groups=(RetagGroup('album', ('Album',), 'Album'),),
)

SOLOIST_KIND = RetagKind(
    key='soloist', original_col='original_soloist', new_col='new_soloist',
    groups=(RetagGroup('soloists', ('Soloists',), 'Soloists', split_semicolon=True),),
    normalize=_normalize_upper,
)

# Pools ARTIST (a ';'-joined list on disk) and ALBUMARTIST (single-valued)
# into one distinct-value list, remapped back into whichever tag holds a match.
ARTIST_KIND = RetagKind(
    key='artist', original_col='original_artist', new_col='new_artist',
    groups=(
        RetagGroup('artist', ('ARTIST',), 'ARTIST', split_semicolon=True),
        RetagGroup('album_artist', ('ALBUMARTIST',), 'ALBUMARTIST'),
    ),
)

KINDS = (ALBUM_KIND, SOLOIST_KIND, ARTIST_KIND)

################################################################################
### empty_unique_sets / add_track_to_uniques
################################################################################

def test_empty_unique_sets_has_one_bucket_per_kind():
    assert empty_unique_sets(KINDS) == {'album': set(), 'soloist': set(), 'artist': set()}


def test_add_track_to_uniques_scalar_kind():
    uniques = empty_unique_sets(KINDS)
    add_track_to_uniques({'album': 'Kind of Blue'}, uniques, KINDS)
    add_track_to_uniques({'album': 'Kind of Blue'}, uniques, KINDS)
    assert uniques['album'] == {'Kind of Blue'}


def test_add_track_to_uniques_split_semicolon_kind():
    uniques = empty_unique_sets(KINDS)
    add_track_to_uniques({'soloists': 'Stern, Isaac; Ax, Emmanual'}, uniques, KINDS)
    assert uniques['soloist'] == {'Stern, Isaac', 'Ax, Emmanual'}


def test_add_track_to_uniques_split_semicolon_kind_pools_both_groups():
    uniques = empty_unique_sets(KINDS)
    add_track_to_uniques(
        {'artist': 'Miles Davis; John Coltrane', 'album_artist': 'Miles Davis'},
        uniques, KINDS,
    )
    assert uniques['artist'] == {'Miles Davis', 'John Coltrane'}


def test_add_track_to_uniques_ignores_missing_and_empty_values():
    uniques = empty_unique_sets(KINDS)
    add_track_to_uniques({'album': ''}, uniques, KINDS)
    add_track_to_uniques({}, uniques, KINDS)
    assert uniques['album'] == set()

################################################################################
### write_unique_tag_lists
################################################################################

def test_write_unique_tag_lists_writes_one_companion_csv_per_kind(tmp_path):
    output_file = tmp_path / "report.csv"
    uniques = {
        'album': {'B Album', 'A Album'},
        'soloist': {'Stern, Isaac'},
        'artist': set(),
    }
    write_unique_tag_lists(uniques, str(output_file), KINDS)

    albums_csv = tmp_path / "report_albums.csv"
    assert albums_csv.is_file()
    with open(albums_csv, newline='', encoding='utf-8-sig') as f:
        rows = list(csv.reader(f))
    assert rows[0] == ['original_album', 'new_album']
    assert rows[1:] == [['A Album', ''], ['B Album', '']]  # sorted, casefold

    assert (tmp_path / "report_soloists.csv").is_file()
    assert (tmp_path / "report_artists.csv").is_file()

################################################################################
### detect_file_list_kind
################################################################################

RENAME_COLS = {'path', 'type', 'status'}


def test_detect_file_list_kind_rename(tmp_path):
    path = tmp_path / "rename.csv"
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=['path', 'type', 'status', 'flag_reason', 'new_path'])
        writer.writeheader()
    assert detect_file_list_kind(str(path), KINDS, RENAME_COLS) == 'rename'


def test_detect_file_list_kind_retag(tmp_path):
    path = tmp_path / "albums.csv"
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['original_album', 'new_album'])
        writer.writerow(['A', 'B'])
    assert detect_file_list_kind(str(path), KINDS, RENAME_COLS) == 'retag'


def test_detect_file_list_kind_raises_on_unrecognized_csv(tmp_path):
    path = tmp_path / "bad.csv"
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['foo', 'bar'])
    with pytest.raises(ValueError, match='Unrecognized'):
        detect_file_list_kind(str(path), KINDS, RENAME_COLS)

################################################################################
### load_retag_mappings
################################################################################

def test_load_retag_mappings_skips_blank_and_identical(tmp_path):
    path = tmp_path / "map.csv"
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['original_album', 'new_album'])
        writer.writerow(['Keep Me', ''])
        writer.writerow(['Same', 'Same'])
        writer.writerow(['Old Album', 'New Album'])

    mappings = load_retag_mappings(str(path), KINDS)
    assert mappings == {'album': {'Old Album': 'New Album'}}


def test_load_retag_mappings_only_registers_kinds_present_in_header(tmp_path):
    path = tmp_path / "map.csv"
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['original_soloist', 'new_soloist'])
        writer.writerow(['Stern, Isaac', 'Stern, I.'])

    mappings = load_retag_mappings(str(path), KINDS)
    assert list(mappings.keys()) == ['soloist']

################################################################################
### compute_retag_updates
################################################################################

def test_compute_retag_updates_scalar_kind_exact_match():
    audio = _FakeAudio({'Album': ['Old Album']})
    updates = compute_retag_updates(audio, {'album': {'Old Album': 'New Album'}}, KINDS)
    assert updates == {'Album': 'New Album'}


def test_compute_retag_updates_scalar_kind_no_match_leaves_untouched():
    audio = _FakeAudio({'Album': ['Some Other Album']})
    updates = compute_retag_updates(audio, {'album': {'Old Album': 'New Album'}}, KINDS)
    assert updates == {}


def test_compute_retag_updates_split_semicolon_kind_remaps_and_normalizes():
    audio = _FakeAudio({'Soloists': ['stern, isaac; ax, emmanual']})
    updates = compute_retag_updates(
        audio, {'soloist': {'stern, isaac': 'stern, i.'}}, KINDS,
    )
    # remapped, then run through the kind's normalize (_normalize_upper)
    assert updates == {'Soloists': 'STERN, I.; AX, EMMANUAL'}


def test_compute_retag_updates_split_semicolon_kind_remaps_pooled_tag():
    audio = _FakeAudio({'ARTIST': ['Miles Davis; John Coltrane']})
    updates = compute_retag_updates(
        audio, {'artist': {'Miles Davis': 'Davis, Miles'}}, KINDS,
    )
    assert updates == {'ARTIST': 'Davis, Miles; John Coltrane'}


def test_compute_retag_updates_split_semicolon_kind_also_remaps_sibling_group():
    audio = _FakeAudio({'ARTIST': ['Miles Davis'], 'ALBUMARTIST': ['Miles Davis']})
    updates = compute_retag_updates(
        audio, {'artist': {'Miles Davis': 'Davis, Miles'}}, KINDS,
    )
    assert updates == {'ARTIST': 'Davis, Miles', 'ALBUMARTIST': 'Davis, Miles'}


def test_compute_retag_updates_only_reads_first_raw_value_of_a_not_yet_collapsed_tag():
    # A file with more than one raw ARTIST comment (never through a
    # standardize live pass, which would have collapsed it to one) --
    # only the first value is read and remapped; the rest goes unseen.
    audio = _FakeAudio({'ARTIST': ['Miles Davis', 'John Coltrane']})
    updates = compute_retag_updates(
        audio, {'artist': {'Miles Davis': 'Davis, Miles'}}, KINDS,
    )
    assert updates == {'ARTIST': 'Davis, Miles'}


def test_compute_retag_updates_no_mapping_for_kind_leaves_it_untouched():
    audio = _FakeAudio({'Album': ['Old Album'], 'Soloists': ['Stern, Isaac']})
    updates = compute_retag_updates(audio, {'album': {'Old Album': 'New Album'}}, KINDS)
    assert updates == {'Album': 'New Album'}
    assert 'Soloists' not in updates

################################################################################
### apply_retag_mappings
################################################################################

def test_apply_retag_mappings_reports_touched_albums_only(tmp_path, mocker):
    root = tmp_path / "lib"
    touched_album = root / "Artist" / "Old Album"
    touched_album.mkdir(parents=True)
    touched_track = touched_album / "01 - Track.flac"
    touched_track.write_text("dummy")

    untouched_album = root / "Artist" / "Other Album"
    untouched_album.mkdir(parents=True)
    untouched_track = untouched_album / "01 - Track.flac"
    untouched_track.write_text("dummy")

    audios = {
        str(touched_track): _FakeAudio({'Album': ['Old Album']}),
        str(untouched_track): _FakeAudio({'Album': ['Other Album']}),
    }
    mocker.patch('src.retag.open_audio', side_effect=lambda path: audios[path])

    errors, touched_albums = apply_retag_mappings(
        str(root), {'album': {'Old Album': 'New Album'}}, KINDS, '.flac',
    )

    assert errors == []
    assert touched_albums == {str(touched_album)}
    assert audios[str(touched_track)].tags['Album'] == ['New Album']
    assert audios[str(untouched_track)].tags['Album'] == ['Other Album']
    assert audios[str(touched_track)].saved == 1
    assert audios[str(untouched_track)].saved == 0


def test_apply_retag_mappings_no_mappings_is_noop(tmp_path, mocker):
    root = tmp_path / "lib"
    root.mkdir()
    flac_mock = mocker.patch('src.retag.open_audio')

    errors, touched_albums = apply_retag_mappings(str(root), {}, KINDS, '.flac')

    assert errors == []
    assert touched_albums == set()
    flac_mock.assert_not_called()


def test_apply_retag_mappings_records_open_failure_and_continues(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Artist" / "Album"
    album.mkdir(parents=True)
    bad_track = album / "01 - Bad.flac"
    bad_track.write_text("dummy")
    good_track = album / "02 - Good.flac"
    good_track.write_text("dummy")

    good_audio = _FakeAudio({'Album': ['Old Album']})

    def fake_flac(path):
        if path == str(bad_track):
            raise OSError("corrupt file")
        return good_audio

    mocker.patch('src.retag.open_audio', side_effect=fake_flac)

    errors, touched_albums = apply_retag_mappings(
        str(root), {'album': {'Old Album': 'New Album'}}, KINDS, '.flac',
    )

    assert len(errors) == 1
    assert "failed to open" in errors[0]
    assert touched_albums == {str(album)}
    assert good_audio.tags['Album'] == ['New Album']


def test_apply_retag_mappings_retags_mp3s_and_skips_other_formats(tmp_path):
    from tests.conftest import POPULAR_FRAMES, make_mp3

    root = tmp_path / "lib"
    album = root / "Artist" / "Album"
    mp3 = make_mp3(album / "01 - Track.mp3", {**POPULAR_FRAMES, 'TALB': 'Old Album'})
    stray = album / "01 - Track.flac"
    stray.write_text("not opened")
    kinds = (
        RetagKind(key='album', original_col='original_album', new_col='new_album',
                  groups=(RetagGroup('album', ('ALBUM',), 'ALBUM'),)),
    )

    errors, touched_albums = apply_retag_mappings(
        str(root), {'album': {'Old Album': 'New Album'}}, kinds, '.mp3',
    )

    assert errors == []
    assert touched_albums == {str(album)}
    tag = mutagen.id3.ID3(mp3)
    assert str(tag['TALB']) == 'New Album'
    assert tag.version == (2, 4, 0)
