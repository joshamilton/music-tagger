################################################################################
### test_standardize_popular.py
### Copyright (c) 2026, Joshua J Hamilton
################################################################################

################################################################################
### Import packages
################################################################################

import csv
import os
import unicodedata
from argparse import Namespace

import pytest

import src.standardize_popular as _sp
from src.popular import PopularPath, decompose_popular_track_path
from src.schema import get_schema
from src.standardize import find_album_folders
from src.standardize_popular import (
    POPULAR_REPORT_FIELDNAMES,
    apply_artist_retag,
    apply_genre_move,
    apply_grouping_rename,
    apply_popular_rows,
    build_popular_report,
    check_album_artist,
    classify_album,
    cleanup_empty_ancestors,
    collect_album_tracks,
    find_artist_folder_problems,
    find_disallowed_groupings,
    find_genre_folder_problems,
    new_album_path,
    read_popular_file_list,
    run_apply,
    run_dry_run,
    write_popular_report,
)

from tests.conftest import FakeAudio

SCHEMA = get_schema('popular')

################################################################################
### Helpers
################################################################################

def _popular_path(super_genre='Jazz', genre_segments=None, artist='Davis, Miles',
                   grouping=None, album_path='/lib/Jazz/Bebop/Davis, Miles/[1949] A',
                   album_basename='[1949] A'):
    return PopularPath(
        super_genre=super_genre,
        genre_segments=[] if genre_segments is None else genre_segments,
        artist=artist,
        grouping=grouping,
        album_path=album_path,
        album_basename=album_basename,
    )


def _make_album(tmp_path, rel_dir, filenames):
    album_dir = tmp_path / rel_dir
    album_dir.mkdir(parents=True)
    return [album_dir / name for name in filenames]


def _tracks(genres, artists=None, album_artists=None):
    """
    Build a track_tags list (collect_album_tracks' shape) from parallel
    lists. artists defaults to the _popular_path default folder name so a
    genre-only test raises no ARTIST flags; album_artists defaults to ''.
    """
    n = len(genres)
    artists = artists if artists is not None else ['Davis, Miles'] * n
    album_artists = album_artists if album_artists is not None else [''] * n
    return [
        {'genre': g, 'artist': a, 'album_artist': aa}
        for g, a, aa in zip(genres, artists, album_artists)
    ]


def _genre_audio(genre, artist='Davis, Miles', album_artist=None):
    tags = {'GENRE': [genre], 'ARTIST': [artist]}
    if album_artist is not None:
        tags['ALBUMARTIST'] = [album_artist]
    return FakeAudio(tags)


class _RetagAudio:
    """
    Writable FLAC stand-in for apply_artist_retag tests. Reads work too
    (plain-dict .tags), so it doubles as a collect_album_tracks source in
    the end-to-end idempotence test. Case-insensitive delete, like mutagen.
    """

    def __init__(self, tags):
        self.tags = dict(tags)
        self.saved = 0

    def add_tags(self):
        if self.tags is None:
            self.tags = {}

    def __setitem__(self, key, value):
        self.tags[key] = list(value) if isinstance(value, list) else [value]

    def __delitem__(self, key):
        for existing in [k for k in self.tags if k.lower() == key.lower()]:
            del self.tags[existing]

    def save(self):
        self.saved += 1


def _write_report(path, rows):
    with open(path, 'w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.DictWriter(handle, fieldnames=POPULAR_REPORT_FIELDNAMES)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, '') for key in POPULAR_REPORT_FIELDNAMES})

################################################################################
### classify_album
################################################################################

def test_classify_album_skipped_when_filed_correctly():
    popular_path = _popular_path(genre_segments=['Bebop'])
    row = classify_album('/lib', popular_path, ['Bebop', 'Bebop'], SCHEMA)

    assert row['status'] == 'skipped'
    assert row['flag_reason'] == ''
    assert row['genre_folder'] == 'Bebop'
    assert row['genre_tag'] == 'Bebop'
    assert row['artist'] == 'Davis, Miles'
    assert row['grouping'] == ''
    assert row['new_path'] == ''

def test_classify_album_wrong_super_genre_is_planned():
    popular_path = _popular_path(super_genre='Rock', genre_segments=['Bebop'],
                                  album_path='/lib/Rock/Bebop/Davis, Miles/[1949] A')
    row = classify_album('/lib', popular_path, ['Bebop'], SCHEMA)

    assert row['status'] == 'planned'
    assert row['flag_reason'] == ''
    assert row['new_super_genre'] == 'Jazz'
    assert row['new_genre_folder'] == 'Bebop'
    assert row['new_grouping'] == ''
    assert row['new_path'] == '/lib/Jazz/Bebop/Davis, Miles/[1949] A'

def test_classify_album_wrong_genre_folder_same_super_is_planned():
    popular_path = _popular_path(genre_segments=['Dixieland'])
    row = classify_album('/lib', popular_path, ['Dixieland Jazz'], SCHEMA)

    assert row['status'] == 'planned'
    assert row['genre_folder'] == 'Dixieland'
    assert row['genre_tag'] == 'Dixieland Jazz'
    assert row['new_super_genre'] == 'Jazz'
    assert row['new_genre_folder'] == 'Dixieland Jazz'
    assert row['new_path'] == '/lib/Jazz/Dixieland Jazz/Davis, Miles/[1949] A'

def test_classify_album_planned_move_preserves_grouping():
    popular_path = _popular_path(super_genre='Rock', genre_segments=['Bebop'], grouping='Studio')
    row = classify_album('/lib', popular_path, ['Bebop'], SCHEMA)

    assert row['grouping'] == 'Studio'
    assert row['new_grouping'] == ''
    assert row['new_path'] == '/lib/Jazz/Bebop/Davis, Miles/Studio/[1949] A'

def test_classify_album_missing_genre_is_flagged():
    popular_path = _popular_path(genre_segments=['Bebop'])
    row = classify_album('/lib', popular_path, ['Bebop', ''], SCHEMA)

    assert row['status'] == 'flagged'
    assert row['flag_reason'] == 'missing GENRE tag on 1 of 2 tracks'
    assert row['new_path'] == ''

def test_classify_album_mixed_genre_is_flagged():
    popular_path = _popular_path(genre_segments=['Bebop'])
    row = classify_album('/lib', popular_path, ['Bebop', 'Hard Bop'], SCHEMA)

    assert row['status'] == 'flagged'
    assert row['flag_reason'] == 'mixed GENRE across tracks: Bebop | Hard Bop'
    assert row['genre_tag'] == 'Bebop | Hard Bop'

def test_classify_album_disallowed_genre_is_flagged():
    popular_path = _popular_path(genre_segments=['Dixieland'])
    row = classify_album('/lib', popular_path, ['Dixieland'], SCHEMA)

    assert row['status'] == 'flagged'
    assert row['flag_reason'] == "GENRE tag 'Dixieland' is not an allowed genre"

def test_classify_album_no_artist_folder_is_flagged():
    popular_path = _popular_path(artist=None, genre_segments=[])
    row = classify_album('/lib', popular_path, ['Bebop'], SCHEMA)

    assert row['status'] == 'flagged'
    assert 'album is not inside an artist folder' in row['flag_reason']
    assert row['artist'] == ''

def test_classify_album_joins_multiple_flag_reasons():
    popular_path = _popular_path(artist=None, genre_segments=[])
    row = classify_album('/lib', popular_path, ['Bebop', ''], SCHEMA)

    assert row['status'] == 'flagged'
    assert row['flag_reason'] == (
        'missing GENRE tag on 1 of 2 tracks; album is not inside an artist folder'
    )

def test_classify_album_artist_reasons_flag_an_otherwise_clean_album():
    popular_path = _popular_path(genre_segments=['Bebop'])
    row = classify_album(
        '/lib', popular_path, ['Bebop'], SCHEMA,
        artist_reasons=["compilation billed to 'Davis, Miles'; ALBUMARTIST reads X"],
        album_artist='X',
    )

    # a genre move it would otherwise plan is suppressed until the tags are fixed
    assert row['status'] == 'flagged'
    assert row['new_path'] == ''
    assert row['album_artist'] == 'X'
    assert row['new_artist'] == ''
    assert row['new_albumartist'] == ''
    assert row['flag_reason'] == "compilation billed to 'Davis, Miles'; ALBUMARTIST reads X"

def test_classify_album_records_album_artist_on_a_clean_row():
    popular_path = _popular_path(genre_segments=['Bebop'])
    row = classify_album('/lib', popular_path, ['Bebop'], SCHEMA, album_artist='Davis, Miles')

    assert row['status'] == 'skipped'
    assert row['album_artist'] == 'Davis, Miles'

################################################################################
### check_album_artist
################################################################################

def test_check_album_artist_clean_album_has_no_reasons():
    reasons, non_conforming, effective = check_album_artist(
        _popular_path(), _tracks(['Bebop', 'Bebop']),
    )
    assert reasons == []
    assert non_conforming is False
    assert effective == {'Davis, Miles'}

def test_check_album_artist_compilation_is_clean():
    # every track a different ARTIST, uniform ALBUMARTIST = folder name
    tracks = _tracks(
        ['Pop', 'Pop'],
        artists=['Simon, Paul', 'Garfunkel, Art'],
        album_artists=['Davis, Miles', 'Davis, Miles'],
    )
    reasons, non_conforming, effective = check_album_artist(_popular_path(), tracks)
    assert reasons == []
    assert non_conforming is False
    assert effective == {'Davis, Miles'}

def test_check_album_artist_single_artist_stray_albumartist():
    # every track's ARTIST is the folder; one carries a redundant ALBUMARTIST
    tracks = _tracks(['Bebop', 'Bebop'], album_artists=['Davis, Miles', ''])
    reasons, non_conforming, _ = check_album_artist(_popular_path(), tracks)
    assert reasons == [
        "every track is by 'Davis, Miles'; drop the ALBUMARTIST on 1 of 2 track(s) "
        "(seen: Davis, Miles) -- set new_artist='Davis, Miles'"
    ]
    # the album still resolves to the folder, so the folder isn't non-compliant
    assert non_conforming is False

def test_check_album_artist_compilation_wrong_albumartist_value():
    # every track has an ALBUMARTIST, but not the folder name
    tracks = _tracks(
        ['Pop', 'Pop'],
        artists=['Simon, Paul', 'Garfunkel, Art'],
        album_artists=['Simon & Garfunkel', 'Simon & Garfunkel'],
    )
    reasons, non_conforming, _ = check_album_artist(_popular_path(), tracks)
    assert reasons == [
        "compilation billed to 'Davis, Miles'; ALBUMARTIST reads Simon & Garfunkel "
        "-- set new_albumartist='Davis, Miles'"
    ]
    assert non_conforming is True

def test_check_album_artist_ambiguous_no_albumartist():
    tracks = _tracks(['Bebop', 'Bebop'], artists=['John Williams', 'John Williams'])
    reasons, non_conforming, _ = check_album_artist(_popular_path(), tracks)
    assert reasons == [
        "tracks don't all resolve to 'Davis, Miles' (ARTIST: John Williams; "
        "ALBUMARTIST on 0/2: (none)) -- set new_artist='Davis, Miles' if the album "
        "is all by 'Davis, Miles', or new_albumartist='Davis, Miles' if it's a compilation"
    ]
    assert non_conforming is True

def test_check_album_artist_ambiguous_partial_albumartist():
    tracks = _tracks(
        ['Bebop', 'Bebop', 'Bebop'],
        artists=['Guest, A', 'Guest, B', 'Davis, Miles'],
        album_artists=['Davis, Miles', '', ''],
    )
    reasons, non_conforming, _ = check_album_artist(_popular_path(), tracks)
    assert len(reasons) == 1
    assert "ARTIST: Davis, Miles | Guest, A | Guest, B" in reasons[0]
    assert "ALBUMARTIST on 1/3: Davis, Miles" in reasons[0]
    assert non_conforming is True

def test_check_album_artist_compilation_stays_clean_regardless_of_artist_spelling():
    # once every track carries ALBUMARTIST = folder, the album is conformant
    # even if a track's ARTIST has a typo (per-track ARTIST quality is out
    # of scope for this check).
    tracks = _tracks(
        ['Pop', 'Pop'],
        artists=['Simon, Paul', 'Garfunkl, Art'],
        album_artists=['Davis, Miles', 'Davis, Miles'],
    )
    reasons, non_conforming, _ = check_album_artist(_popular_path(), tracks)
    assert reasons == []
    assert non_conforming is False

def test_check_album_artist_no_artist_folder_returns_empty():
    reasons, non_conforming, effective = check_album_artist(
        _popular_path(artist=None), _tracks(['Bebop']),
    )
    assert (reasons, non_conforming, effective) == ([], False, set())

def test_check_album_artist_no_false_flag_when_folder_nfd_and_tag_nfc():
    # An SMB share hands the artist folder to decompose as NFD; the ARTIST
    # tag is NFC. decompose normalizes the folder, so check_album_artist
    # (which compares raw) sees two equal NFC strings and flags nothing.
    nfc = unicodedata.normalize('NFC', "Ulvaeus, Björn")
    nfd = unicodedata.normalize('NFD', nfc)
    assert nfd != nfc  # sanity: genuinely different byte sequences
    pp = decompose_popular_track_path(
        f"/lib/Jazz/Bebop/{nfd}/[1974] Waterloo/01 - x.flac", "/lib",
    )
    assert pp.artist == nfc
    reasons, non_conforming, _ = check_album_artist(
        pp, _tracks(['Bebop', 'Bebop'], artists=[nfc, nfc]),
    )
    assert reasons == []
    assert non_conforming is False

################################################################################
### collect_album_tracks
################################################################################

def test_collect_album_tracks_reads_tags_per_track_missing_as_empty(tmp_path, mocker):
    album = tmp_path / "Album"
    album.mkdir()
    tagged = album / "01.flac"
    tagged.write_text("dummy")
    untagged = album / "02.flac"
    untagged.write_text("dummy")
    audios = {
        str(tagged): FakeAudio({
            'GENRE': ['Bebop'],
            'ARTIST': ['Davis, Miles', 'Coltrane, John'],
            'ALBUMARTIST': ['Davis, Miles'],
        }),
        str(untagged): FakeAudio({}),
    }
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    sample_path, track_tags = collect_album_tracks(str(album))

    assert sample_path == str(tagged)
    assert track_tags == [
        {'genre': 'Bebop', 'artist': 'Davis, Miles; Coltrane, John', 'album_artist': 'Davis, Miles'},
        {'genre': '', 'artist': '', 'album_artist': ''},
    ]

def test_collect_album_tracks_reads_album_artist_alias_key(tmp_path, mocker):
    album = tmp_path / "Album"
    album.mkdir()
    track = album / "01.flac"
    track.write_text("dummy")
    mocker.patch(
        'src.standardize_popular.FLAC',
        return_value=FakeAudio({'GENRE': ['Bebop'], 'ARTIST': ['x'], 'ALBUM ARTIST': ['Various Artists']}),
    )

    _, track_tags = collect_album_tracks(str(album))

    assert track_tags[0]['album_artist'] == 'Various Artists'

def test_collect_album_tracks_unreadable_file_is_skipped_not_counted(tmp_path, mocker):
    album = tmp_path / "Album"
    album.mkdir()
    good = album / "01.flac"
    good.write_text("dummy")
    bad = album / "02.flac"
    bad.write_text("dummy")

    def fake_flac(path):
        if path == str(bad):
            raise Exception("corrupt file")
        return FakeAudio({'GENRE': ['Bebop'], 'ARTIST': ['Davis, Miles']})

    mocker.patch('src.standardize_popular.FLAC', side_effect=fake_flac)

    sample_path, track_tags = collect_album_tracks(str(album))

    # the unreadable file still counts as the sample path candidate order
    # (it's a plain filename check, no FLAC() call), but contributes no
    # record since it couldn't be opened
    assert sample_path == str(good)
    assert track_tags == [{'genre': 'Bebop', 'artist': 'Davis, Miles', 'album_artist': ''}]

def test_collect_album_tracks_no_flac_files_returns_none_sample():
    album_with_no_tracks = "/nonexistent/Album"
    assert collect_album_tracks(album_with_no_tracks) == (None, [])

################################################################################
### find_genre_folder_problems
################################################################################

def test_find_genre_folder_problems_flags_unknown_super_genre(tmp_path):
    (tmp_path / "Not A Super Genre").mkdir()
    rows = find_genre_folder_problems(str(tmp_path), str(tmp_path), SCHEMA)

    assert len(rows) == 1
    assert rows[0]['type'] == 'genre-folder'
    assert rows[0]['status'] == 'flagged'
    assert "is not one of the ten Super-Genre folders" in rows[0]['flag_reason']

def test_find_genre_folder_problems_flags_unknown_genre_folder(tmp_path):
    (tmp_path / "Jazz" / "Not A Genre").mkdir(parents=True)
    rows = find_genre_folder_problems(str(tmp_path), str(tmp_path), SCHEMA)

    assert len(rows) == 1
    assert rows[0]['super_genre'] == 'Jazz'
    assert rows[0]['genre_folder'] == 'Not A Genre'
    assert "is not an allowed genre for 'Jazz'" in rows[0]['flag_reason']

def test_find_genre_folder_problems_no_rows_for_allowed_folders(tmp_path):
    (tmp_path / "Jazz" / "Bebop").mkdir(parents=True)
    assert find_genre_folder_problems(str(tmp_path), str(tmp_path), SCHEMA) == []

def test_find_genre_folder_problems_scoped_to_one_super_genre_folder(tmp_path):
    # scan_dir is itself the "Hip-Hop, Rap" Super-Genre folder (root_dir is
    # its parent): only its own children are checked against its allowed
    # Genres, so a real Genre name doesn't get wrongly flagged as an
    # unrecognized Super-Genre the way it used to.
    super_genre_dir = tmp_path / "Hip-Hop, Rap"
    (super_genre_dir / "Hip-Hop").mkdir(parents=True)
    (super_genre_dir / "Rap").mkdir(parents=True)
    (super_genre_dir / "Not A Genre").mkdir(parents=True)

    rows = find_genre_folder_problems(str(super_genre_dir), str(tmp_path), SCHEMA)

    assert len(rows) == 1
    assert rows[0]['super_genre'] == 'Hip-Hop, Rap'
    assert rows[0]['genre_folder'] == 'Not A Genre'

def test_find_genre_folder_problems_no_rows_below_genre_level(tmp_path):
    genre_dir = tmp_path / "Jazz" / "Bebop"
    genre_dir.mkdir(parents=True)
    assert find_genre_folder_problems(str(genre_dir), str(tmp_path), SCHEMA) == []

################################################################################
### find_disallowed_groupings
################################################################################

def test_find_disallowed_groupings_flags_unknown_grouping(tmp_path):
    tracks = _make_album(tmp_path, "Jazz/Bebop/Davis, Miles/Collaborations/[1958] B", ["01.flac"])
    tracks[0].write_text("dummy")

    rows = find_disallowed_groupings(find_album_folders(str(tmp_path)), str(tmp_path), SCHEMA)

    assert len(rows) == 1
    row = rows[0]
    assert row['type'] == 'grouping-folder'
    assert row['status'] == 'flagged'
    assert row['super_genre'] == 'Jazz'
    assert row['genre_folder'] == 'Bebop'
    assert row['artist'] == 'Davis, Miles'
    assert row['grouping'] == 'Collaborations'
    assert row['path'] == str(tmp_path / "Jazz" / "Bebop" / "Davis, Miles" / "Collaborations")
    assert "not an allowed grouping" in row['flag_reason']
    assert row['new_grouping'] == ''
    assert row['new_path'] == ''

def test_find_disallowed_groupings_no_row_for_allowed_grouping(tmp_path):
    tracks = _make_album(tmp_path, "Jazz/Bebop/Davis, Miles/Studio/[1958] B", ["01.flac"])
    tracks[0].write_text("dummy")

    assert find_disallowed_groupings(find_album_folders(str(tmp_path)), str(tmp_path), SCHEMA) == []

def test_find_disallowed_groupings_no_row_when_no_grouping_folder(tmp_path):
    # Album sits directly under the Artist folder -- valid, ungrouped artist.
    tracks = _make_album(tmp_path, "Jazz/Bebop/Davis, Miles/[1949] A", ["01.flac"])
    tracks[0].write_text("dummy")

    assert find_disallowed_groupings(find_album_folders(str(tmp_path)), str(tmp_path), SCHEMA) == []

def test_find_disallowed_groupings_collapses_multiple_albums_into_one_row(tmp_path):
    for rel_dir in [
        "Jazz/Bebop/Davis, Miles/Collaborations/[1958] B",
        "Jazz/Bebop/Davis, Miles/Collaborations/[1963] C",
    ]:
        tracks = _make_album(tmp_path, rel_dir, ["01.flac"])
        tracks[0].write_text("dummy")

    rows = find_disallowed_groupings(find_album_folders(str(tmp_path)), str(tmp_path), SCHEMA)

    assert len(rows) == 1

################################################################################
### find_artist_folder_problems
################################################################################

def _folder_records(root, super_genre, genre_folder, name, effective_values, offending_albums):
    return {
        os.path.join(root, super_genre, genre_folder, name): {
            'name': name,
            'super_genre': super_genre,
            'genre_folder': genre_folder,
            'effective_values': set(effective_values),
            'offending_albums': list(offending_albums),
        }
    }

def test_find_artist_folder_problems_flags_folder_with_a_bad_album():
    records = _folder_records(
        '/lib', 'Rock', 'Progressive Rock', 'Yes',
        effective_values={'Yes', 'Anderson, Jon'},
        offending_albums=['[1975] Solo Stuff'],
    )
    rows = find_artist_folder_problems(records)

    assert len(rows) == 1
    row = rows[0]
    assert row['type'] == 'artist-folder'
    assert row['status'] == 'flagged'
    assert row['artist'] == 'Yes'
    assert row['path'] == '/lib/Rock/Progressive Rock/Yes'
    assert 'Anderson, Jon' in row['flag_reason']
    assert 'offending albums: [1975] Solo Stuff' in row['flag_reason']

def test_find_artist_folder_problems_no_row_for_clean_folder():
    records = _folder_records(
        '/lib', 'Jazz', 'Bebop', 'Davis, Miles',
        effective_values={'Davis, Miles'}, offending_albums=[],
    )
    assert find_artist_folder_problems(records) == []

def test_find_artist_folder_problems_flags_drift_without_a_non_conforming_album():
    # ALBUMARTIST drifted but every track's ARTIST still matches the folder,
    # so no album was marked non_conforming; the folder still disagrees.
    records = _folder_records(
        '/lib', 'Jazz', 'Bebop', 'Davis, Miles',
        effective_values={'Davis, Miles', 'Davis, Milez'}, offending_albums=[],
    )
    rows = find_artist_folder_problems(records)
    assert len(rows) == 1
    assert 'offending albums' not in rows[0]['flag_reason']

def test_find_artist_folder_problems_allows_same_name_at_two_paths():
    # An artist folder may sit at more than one path; only per-folder
    # disagreement is flagged, not the split.
    records = {
        '/lib/Jazz/Fusion/Davis, Miles': {
            'name': 'Davis, Miles', 'super_genre': 'Jazz', 'genre_folder': 'Fusion',
            'effective_values': {'Davis, Miles'}, 'offending_albums': [],
        },
        '/lib/Jazz/Bebop/Davis, Miles': {
            'name': 'Davis, Miles', 'super_genre': 'Jazz', 'genre_folder': 'Bebop',
            'effective_values': {'Davis, Miles'}, 'offending_albums': [],
        },
    }
    assert find_artist_folder_problems(records) == []

################################################################################
### build_popular_report / write_popular_report / run_dry_run (e2e)
################################################################################

def test_build_popular_report_classifies_albums_and_folders(tmp_path, mocker):
    root = tmp_path / "lib"

    skipped_tracks = _make_album(root, "Jazz/Bebop/Davis, Miles/[1949] A", ["01.flac", "02.flac"])
    wrong_super_tracks = _make_album(root, "Rock/Bebop/Silver, Horace/[1958] B", ["01.flac"])
    wrong_folder_tracks = _make_album(root, "Jazz/Dixieland/Parker, Charlie/[1945] C", ["01.flac"])
    missing_tag_tracks = _make_album(root, "Jazz/Bebop/Monk, Thelonious/[1952] D", ["01.flac"])
    grouping_tracks = _make_album(
        root, "Jazz/Bebop/Coltrane, John/Collaborations/[1957] E", ["01.flac"],
    )
    (root / "Jazz" / "Not A Genre").mkdir(parents=True)  # structural-only row

    # Every track's ARTIST matches its Artist folder, so the artist checks
    # add no rows here -- this test is about GENRE and Grouping.
    audios = {}
    for path in skipped_tracks:
        path.write_text("dummy")
        audios[str(path)] = _genre_audio('Bebop', artist='Davis, Miles')
    for path in grouping_tracks:
        path.write_text("dummy")
        audios[str(path)] = _genre_audio('Bebop', artist='Coltrane, John')
    for path in wrong_super_tracks:
        path.write_text("dummy")
        audios[str(path)] = _genre_audio('Bebop', artist='Silver, Horace')
    for path in wrong_folder_tracks:
        path.write_text("dummy")
        audios[str(path)] = _genre_audio('Dixieland Jazz', artist='Parker, Charlie')
    for path in missing_tag_tracks:
        path.write_text("dummy")
        audios[str(path)] = FakeAudio({'ARTIST': ['Monk, Thelonious']})  # GENRE missing

    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    rows = build_popular_report(str(root), str(root), SCHEMA)
    album_rows = {row['path']: row for row in rows if row['type'] == 'album'}
    genre_folder_rows = {
        (row['super_genre'], row['genre_folder']): row for row in rows if row['type'] == 'genre-folder'
    }
    grouping_rows = [row for row in rows if row['type'] == 'grouping-folder']
    artist_rows = [row for row in rows if row['type'] == 'artist-folder']

    # 5 album rows, 3 structural genre-folder rows (Jazz/Not A Genre,
    # Jazz/Dixieland, Rock/Bebop), 1 grouping-folder row (Coltrane's
    # Collaborations, which is independent of the correctly-filed genre),
    # no artist-folder rows.
    assert len(rows) == 9
    assert len(album_rows) == 5
    assert artist_rows == []

    assert genre_folder_rows[('Jazz', 'Not A Genre')]['status'] == 'flagged'
    assert genre_folder_rows[('Jazz', 'Dixieland')]['status'] == 'flagged'
    assert genre_folder_rows[('Rock', 'Bebop')]['status'] == 'flagged'

    skipped_row = album_rows[str(root / "Jazz" / "Bebop" / "Davis, Miles" / "[1949] A")]
    assert skipped_row['status'] == 'skipped'

    wrong_super_row = album_rows[str(root / "Rock" / "Bebop" / "Silver, Horace" / "[1958] B")]
    assert wrong_super_row['status'] == 'planned'
    assert wrong_super_row['new_path'] == str(root / "Jazz" / "Bebop" / "Silver, Horace" / "[1958] B")

    wrong_folder_row = album_rows[str(root / "Jazz" / "Dixieland" / "Parker, Charlie" / "[1945] C")]
    assert wrong_folder_row['status'] == 'planned'
    assert wrong_folder_row['new_genre_folder'] == 'Dixieland Jazz'

    missing_tag_row = album_rows[str(root / "Jazz" / "Bebop" / "Monk, Thelonious" / "[1952] D")]
    assert missing_tag_row['status'] == 'flagged'
    assert 'missing GENRE tag' in missing_tag_row['flag_reason']

    grouping_album_row = album_rows[str(root / "Jazz" / "Bebop" / "Coltrane, John" / "Collaborations" / "[1957] E")]
    assert grouping_album_row['status'] == 'skipped'  # correctly filed by genre

    assert len(grouping_rows) == 1
    assert grouping_rows[0]['artist'] == 'Coltrane, John'
    assert grouping_rows[0]['grouping'] == 'Collaborations'
    assert grouping_rows[0]['status'] == 'flagged'

def test_build_popular_report_emits_artist_rows_and_column(tmp_path, mocker):
    root = tmp_path / "lib"
    # one album with a stray ALBUMARTIST (album flagged, folder still fine)
    # and one whose tracks don't resolve to the folder (album + folder flagged)
    stray = _make_album(root, "Rock/Progressive Rock/Yes/[1972] Close to the Edge",
                        ["01.flac", "02.flac"])
    off = _make_album(root, "Rock/Progressive Rock/Yes/[1975] Solo Stuff", ["01.flac"])
    audios = {
        str(stray[0]): _genre_audio('Progressive Rock', artist='Yes'),
        str(stray[1]): _genre_audio('Progressive Rock', artist='Yes', album_artist='Yes'),
        str(off[0]): _genre_audio('Progressive Rock', artist='Anderson, Jon'),
    }
    for path in stray + off:
        path.write_text("dummy")
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    rows = build_popular_report(str(root), str(root), SCHEMA)

    album_rows = [r for r in rows if r['type'] == 'album']
    artist_rows = [r for r in rows if r['type'] == 'artist-folder']

    stray_row = next(r for r in album_rows if r['path'] == str(stray[0].parent))
    assert stray_row['status'] == 'flagged'
    assert "drop the ALBUMARTIST on 1 of 2 track(s)" in stray_row['flag_reason']
    assert stray_row['album_artist'] == 'Yes'

    # exactly one folder-level row: the folder disagrees because of the
    # 'Solo Stuff' album, not the stray-ALBUMARTIST one
    assert len(artist_rows) == 1
    assert artist_rows[0]['artist'] == 'Yes'
    assert 'offending albums: [1975] Solo Stuff' in artist_rows[0]['flag_reason']
    assert artist_rows[0]['status'] == 'flagged'
    assert artist_rows[0]['new_path'] == ''  # flag-only

def test_build_popular_report_walks_album_folders_once(tmp_path, mocker):
    root = tmp_path / "lib"
    tracks = _make_album(root, "Jazz/Bebop/Davis, Miles/[1949] A", ["01.flac"])
    tracks[0].write_text("dummy")
    mocker.patch('src.standardize_popular.FLAC', return_value=_genre_audio('Bebop'))
    spy = mocker.spy(_sp, 'find_album_folders')

    build_popular_report(str(root), str(root), SCHEMA)

    assert spy.call_count == 1

def test_write_popular_report_writes_header_and_rows(tmp_path):
    rows = [{
        'type': 'album', 'path': '/lib/Jazz/Bebop/Artist/Album', 'super_genre': 'Jazz',
        'genre_folder': 'Bebop', 'genre_tag': 'Bebop', 'artist': 'Artist', 'grouping': '',
        'status': 'skipped', 'flag_reason': '', 'new_super_genre': 'Jazz',
        'new_genre_folder': 'Bebop', 'new_grouping': '', 'new_path': '',
    }]
    output_path = tmp_path / "report.csv"

    write_popular_report(rows, str(output_path))

    with open(output_path, newline='', encoding='utf-8-sig') as handle:
        reader = csv.DictReader(handle)
        written = list(reader)
    assert written[0]['status'] == 'skipped'
    assert written[0]['super_genre'] == 'Jazz'

################################################################################
### run_dry_run
################################################################################

def test_run_dry_run_requires_dry_run():
    args = Namespace(dry_run=False, file_list=None, dir='/lib', output_file='out.csv')
    with pytest.raises(ValueError, match="requires --dry-run"):
        run_dry_run(args)

def test_run_dry_run_rejects_file_list():
    args = Namespace(dry_run=False, file_list='moves.csv', dir='/lib', output_file=None)
    with pytest.raises(ValueError, match="Do not combine"):
        run_dry_run(args)

def test_run_dry_run_requires_dir():
    args = Namespace(dry_run=True, file_list=None, dir=None, output_file='out.csv')
    with pytest.raises(ValueError, match="--dir is required"):
        run_dry_run(args)

def test_run_dry_run_requires_output_file():
    args = Namespace(dry_run=True, file_list=None, dir='/lib', output_file=None)
    with pytest.raises(ValueError, match="--output-file is required"):
        run_dry_run(args)

def test_run_dry_run_writes_report(tmp_path, mocker):
    root = tmp_path / "lib"
    tracks = _make_album(root, "Jazz/Bebop/Davis, Miles/[1958] B", ["01.flac"])
    tracks[0].write_text("dummy")
    # GENRE says Cool Jazz, folder says Bebop -> a planned genre move.
    mocker.patch('src.standardize_popular.FLAC', return_value=_genre_audio('Cool Jazz'))
    output_path = tmp_path / "report.csv"

    args = Namespace(dry_run=True, file_list=None, dir=str(root), output_file=str(output_path))
    run_dry_run(args)

    with open(output_path, newline='', encoding='utf-8-sig') as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]['status'] == 'planned'
    assert rows[0]['new_genre_folder'] == 'Cool Jazz'

def test_run_dry_run_omits_skipped_rows(tmp_path, mocker):
    root = tmp_path / "lib"
    ok_tracks = _make_album(root, "Jazz/Bebop/Davis, Miles/[1949] A", ["01.flac"])
    move_tracks = _make_album(root, "Jazz/Bebop/Davis, Miles/[1958] B", ["01.flac"])
    audios = {}
    for path in ok_tracks:
        path.write_text("dummy")
        audios[str(path)] = _genre_audio('Bebop')
    for path in move_tracks:
        path.write_text("dummy")
        audios[str(path)] = _genre_audio('Cool Jazz')
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])
    output_path = tmp_path / "report.csv"

    args = Namespace(dry_run=True, file_list=None, dir=str(root), output_file=str(output_path))
    run_dry_run(args)

    with open(output_path, newline='', encoding='utf-8-sig') as handle:
        rows = list(csv.DictReader(handle))
    # Only the planned album is written; the correctly-filed one is dropped.
    assert [r['status'] for r in rows] == ['planned']
    assert rows[0]['path'] == str(root / "Jazz" / "Bebop" / "Davis, Miles" / "[1958] B")

    # build_popular_report itself still reports the skipped album.
    all_rows = build_popular_report(str(root), str(root), SCHEMA)
    statuses = sorted(r['status'] for r in all_rows if r['type'] == 'album')
    assert statuses == ['planned', 'skipped']

def test_run_dry_run_scoped_to_a_super_genre_folder(tmp_path, mocker):
    # --dir points at the "Jazz" Super-Genre folder itself, not the library
    # root above it. This used to check "Bebop" against the ten
    # Super-Genre names (wrong) and misclassify every album under it.
    root = tmp_path / "lib"
    tracks = _make_album(root, "Jazz/Bebop/Davis, Miles/[1949] A", ["01.flac"])
    tracks[0].write_text("dummy")
    # GENRE says Cool Jazz, folder says Bebop -> a planned move that stays
    # inside the Jazz Super-Genre, so the row is written and we can check
    # that scoping resolved the root correctly.
    mocker.patch('src.standardize_popular.FLAC', return_value=_genre_audio('Cool Jazz'))
    output_path = tmp_path / "report.csv"

    args = Namespace(
        dry_run=True, file_list=None, dir=str(root / "Jazz"), output_file=str(output_path),
    )
    run_dry_run(args)

    with open(output_path, newline='', encoding='utf-8-sig') as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]['status'] == 'planned'
    assert rows[0]['super_genre'] == 'Jazz'
    assert rows[0]['new_super_genre'] == 'Jazz'
    assert rows[0]['path'] == str(root / "Jazz" / "Bebop" / "Davis, Miles" / "[1949] A")

################################################################################
### cleanup_empty_ancestors
################################################################################

def test_cleanup_empty_ancestors_removes_up_to_super_genre(tmp_path):
    leaf = tmp_path / "Rock" / "Bebop" / "Artist"
    leaf.mkdir(parents=True)

    cleanup_empty_ancestors(str(leaf), str(tmp_path))

    assert not (tmp_path / "Rock" / "Bebop").exists()
    assert (tmp_path / "Rock").is_dir()  # Super-Genre folder, kept even if empty

def test_cleanup_empty_ancestors_ds_store_only_counts_as_empty(tmp_path):
    leaf = tmp_path / "Rock" / "Bebop" / "Artist"
    leaf.mkdir(parents=True)
    (leaf / ".DS_Store").write_text("")

    cleanup_empty_ancestors(str(leaf), str(tmp_path))

    assert not (tmp_path / "Rock" / "Bebop").exists()

def test_cleanup_empty_ancestors_stops_at_non_empty_folder(tmp_path):
    leaf = tmp_path / "Rock" / "Bebop" / "Artist"
    leaf.mkdir(parents=True)
    (tmp_path / "Rock" / "Bebop" / "Other Artist").mkdir()

    cleanup_empty_ancestors(str(leaf), str(tmp_path))

    assert (tmp_path / "Rock" / "Bebop").is_dir()
    assert (tmp_path / "Rock" / "Bebop" / "Other Artist").is_dir()

################################################################################
### apply_genre_move
################################################################################

def test_apply_genre_move_cross_super_genre(tmp_path):
    src = tmp_path / "Rock" / "Bebop" / "Artist" / "[1958] B"
    src.mkdir(parents=True)
    (src / "01.flac").write_text("dummy")
    dest = tmp_path / "Jazz" / "Bebop" / "Artist" / "[1958] B"

    errors = apply_genre_move({'path': str(src), 'new_path': str(dest)}, str(tmp_path))

    assert errors == []
    assert dest.is_dir()
    assert (dest / "01.flac").exists()
    assert not src.exists()

def test_apply_genre_move_missing_source(tmp_path):
    row = {'path': str(tmp_path / "nope"), 'new_path': str(tmp_path / "dest")}
    errors = apply_genre_move(row, str(tmp_path))
    assert errors == [f"missing source: {tmp_path / 'nope'}"]

def test_apply_genre_move_no_new_path_is_error(tmp_path):
    src = tmp_path / "Rock" / "Bebop" / "Artist" / "[1958] B"
    src.mkdir(parents=True)
    errors = apply_genre_move({'path': str(src), 'new_path': ''}, str(tmp_path))
    assert errors == [f"{src}: no new_path to apply"]

def test_apply_genre_move_refuses_existing_destination(tmp_path):
    src = tmp_path / "Rock" / "Bebop" / "Artist" / "[1958] B"
    src.mkdir(parents=True)
    dest = tmp_path / "Jazz" / "Bebop" / "Artist" / "[1958] B"
    dest.mkdir(parents=True)

    errors = apply_genre_move({'path': str(src), 'new_path': str(dest)}, str(tmp_path))

    assert errors == [f"destination already exists: {dest}"]
    assert src.is_dir()

def test_apply_genre_move_case_only_destination_uses_rename_case_only(tmp_path, mocker):
    src = tmp_path / "Rock" / "Bebop" / "Artist" / "[1958] B"
    src.mkdir(parents=True)
    dest = tmp_path / "Jazz" / "bebop" / "Artist" / "[1958] B"
    dest.mkdir(parents=True)

    mocker.patch('src.standardize_popular.same_fs_object', return_value=True)
    rename_mock = mocker.patch('src.standardize_popular.rename_case_only', return_value=[])

    errors = apply_genre_move({'path': str(src), 'new_path': str(dest)}, str(tmp_path))

    assert errors == []
    rename_mock.assert_called_once_with(str(src), str(dest))

def test_apply_genre_move_cleans_up_emptied_ancestors(tmp_path):
    src = tmp_path / "Rock" / "Bebop" / "Artist" / "[1958] B"
    src.mkdir(parents=True)
    dest = tmp_path / "Jazz" / "Bebop" / "Artist" / "[1958] B"

    apply_genre_move({'path': str(src), 'new_path': str(dest)}, str(tmp_path))

    assert not (tmp_path / "Rock" / "Bebop").exists()
    assert (tmp_path / "Rock").is_dir()

def test_apply_genre_move_keeps_ancestor_with_other_album(tmp_path):
    src = tmp_path / "Rock" / "Bebop" / "Artist" / "[1958] B"
    src.mkdir(parents=True)
    (tmp_path / "Rock" / "Bebop" / "Artist" / "[1960] C").mkdir()
    dest = tmp_path / "Jazz" / "Bebop" / "Artist" / "[1958] B"

    apply_genre_move({'path': str(src), 'new_path': str(dest)}, str(tmp_path))

    assert (tmp_path / "Rock" / "Bebop" / "Artist" / "[1960] C").is_dir()

################################################################################
### apply_grouping_rename
################################################################################

def test_apply_grouping_rename_plain(tmp_path):
    src = tmp_path / "Jazz" / "Bebop" / "Artist" / "Tribute"
    (src / "[1985] X").mkdir(parents=True)
    (src / "[1985] X" / "01.flac").write_text("dummy")

    row = {
        'path': str(src), 'super_genre': 'Jazz', 'genre_folder': 'Bebop',
        'artist': 'Artist', 'new_grouping': 'Compilation', 'new_path': '',
    }
    errors = apply_grouping_rename(row, str(tmp_path), SCHEMA)

    dest = tmp_path / "Jazz" / "Bebop" / "Artist" / "Compilation"
    assert errors == []
    assert dest.is_dir()
    assert (dest / "[1985] X" / "01.flac").exists()
    assert not src.exists()

def test_apply_grouping_rename_nested_grouping_collapses(tmp_path):
    src = tmp_path / "Jazz" / "Bebop" / "Artist" / "Live" / "1960s"
    (src / "[1965] Y").mkdir(parents=True)

    row = {
        'path': str(src), 'super_genre': 'Jazz', 'genre_folder': 'Bebop',
        'artist': 'Artist', 'new_grouping': 'Compilation', 'new_path': '',
    }
    errors = apply_grouping_rename(row, str(tmp_path), SCHEMA)

    dest = tmp_path / "Jazz" / "Bebop" / "Artist" / "Compilation"
    assert errors == []
    assert dest.is_dir()
    assert (dest / "[1965] Y").is_dir()
    assert not src.exists()
    # the now-empty intermediate "Live" folder is cleaned up too
    assert not (tmp_path / "Jazz" / "Bebop" / "Artist" / "Live").exists()

def test_apply_grouping_rename_merges_into_existing_folder(tmp_path):
    src = tmp_path / "Jazz" / "Bebop" / "Artist" / "Tribute"
    (src / "[1985] X").mkdir(parents=True)
    dest = tmp_path / "Jazz" / "Bebop" / "Artist" / "Compilation"
    (dest / "[1990] Existing").mkdir(parents=True)

    row = {
        'path': str(src), 'super_genre': 'Jazz', 'genre_folder': 'Bebop',
        'artist': 'Artist', 'new_grouping': 'Compilation', 'new_path': '',
    }
    errors = apply_grouping_rename(row, str(tmp_path), SCHEMA)

    assert errors == []
    assert (dest / "[1985] X").is_dir()
    assert (dest / "[1990] Existing").is_dir()
    assert not src.exists()

def test_apply_grouping_rename_merge_reports_per_child_collision(tmp_path):
    src = tmp_path / "Jazz" / "Bebop" / "Artist" / "Tribute"
    (src / "[1985] X").mkdir(parents=True)
    (src / "[1992] Only In Src").mkdir(parents=True)
    dest = tmp_path / "Jazz" / "Bebop" / "Artist" / "Compilation"
    (dest / "[1985] X").mkdir(parents=True)  # collides with src's album of the same name

    row = {
        'path': str(src), 'super_genre': 'Jazz', 'genre_folder': 'Bebop',
        'artist': 'Artist', 'new_grouping': 'Compilation', 'new_path': '',
    }
    errors = apply_grouping_rename(row, str(tmp_path), SCHEMA)

    assert len(errors) == 1
    assert "already exists at destination" in errors[0]
    # the non-colliding album still moved over
    assert (dest / "[1992] Only In Src").is_dir()
    # the colliding source album is left in place, not lost
    assert (src / "[1985] X").is_dir()

def test_apply_grouping_rename_deletes_stray_ds_store_during_merge(tmp_path):
    src = tmp_path / "Jazz" / "Bebop" / "Artist" / "Tribute"
    (src / "[1985] X").mkdir(parents=True)
    (src / ".DS_Store").write_text("")
    dest = tmp_path / "Jazz" / "Bebop" / "Artist" / "Compilation"
    dest.mkdir(parents=True)

    row = {
        'path': str(src), 'super_genre': 'Jazz', 'genre_folder': 'Bebop',
        'artist': 'Artist', 'new_grouping': 'Compilation', 'new_path': '',
    }
    errors = apply_grouping_rename(row, str(tmp_path), SCHEMA)

    assert errors == []
    assert not src.exists()
    assert (dest / "[1985] X").is_dir()

def test_apply_grouping_rename_rejects_disallowed_new_grouping(tmp_path):
    src = tmp_path / "Jazz" / "Bebop" / "Artist" / "Tribute"
    src.mkdir(parents=True)

    row = {
        'path': str(src), 'super_genre': 'Jazz', 'genre_folder': 'Bebop',
        'artist': 'Artist', 'new_grouping': 'Not Allowed', 'new_path': '',
    }
    errors = apply_grouping_rename(row, str(tmp_path), SCHEMA)

    assert errors == ["{}: new_grouping 'Not Allowed' is not an allowed grouping".format(src)]
    assert src.is_dir()

def test_apply_grouping_rename_missing_source(tmp_path):
    row = {
        'path': str(tmp_path / "Jazz" / "Bebop" / "Artist" / "Tribute"),
        'super_genre': 'Jazz', 'genre_folder': 'Bebop', 'artist': 'Artist',
        'new_grouping': 'Compilation', 'new_path': '',
    }
    errors = apply_grouping_rename(row, str(tmp_path), SCHEMA)
    assert errors == [f"missing source: {row['path']}"]

def test_apply_grouping_rename_case_only_destination_uses_rename_case_only(tmp_path, mocker):
    src = tmp_path / "Jazz" / "Bebop" / "Artist" / "Tribute"
    src.mkdir(parents=True)
    # Pre-existing folder differs only by case from the computed new_path
    # ("Compilation") -- on a case-insensitive share this is the same file.
    (tmp_path / "Jazz" / "Bebop" / "Artist" / "compilation").mkdir(parents=True)
    computed_new_path = tmp_path / "Jazz" / "Bebop" / "Artist" / "Compilation"

    mocker.patch('src.standardize_popular.same_fs_object', return_value=True)
    rename_mock = mocker.patch('src.standardize_popular.rename_case_only', return_value=[])

    row = {
        'path': str(src), 'super_genre': 'Jazz', 'genre_folder': 'Bebop',
        'artist': 'Artist', 'new_grouping': 'Compilation', 'new_path': '',
    }
    errors = apply_grouping_rename(row, str(tmp_path), SCHEMA)

    assert errors == []
    rename_mock.assert_called_once_with(str(src), str(computed_new_path))

################################################################################
### apply_artist_retag
################################################################################

def _retag_album(tmp_path, rel_dir, files):
    album = tmp_path / rel_dir
    for f in files:
        (album / f).parent.mkdir(parents=True, exist_ok=True)
        (album / f).write_text("x")
    return album

def test_apply_artist_retag_single_artist_mode_sets_artist_and_drops_albumartist(tmp_path, mocker):
    album = _retag_album(tmp_path, "lib/Jazz/Bebop/Davis, Miles/[1959] Kind of Blue",
                         ["01.flac", "Disc 2/02.flac"])
    audios = {
        str(album / "01.flac"): _RetagAudio({'ARTIST': ['Miles Davis'],
                                             'ALBUMARTIST': ['Miles Davis Quintet']}),
        str(album / "Disc 2/02.flac"): _RetagAudio({'artist': ['Miles Davis']}),
    }
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])
    row = {'path': str(album), 'new_artist': 'Davis, Miles', 'new_albumartist': ''}

    errors = apply_artist_retag(row, str(tmp_path / "lib"))

    assert errors == []
    for audio in audios.values():
        assert audio.tags.get('ARTIST') == ['Davis, Miles']
        assert not any(k.lower() in ('albumartist', 'album artist') for k in audio.tags)
        assert audio.saved == 1

def test_apply_artist_retag_compilation_mode_sets_albumartist_leaves_artist(tmp_path, mocker):
    album = _retag_album(tmp_path, "lib/Popular/Pop/Various Artists/[1994] Forrest Gump",
                         ["01.flac", "02.flac"])
    first = _RetagAudio({'ARTIST': ['Elvis Presley']})
    second = _RetagAudio({'ARTIST': ['The Doors'], 'ALBUMARTIST': ['Various']})
    audios = {str(album / "01.flac"): first, str(album / "02.flac"): second}
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])
    row = {'path': str(album), 'new_artist': '', 'new_albumartist': 'Various Artists'}

    assert apply_artist_retag(row, str(tmp_path)) == []
    assert first.tags['ARTIST'] == ['Elvis Presley']
    assert second.tags['ARTIST'] == ['The Doors']
    assert first.tags['ALBUMARTIST'] == ['Various Artists']
    assert second.tags['ALBUMARTIST'] == ['Various Artists']

def test_apply_artist_retag_semicolon_joined_new_artist_becomes_multiple_values(tmp_path, mocker):
    album = _retag_album(tmp_path, "A", ["01.flac"])
    audio = _RetagAudio({'ARTIST': ['X']})
    mocker.patch('src.standardize_popular.FLAC', return_value=audio)
    row = {'path': str(album), 'new_artist': 'Adderley, Cannonball; Davis, Miles',
           'new_albumartist': ''}

    assert apply_artist_retag(row, str(tmp_path)) == []
    assert audio.tags['ARTIST'] == ['Adderley, Cannonball', 'Davis, Miles']

def test_apply_artist_retag_rejects_both_columns(tmp_path):
    album = _retag_album(tmp_path, "A", ["01.flac"])
    errors = apply_artist_retag(
        {'path': str(album), 'new_artist': 'X', 'new_albumartist': 'Y'}, str(tmp_path),
    )
    assert len(errors) == 1
    assert "only one" in errors[0]

def test_apply_artist_retag_missing_source(tmp_path):
    errors = apply_artist_retag(
        {'path': str(tmp_path / "nope"), 'new_artist': 'X', 'new_albumartist': ''}, str(tmp_path),
    )
    assert errors == [f"missing source: {tmp_path / 'nope'}"]

def test_apply_artist_retag_unreadable_file_recorded_others_still_done(tmp_path, mocker):
    album = _retag_album(tmp_path, "A", ["01.flac", "02.flac"])
    good = _RetagAudio({'ARTIST': ['X']})

    def fake(path):
        if path.endswith("02.flac"):
            raise Exception("corrupt file")
        return good

    mocker.patch('src.standardize_popular.FLAC', side_effect=fake)
    errors = apply_artist_retag(
        {'path': str(album), 'new_artist': 'Y', 'new_albumartist': ''}, str(tmp_path),
    )
    assert len(errors) == 1
    assert "corrupt file" in errors[0]
    assert good.tags['ARTIST'] == ['Y']

def test_apply_artist_retag_no_write_when_already_correct(tmp_path, mocker):
    album = _retag_album(tmp_path, "lib/Jazz/Bebop/Davis, Miles/[1959] X", ["01.flac"])
    audio = _RetagAudio({'ARTIST': ['Davis, Miles']})
    mocker.patch('src.standardize_popular.FLAC', return_value=audio)
    row = {'path': str(album), 'new_artist': 'Davis, Miles', 'new_albumartist': ''}

    assert apply_artist_retag(row, str(tmp_path / "lib")) == []
    assert audio.saved == 0

################################################################################
### apply_popular_rows
################################################################################

def test_apply_popular_rows_applies_a_planned_artist_retag(tmp_path, mocker):
    album = _retag_album(tmp_path, "lib/Jazz/Bebop/Davis, Miles/[1959] X", ["01.flac"])
    audio = _RetagAudio({'ARTIST': ['Miles Davis']})
    mocker.patch('src.standardize_popular.FLAC', return_value=audio)
    rows = [{'type': 'album', 'path': str(album), 'new_path': '',
             'new_artist': 'Davis, Miles', 'new_albumartist': ''}]

    assert apply_popular_rows(rows, str(tmp_path / "lib"), SCHEMA) == []
    assert audio.tags['ARTIST'] == ['Davis, Miles']

def test_apply_popular_rows_rejects_row_that_is_both_move_and_retag(tmp_path):
    rows = [{'type': 'album', 'path': '/x', 'new_path': '/y',
             'new_artist': 'Z', 'new_albumartist': ''}]
    errors = apply_popular_rows(rows, str(tmp_path), SCHEMA)
    assert len(errors) == 1
    assert "cannot be both" in errors[0]

def test_apply_popular_rows_retags_before_moves(tmp_path, mocker):
    calls = []
    mocker.patch('src.standardize_popular.apply_artist_retag',
                 side_effect=lambda r, rd: calls.append('retag') or [])
    mocker.patch('src.standardize_popular.apply_genre_move',
                 side_effect=lambda r, rd: calls.append('move') or [])
    rows = [
        {'type': 'album', 'path': '/m', 'new_path': '/m2', 'new_artist': '', 'new_albumartist': ''},
        {'type': 'album', 'path': '/r', 'new_path': '', 'new_artist': 'X', 'new_albumartist': ''},
    ]
    apply_popular_rows(rows, str(tmp_path), SCHEMA)
    assert calls == ['retag', 'move']

def test_apply_popular_rows_applies_album_rows_before_grouping_rows(tmp_path):
    # The Grouping folder's only content is the one album that also needs a
    # genre fix. Once the album row moves it away, cleanup removes the now-
    # empty Grouping (and Artist) folder, so the Grouping row (recorded
    # against that old location) fails cleanly instead of landing somewhere
    # wrong -- re-run --dry-run and apply the Grouping fix in a follow-up
    # round.
    src_album = tmp_path / "Rock" / "Bebop" / "Artist" / "Tribute" / "[1958] B"
    src_album.mkdir(parents=True)
    src_grouping = tmp_path / "Rock" / "Bebop" / "Artist" / "Tribute"
    dest_album = tmp_path / "Jazz" / "Bebop" / "Artist" / "Tribute" / "[1958] B"

    rows = [
        {
            'type': 'album', 'path': str(src_album), 'new_path': str(dest_album),
            'super_genre': 'Rock', 'genre_folder': 'Bebop', 'artist': 'Artist',
            'new_grouping': '',
        },
        {
            'type': 'grouping-folder', 'path': str(src_grouping),
            'super_genre': 'Rock', 'genre_folder': 'Bebop', 'artist': 'Artist',
            'new_grouping': 'Compilation', 'new_path': '',
        },
    ]

    errors = apply_popular_rows(rows, str(tmp_path), SCHEMA)

    assert dest_album.is_dir()
    assert len(errors) == 1
    assert "missing source" in errors[0]

def test_apply_popular_rows_reports_unknown_type(tmp_path):
    rows = [{'type': 'mystery', 'path': str(tmp_path / "x")}]
    errors = apply_popular_rows(rows, str(tmp_path), SCHEMA)
    assert len(errors) == 1
    assert "unknown type" in errors[0]

################################################################################
### read_popular_file_list
################################################################################

def test_read_popular_file_list_keeps_only_planned_rows(tmp_path):
    path = tmp_path / "report.csv"
    _write_report(path, [
        {'type': 'album', 'path': '/a', 'status': 'planned', 'new_path': '/b'},
        {'type': 'album', 'path': '/c', 'status': 'flagged'},
        {'type': 'album', 'path': '/d', 'status': 'skipped'},
    ])

    rows = read_popular_file_list(str(path))

    assert len(rows) == 1
    assert rows[0]['path'] == '/a'
    assert rows[0]['new_path'] == '/b'

def test_read_popular_file_list_keeps_new_artist_columns(tmp_path):
    path = tmp_path / "report.csv"
    _write_report(path, [{
        'type': 'album', 'path': '/lib/x', 'status': 'planned',
        'new_artist': 'Davis, Miles', 'new_albumartist': '',
    }])

    rows = read_popular_file_list(str(path))

    assert rows[0]['new_artist'] == 'Davis, Miles'
    assert rows[0]['new_albumartist'] == ''

################################################################################
### run_apply
################################################################################

def test_run_apply_rejects_dry_run():
    args = Namespace(dry_run=True, file_list='report.csv', dir='/lib', output_file=None)
    with pytest.raises(ValueError, match="Do not combine"):
        run_apply(args)

def test_run_apply_requires_file_list():
    args = Namespace(dry_run=False, file_list=None, dir='/lib', output_file=None)
    with pytest.raises(ValueError, match="--file-list is required"):
        run_apply(args)

def test_run_apply_requires_dir():
    args = Namespace(dry_run=False, file_list='report.csv', dir=None, output_file=None)
    with pytest.raises(ValueError, match="--dir is required"):
        run_apply(args)

def test_run_apply_moves_planned_album_and_cleans_up(tmp_path):
    root = tmp_path / "lib"
    album = root / "Rock" / "Bebop" / "Davis, Miles" / "[1958] B"
    album.mkdir(parents=True)
    (album / "01.flac").write_text("dummy")
    new_path = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1958] B"

    report = tmp_path / "report.csv"
    _write_report(report, [{
        'type': 'album', 'path': str(album), 'super_genre': 'Rock', 'genre_folder': 'Bebop',
        'artist': 'Davis, Miles', 'status': 'planned', 'new_super_genre': 'Jazz',
        'new_genre_folder': 'Bebop', 'new_path': str(new_path),
    }])

    args = Namespace(dry_run=False, file_list=str(report), dir=str(root), output_file=None)
    run_apply(args)

    assert new_path.is_dir()
    assert (new_path / "01.flac").exists()
    assert not (root / "Rock" / "Bebop").exists()
    assert (root / "Rock").is_dir()

def test_run_apply_renames_planned_grouping(tmp_path):
    root = tmp_path / "lib"
    grouping_dir = root / "Jazz" / "Bebop" / "Davis, Miles" / "Tribute"
    (grouping_dir / "[1985] X").mkdir(parents=True)
    (grouping_dir / "[1985] X" / "01.flac").write_text("dummy")

    report = tmp_path / "report.csv"
    _write_report(report, [{
        'type': 'grouping-folder', 'path': str(grouping_dir), 'super_genre': 'Jazz',
        'genre_folder': 'Bebop', 'artist': 'Davis, Miles', 'grouping': 'Tribute',
        'status': 'planned', 'new_grouping': 'Compilation',
    }])

    args = Namespace(dry_run=False, file_list=str(report), dir=str(root), output_file=None)
    run_apply(args)

    new_path = root / "Jazz" / "Bebop" / "Davis, Miles" / "Compilation"
    assert new_path.is_dir()
    assert (new_path / "[1985] X" / "01.flac").exists()
    assert not grouping_dir.exists()

def test_run_apply_leaves_flagged_rows_untouched(tmp_path):
    root = tmp_path / "lib"
    album = root / "Rock" / "Bebop" / "Davis, Miles" / "[1958] B"
    album.mkdir(parents=True)

    report = tmp_path / "report.csv"
    _write_report(report, [{
        'type': 'album', 'path': str(album), 'status': 'flagged',
        'flag_reason': 'mixed GENRE across tracks',
    }])

    args = Namespace(dry_run=False, file_list=str(report), dir=str(root), output_file=None)
    run_apply(args)

    assert album.is_dir()

def test_run_apply_no_planned_rows_is_noop(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    report = tmp_path / "report.csv"
    _write_report(report, [])

    args = Namespace(dry_run=False, file_list=str(report), dir=str(root), output_file=None)
    run_apply(args)  # should not raise

def test_artist_retag_dry_run_apply_dry_run_is_idempotent(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1959] Kind of Blue"
    album.mkdir(parents=True)
    f1, f2 = album / "01.flac", album / "02.flac"
    f1.write_text("x")
    f2.write_text("x")
    audios = {
        str(f1): _RetagAudio({'GENRE': ['Bebop'], 'ARTIST': ['Miles Davis']}),
        str(f2): _RetagAudio({'GENRE': ['Bebop'], 'ARTIST': ['Miles Davis']}),
    }
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])
    out = tmp_path / "report.csv"

    # 1. dry-run flags the album (ARTIST 'Miles Davis' != folder 'Davis, Miles')
    run_dry_run(Namespace(dry_run=True, file_list=None, dir=str(root), output_file=str(out)))
    with open(out, newline='', encoding='utf-8-sig') as handle:
        report = list(csv.DictReader(handle))
    album_row = next(r for r in report if r['type'] == 'album')
    assert album_row['status'] == 'flagged'
    assert "resolve to 'Davis, Miles'" in album_row['flag_reason']

    # 2. mark it a single-artist fix and apply
    album_row['status'] = 'planned'
    album_row['new_artist'] = 'Davis, Miles'
    _write_report(out, report)
    run_apply(Namespace(dry_run=False, file_list=str(out), dir=str(root), output_file=None))
    assert audios[str(f1)].tags['ARTIST'] == ['Davis, Miles']
    assert audios[str(f2)].tags['ARTIST'] == ['Davis, Miles']

    # 3. a fresh dry-run is now clean -- no album row, no artist-folder row
    run_dry_run(Namespace(dry_run=True, file_list=None, dir=str(root), output_file=str(out)))
    with open(out, newline='', encoding='utf-8-sig') as handle:
        report2 = list(csv.DictReader(handle))
    assert [r for r in report2 if r['type'] in ('album', 'artist-folder')] == []
