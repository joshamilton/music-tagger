################################################################################
### test_standardize_popular.py
### Copyright (c) 2026, Joshua J Hamilton
### Unit tests for the popular standardize implementation: every report
### row is one album (path is always the album folder); a genre-folder,
### grouping-folder, or album-collision problem explodes into one row per
### affected album, and artist-folder/album-collision rows apply the same
### way any other album row does.
################################################################################

################################################################################
### Import packages
################################################################################

import csv
from argparse import Namespace

import pytest

from src.popular import PopularPath
from src.schema import get_schema
from src.standardize_popular import (
    POPULAR_FIELDNAMES,
    POPULAR_RETAG_KINDS,
    POPULAR_TRIM_KEYS,
    apply_artist_retag,
    apply_genre_move,
    apply_grouping_rename,
    apply_popular_rows,
    build_popular_report,
    canonical_artist_name,
    check_album_artist,
    check_album_naming,
    classify_album,
    classify_album_from_tags,
    cleanup_empty_ancestors,
    collect_album_tracks,
    find_album_name_collisions,
    find_disallowed_groupings,
    find_genre_folder_problems,
    is_compound_album_basename,
    is_four_digit_year,
    map_album_colons,
    new_album_path,
    process_album_live,
    record_album_key,
    run_apply,
    run_dry_run,
    run_live,
    _stage_titlecase,
)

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


def _tracks(genres, artists=None, album_artists=None, dates=None, albums=None):
    n = len(genres)
    artists = artists if artists is not None else ['Davis, Miles'] * n
    album_artists = album_artists if album_artists is not None else [''] * n
    dates = dates if dates is not None else [''] * n
    albums = albums if albums is not None else [''] * n
    return [
        {'genre': g, 'artist': a, 'album_artist': aa, 'date': d, 'album': al, 'title': ''}
        for g, a, aa, d, al in zip(genres, artists, album_artists, dates, albums)
    ]


class _FakeAudio:
    """Writable FLAC stand-in, case-insensitive keys like real mutagen tags."""

    def __init__(self, tags):
        self.tags = dict(tags)
        self.saved = 0

    def add_tags(self):
        if self.tags is None:
            self.tags = {}

    def __setitem__(self, key, value):
        for existing in [k for k in self.tags if k.lower() == key.lower() and k != key]:
            del self.tags[existing]
        self.tags[key] = list(value) if isinstance(value, list) else [value]

    def __delitem__(self, key):
        for existing in [k for k in self.tags if k.lower() == key.lower()]:
            del self.tags[existing]

    def save(self):
        self.saved += 1


def _genre_audio(genre, artist='Davis, Miles', album_artist=None, date=None, album=None,
                 discnumber=None, tracknumber='1'):
    tags = {'GENRE': [genre], 'ARTIST': [artist]}
    if album_artist is not None:
        tags['ALBUMARTIST'] = [album_artist]
    if date is not None:
        tags['DATE'] = [date]
    if album is not None:
        tags['ALBUM'] = [album]
    if discnumber is not None:
        tags['DISCNUMBER'] = [discnumber]
    if tracknumber is not None:
        tags['TRACKNUMBER'] = [tracknumber]
    return _FakeAudio(tags)


def _genre_audios(tracks, **genre_audio_kwargs):
    width = len(str(len(tracks)))
    audios = {}
    for index, path in enumerate(tracks, start=1):
        path.write_text("dummy")
        audios[str(path)] = _genre_audio(tracknumber=str(index).zfill(width), **genre_audio_kwargs)
    return audios


def _write_report(path, rows):
    with open(path, 'w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.DictWriter(handle, fieldnames=POPULAR_FIELDNAMES)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, '') for key in POPULAR_FIELDNAMES})

################################################################################
### canonical_artist_name / map_album_colons / is_compound_album_basename / is_four_digit_year
################################################################################

def test_canonical_artist_name_maps_ascii_colon_and_backslash_to_slash():
    assert canonical_artist_name('AC:DC') == 'AC/DC'
    assert canonical_artist_name('AC\\DC') == 'AC/DC'


def test_canonical_artist_name_maps_samba_catia_placeholders():
    # Samba's vfs_catia mapping writes a character illegal on SMB/Windows
    # (typed into a folder name from a Mac client) as a Private-Use-Area
    # placeholder instead of the literal character -- see
    # canonical_artist_name's docstring. U+F022 stands in for '/', so the
    # on-disk 'ACDC' folder must fold to the same form as the tag
    # 'AC/DC'; U+F029 stands in for a trailing '.', as in 'H.E.R.'.
    assert canonical_artist_name('ACDC') == 'AC/DC'
    assert canonical_artist_name('H.E.R') == 'H.E.R.'


def test_map_album_colons_maps_ascii_colon_and_slashes_only():
    assert map_album_colons('Volume 2: The Sessions') == 'Volume 2 - The Sessions'
    assert map_album_colons('A/B') == 'A-B'


def test_is_compound_album_basename():
    assert is_compound_album_basename('[1960] A [1965] B') is True
    assert is_compound_album_basename('[1960] A') is False


def test_is_four_digit_year():
    assert is_four_digit_year('1975') is True
    assert is_four_digit_year('1975-03-01') is False
    assert is_four_digit_year(' 1975 ') is True  # whitespace is checked separately
    assert is_four_digit_year('') is False

################################################################################
### check_album_artist
################################################################################

def test_check_album_artist_clean_single_artist_has_no_reasons():
    pp = _popular_path(artist='Davis, Miles')
    tags = _tracks(['Bebop', 'Bebop'], artists=['Davis, Miles', 'Davis, Miles'])
    reasons, non_conforming, effective, sa, saa = check_album_artist(pp, tags)
    assert reasons == []
    assert non_conforming is False
    assert sa == '' and saa == ''


def test_check_album_artist_compilation_is_clean():
    pp = _popular_path(artist='Various')
    tags = _tracks(['Bebop', 'Bebop'], artists=['Davis, Miles', 'Coltrane, John'],
                    album_artists=['Various', 'Various'])
    reasons, non_conforming, effective, sa, saa = check_album_artist(pp, tags)
    assert reasons == []
    assert non_conforming is False


def test_check_album_artist_single_artist_stray_albumartist_suggests_new_artist():
    pp = _popular_path(artist='Davis, Miles')
    tags = _tracks(['Bebop'], artists=['Davis, Miles'], album_artists=['Various'])
    reasons, non_conforming, effective, sa, saa = check_album_artist(pp, tags)
    assert reasons != []
    assert "new_artist='Davis, Miles'" in reasons[0]
    assert sa == 'Davis, Miles'
    assert saa == ''


def test_check_album_artist_compilation_wrong_albumartist_suggests_new_album_artist():
    pp = _popular_path(artist='Various')
    tags = _tracks(['Bebop', 'Bebop'], artists=['A', 'B'], album_artists=['Wrong', 'Wrong'])
    reasons, non_conforming, effective, sa, saa = check_album_artist(pp, tags)
    assert "new_album_artist='Various'" in reasons[0]
    assert sa == ''
    assert saa == 'Various'


def test_check_album_artist_ambiguous_mixed_gives_no_suggestion():
    pp = _popular_path(artist='Davis, Miles')
    tags = _tracks(['Bebop', 'Bebop'], artists=['Davis, Miles', 'Other'], album_artists=['', 'Various'])
    reasons, non_conforming, effective, sa, saa = check_album_artist(pp, tags)
    assert non_conforming is True
    assert sa == '' and saa == ''


def test_check_album_artist_no_artist_folder_returns_empty():
    pp = _popular_path(artist=None)
    reasons, non_conforming, effective, sa, saa = check_album_artist(pp, _tracks(['Bebop']))
    assert reasons == [] and non_conforming is False and effective == set()

################################################################################
### check_album_naming
################################################################################

def _album_pp(basename, artist='Davis, Miles'):
    return _popular_path(artist=artist, album_basename=basename,
                          album_path=f'/lib/Jazz/Bebop/{artist}/{basename}')


def test_check_album_naming_clean_album_has_no_reasons():
    pp = _album_pp('[1959] Kind of Blue')
    tags = _tracks(['Jazz'], dates=['1959'], albums=['Kind of Blue'])
    reasons, album_key, rename_needed, album_value = check_album_naming(pp, tags)
    assert reasons == []
    assert album_key == ('1959', 'Kind of Blue')
    assert rename_needed is False
    assert album_value == 'Kind of Blue'


def test_check_album_naming_unbracketed_folder_is_malformed_not_rename_needed():
    pp = _album_pp('Old Name')
    tags = _tracks(['Jazz'], dates=['1959'], albums=['Kind of Blue'])
    reasons, album_key, rename_needed, album_value = check_album_naming(pp, tags)
    assert reasons == ["album folder name is not '[YYYY] Title'"]
    assert album_key is None
    assert rename_needed is False


def test_check_album_naming_wrong_bracket_is_rename_needed():
    pp = _album_pp('[1958] Kind of Blue')
    tags = _tracks(['Jazz'], dates=['1959'], albums=['Kind of Blue'])
    reasons, album_key, rename_needed, album_value = check_album_naming(pp, tags)
    assert rename_needed is True
    assert album_key == ('1959', 'Kind of Blue')


def test_check_album_naming_year_letter_suffix():
    pp = _album_pp('[1959a] Kind of Blue')
    tags = _tracks(['Jazz'], dates=['1959'], albums=['Kind of Blue'])
    reasons, album_key, rename_needed, album_value = check_album_naming(pp, tags)
    assert any('letter suffix' in r for r in reasons)
    assert rename_needed is True  # a fixable symptom of the same bracket problem


def test_check_album_naming_missing_date_blocks_derivation():
    pp = _album_pp('[1959] Kind of Blue')
    tags = _tracks(['Jazz'], dates=[''], albums=['Kind of Blue'])
    reasons, album_key, rename_needed, album_value = check_album_naming(pp, tags)
    assert album_key is None
    assert album_value == 'Kind of Blue'

################################################################################
### classify_album
################################################################################

def test_classify_album_skipped_when_filed_correctly():
    pp = _popular_path(super_genre='Jazz', genre_segments=['Bebop'])
    row = classify_album(
        '/lib', pp, ['Bebop'], SCHEMA, album_value='A', earliest='1949',
    )
    assert row['status'] == 'skipped'
    assert row['new_genre_tag'] == 'Bebop'


def test_classify_album_wrong_super_genre_is_planned():
    pp = _popular_path(super_genre='Rock', genre_segments=['Bebop'])
    row = classify_album('/lib', pp, ['Bebop'], SCHEMA)
    assert row['status'] == 'planned'
    assert row['new_super_genre'] == 'Jazz'
    assert row['new_path'].startswith('/lib/Jazz/Bebop/')


def test_classify_album_missing_genre_is_flagged():
    pp = _popular_path()
    row = classify_album('/lib', pp, [''], SCHEMA)
    assert row['status'] == 'flagged'
    assert 'missing GENRE' in row['flag_reason']


def test_classify_album_disallowed_genre_is_flagged():
    pp = _popular_path()
    row = classify_album('/lib', pp, ['NotAGenre'], SCHEMA)
    assert row['status'] == 'flagged'
    assert "'NotAGenre' is not an allowed genre" in row['flag_reason']


def test_classify_album_new_genre_tag_rescues_case_drift():
    pp = _popular_path(super_genre='Jazz', genre_segments=['Bebop'])
    row = classify_album('/lib', pp, ['bebop'], SCHEMA)
    # raw 'bebop' isn't allowed -> flagged, but the preview still rescues it
    assert row['status'] == 'flagged'
    assert row['new_genre_tag'] == 'Bebop'


def test_classify_album_artist_reasons_and_suggestion_carried_through():
    pp = _popular_path()
    row = classify_album(
        '/lib', pp, ['Bebop'],
        SCHEMA, artist_reasons=["some shape problem -- set new_artist='Davis, Miles'"],
        suggested_artist='Davis, Miles',
    )
    assert row['status'] == 'flagged'
    assert row['new_artist'] == 'Davis, Miles'


def test_classify_album_safe_rename_is_planned_with_blank_flag_reason():
    pp = _popular_path(super_genre='Jazz', genre_segments=['Bebop'], album_basename='Old')
    row = classify_album(
        '/lib', pp, ['Bebop'], SCHEMA,
        album_reasons=["album folder name is not '[YYYY] Title'"],
        rename_needed=True, album_value='A', earliest='1949',
    )
    assert row['status'] == 'planned'
    assert row['flag_reason'] == ''
    assert row['new_path'] == '/lib/Jazz/Bebop/Davis, Miles/[1949] A'


def test_classify_album_new_album_and_new_date_preview():
    pp = _popular_path(super_genre='Jazz', genre_segments=['Bebop'])
    row = classify_album('/lib', pp, ['Bebop'], SCHEMA, album_value='kind of blue', earliest='1959')
    assert row['new_album'] == 'Kind of Blue'
    assert row['new_date'] == '1959'

################################################################################
### new_album_path
################################################################################

def test_new_album_path_default_basename_preserves_current_behavior():
    pp = _popular_path(genre_segments=['Bebop'], album_basename='[1949] A')
    assert new_album_path('/lib', pp, 'Jazz', 'Bebop') == '/lib/Jazz/Bebop/Davis, Miles/[1949] A'


def test_new_album_path_basename_override():
    pp = _popular_path(genre_segments=['Bebop'])
    assert new_album_path('/lib', pp, 'Jazz', 'Bebop', basename='[1950] B') == \
        '/lib/Jazz/Bebop/Davis, Miles/[1950] B'

################################################################################
### collect_album_tracks
################################################################################

def test_collect_album_tracks_reads_title(tmp_path, mocker):
    album = tmp_path / "Album"
    album.mkdir()
    track = album / "01.flac"
    track.write_text("dummy")
    audio = _FakeAudio({'GENRE': ['Jazz'], 'ARTIST': ['Davis'], 'TITLE': ['So What']})
    mocker.patch('src.standardize_popular.FLAC', return_value=audio)

    sample_path, track_tags, scan = collect_album_tracks(str(album))
    assert sample_path == str(track)
    assert track_tags[0]['title'] == 'So What'

################################################################################
### find_genre_folder_problems (exploded per album)
################################################################################

def test_find_genre_folder_problems_flags_every_album_under_a_bad_super_genre(tmp_path):
    root = tmp_path / "lib"
    bad = root / "NotASuperGenre"
    a1 = bad / "Genre" / "Artist" / "[1960] A"
    a2 = bad / "Genre" / "Artist" / "[1960] B"
    a1.mkdir(parents=True)
    a2.mkdir(parents=True)

    rows = find_genre_folder_problems([str(a1), str(a2)], str(root), str(root), SCHEMA)
    assert {r['path'] for r in rows} == {str(a1), str(a2)}
    assert all(r['type'] == 'genre-folder' for r in rows)
    assert all("not one of the ten Super-Genre" in r['flag_reason'] for r in rows)


def test_find_genre_folder_problems_flags_every_album_under_a_bad_genre_folder(tmp_path):
    root = tmp_path / "lib"
    bad = root / "Jazz" / "NotAGenre"
    a1 = bad / "Artist" / "[1960] A"
    a1.mkdir(parents=True)

    rows = find_genre_folder_problems([str(a1)], str(root), str(root), SCHEMA)
    assert len(rows) == 1
    assert rows[0]['path'] == str(a1)
    assert "not an allowed genre for 'Jazz'" in rows[0]['flag_reason']


def test_find_genre_folder_problems_no_rows_for_allowed_folders(tmp_path):
    root = tmp_path / "lib"
    good = root / "Jazz" / "Bebop" / "Artist" / "[1960] A"
    good.mkdir(parents=True)
    assert find_genre_folder_problems([str(good)], str(root), str(root), SCHEMA) == []

################################################################################
### find_disallowed_groupings (exploded per album)
################################################################################

def test_find_disallowed_groupings_flags_every_album_under_a_bad_grouping(tmp_path):
    root = tmp_path / "lib"
    a1 = root / "Jazz" / "Bebop" / "Davis, Miles" / "Not A Grouping" / "[1960] A"
    a2 = root / "Jazz" / "Bebop" / "Davis, Miles" / "Not A Grouping" / "[1961] B"
    a1.mkdir(parents=True)
    a2.mkdir(parents=True)

    rows = find_disallowed_groupings([str(a1), str(a2)], str(root), SCHEMA)
    assert {r['path'] for r in rows} == {str(a1), str(a2)}
    assert all(r['type'] == 'grouping-folder' for r in rows)


def test_find_disallowed_groupings_no_row_for_allowed_grouping(tmp_path):
    root = tmp_path / "lib"
    a1 = root / "Jazz" / "Bebop" / "Davis, Miles" / "Studio" / "[1960] A"
    a1.mkdir(parents=True)
    assert find_disallowed_groupings([str(a1)], str(root), SCHEMA) == []


def test_find_disallowed_groupings_no_row_when_no_grouping_folder(tmp_path):
    root = tmp_path / "lib"
    a1 = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1960] A"
    a1.mkdir(parents=True)
    assert find_disallowed_groupings([str(a1)], str(root), SCHEMA) == []

################################################################################
### classify_album_from_tags: artist-folder row emitted per disagreeing album
################################################################################

def test_classify_album_from_tags_emits_artist_folder_row_for_non_conforming_album(tmp_path):
    root = tmp_path / "lib"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1960] A"
    album.mkdir(parents=True)
    pp = _popular_path(
        artist='Davis, Miles', genre_segments=['Bebop'],
        album_path=str(album), album_basename='[1960] A',
    )
    tags = [
        {'genre': 'Bebop', 'artist': 'Coltrane, John', 'album_artist': '', 'date': '1960',
         'album': 'A', 'title': '', 'discnumber': '', 'tracknumber': '1',
         'disc_folder': None, 'file_basename': '01.flac', 'full_path': str(album / '01.flac')},
    ]
    bundle = classify_album_from_tags(str(album), pp, tags, ({}, {}), str(root), SCHEMA)
    extra_types = [r['type'] for r in bundle['extra_rows']]
    assert extra_types == ['artist-folder']
    artist_row = bundle['extra_rows'][0]
    assert artist_row['path'] == str(album)
    assert artist_row['status'] == 'flagged'


def test_classify_album_from_tags_no_artist_folder_row_when_conforming(tmp_path):
    root = tmp_path / "lib"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1960] A"
    album.mkdir(parents=True)
    pp = _popular_path(
        artist='Davis, Miles', genre_segments=['Bebop'],
        album_path=str(album), album_basename='[1960] A',
    )
    tags = [
        {'genre': 'Bebop', 'artist': 'Davis, Miles', 'album_artist': '', 'date': '1960',
         'album': 'A', 'title': '', 'discnumber': '', 'tracknumber': '1',
         'disc_folder': None, 'file_basename': '01.flac', 'full_path': str(album / '01.flac')},
    ]
    bundle = classify_album_from_tags(str(album), pp, tags, ({}, {}), str(root), SCHEMA)
    assert bundle['extra_rows'] == []

################################################################################
### find_album_name_collisions (one row per colliding album)
################################################################################

def test_find_album_name_collisions_one_row_per_colliding_album():
    key_records = {}
    pp1 = _popular_path(album_path='/lib/Jazz/Bebop/Davis, Miles/[1970] Live-Evil')
    pp2 = _popular_path(album_path='/lib/Jazz/Fusion/Davis, Miles/[1970] Live Evil')
    record_album_key(key_records, 'Davis, Miles', pp1, ('1970', 'Live-Evil'))
    record_album_key(key_records, 'Davis, Miles', pp2, ('1970', 'Live-Evil'))

    rows = find_album_name_collisions(key_records)
    assert len(rows) == 2
    assert {r['path'] for r in rows} == {pp1.album_path, pp2.album_path}
    for row in rows:
        assert row['type'] == 'album-collision'
        other = pp2.album_path if row['path'] == pp1.album_path else pp1.album_path
        assert other in row['flag_reason']


def test_find_album_name_collisions_no_row_for_a_single_album():
    key_records = {}
    pp1 = _popular_path()
    record_album_key(key_records, 'Davis, Miles', pp1, ('1970', 'Live-Evil'))
    assert find_album_name_collisions(key_records) == []

################################################################################
### apply_popular_rows: artist-folder / album-collision rows apply like album rows
################################################################################

def test_apply_popular_rows_applies_artist_folder_retag(tmp_path, mocker):
    album = tmp_path / "Davis, Miles" / "[1960] A"
    album.mkdir(parents=True)
    (album / "01.flac").write_text("dummy")
    audio = _FakeAudio({'ARTIST': ['Coltrane, John']})
    mocker.patch('src.standardize_popular.FLAC', return_value=audio)

    row = {key: '' for key in POPULAR_FIELDNAMES}
    row.update({'type': 'artist-folder', 'path': str(album), 'new_artist': 'Davis, Miles'})

    errors = apply_popular_rows([row], str(tmp_path), SCHEMA)
    assert errors == []
    assert audio.tags['ARTIST'] == ['Davis, Miles']


def test_apply_popular_rows_applies_album_collision_move(tmp_path):
    src = tmp_path / "Old"
    src.mkdir()
    dest = tmp_path / "New"

    row = {key: '' for key in POPULAR_FIELDNAMES}
    row.update({'type': 'album-collision', 'path': str(src), 'new_path': str(dest)})

    errors = apply_popular_rows([row], str(tmp_path), SCHEMA)
    assert errors == []
    assert dest.is_dir()
    assert not src.exists()


def test_apply_popular_rows_rejects_both_move_and_retag():
    row = {key: '' for key in POPULAR_FIELDNAMES}
    row.update({'type': 'album', 'path': '/x', 'new_path': '/y', 'new_artist': 'Z'})
    errors = apply_popular_rows([row], '/lib', SCHEMA)
    assert len(errors) == 1
    assert 'cannot be both' in errors[0]

################################################################################
### apply_grouping_rename (per-album move; empties the Grouping folder)
################################################################################

def test_apply_grouping_rename_moves_one_album_and_deletes_emptied_folder(tmp_path):
    root = tmp_path / "lib"
    grouping_dir = root / "Jazz" / "Bebop" / "Davis, Miles" / "Not A Grouping"
    album = grouping_dir / "[1960] A"
    album.mkdir(parents=True)

    row = {
        'path': str(album), 'super_genre': 'Jazz', 'genre_folder': 'Bebop',
        'artist': 'Davis, Miles', 'new_grouping': 'Studio', 'new_path': '',
    }
    errors = apply_grouping_rename(row, str(root), SCHEMA)

    assert errors == []
    new_album = root / "Jazz" / "Bebop" / "Davis, Miles" / "Studio" / "[1960] A"
    assert new_album.is_dir()
    assert not grouping_dir.exists()  # emptied Grouping folder cleaned up


def test_apply_grouping_rename_rejects_unknown_grouping(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    row = {
        'path': str(album), 'super_genre': 'Jazz', 'genre_folder': 'Bebop',
        'artist': 'Davis, Miles', 'new_grouping': 'NotAllowed', 'new_path': '',
    }
    errors = apply_grouping_rename(row, str(tmp_path), SCHEMA)
    assert len(errors) == 1
    assert 'not an allowed grouping' in errors[0]

################################################################################
### cleanup_empty_ancestors
################################################################################

def test_cleanup_empty_ancestors_removes_empty_chain_stopping_at_super_genre(tmp_path):
    root = tmp_path / "lib"
    leaf = root / "Jazz" / "Bebop" / "Artist"
    leaf.mkdir(parents=True)
    cleanup_empty_ancestors(str(leaf), str(root))
    assert not (root / "Jazz" / "Bebop").exists()
    assert (root / "Jazz").is_dir()  # Super-Genre folder survives even empty

################################################################################
### _stage_titlecase / POPULAR_TRIM_KEYS
################################################################################

def test_stage_titlecase_titlecases_album_and_title():
    audio = _FakeAudio({'ALBUM': ['kind of blue'], 'TITLE': ['so what']})
    assert _stage_titlecase(audio, SCHEMA) is True
    assert audio.tags['ALBUM'] == ['Kind of Blue']
    assert audio.tags['TITLE'] == ['So What']


def test_stage_titlecase_genre_rescues_case_drift_but_leaves_valid_value_alone():
    audio = _FakeAudio({'GENRE': ['bebop']})
    assert _stage_titlecase(audio, SCHEMA) is True
    assert audio.tags['GENRE'] == ['Bebop']

    audio2 = _FakeAudio({'GENRE': ['R&B']})
    assert _stage_titlecase(audio2, SCHEMA) is False
    assert audio2.tags['GENRE'] == ['R&B']


def test_stage_titlecase_sorts_artist_alphabetically():
    audio = _FakeAudio({'ARTIST': ['the who; pixies']})
    assert _stage_titlecase(audio, SCHEMA) is True
    assert audio.tags['ARTIST'] == ['Pixies; The Who']


def test_stage_titlecase_writes_a_reordered_artist_tag_as_one_comment():
    # Two native ARTIST comments, out of order -- fixing the order writes
    # a single joined comment, not two re-ordered ones.
    audio = _FakeAudio({'ARTIST': ['The Who', 'Pixies']})
    assert _stage_titlecase(audio, SCHEMA) is True
    assert audio.tags['ARTIST'] == ['Pixies; The Who']


def test_stage_titlecase_leaves_an_already_sorted_multivalue_artist_tag_untouched():
    # _stage_titlecase only writes when the joined value itself changes --
    # collapsing an already-sorted raw multi-comment tag on its own is
    # collapse_multivalue_tags' job (run first in _apply_album_tag_edits),
    # not this function's.
    audio = _FakeAudio({'ARTIST': ['Pixies', 'The Who']})
    assert _stage_titlecase(audio, SCHEMA) is False
    assert audio.tags['ARTIST'] == ['Pixies', 'The Who']


def test_stage_titlecase_leaves_an_exception_artist_untouched():
    # 'ABBA' is a real entry in config/library-schema.yml's
    # titlecase_exceptions.artist -- without it, titlecase would mangle
    # this to 'Abba' (see tag_normalize.titlecase_unless_excepted).
    audio = _FakeAudio({'ARTIST': ['ABBA']})
    assert _stage_titlecase(audio, SCHEMA) is False
    assert audio.tags['ARTIST'] == ['ABBA']


def test_stage_titlecase_leaves_an_exception_album_artist_untouched():
    audio = _FakeAudio({'ALBUMARTIST': ['AC/DC']})
    assert _stage_titlecase(audio, SCHEMA) is False
    assert audio.tags['ALBUMARTIST'] == ['AC/DC']


def test_stage_titlecase_still_sorts_a_list_containing_an_exception():
    audio = _FakeAudio({'ARTIST': ['the who; ABBA']})
    assert _stage_titlecase(audio, SCHEMA) is True
    assert audio.tags['ARTIST'] == ['ABBA; The Who']


def test_popular_trim_keys_excludes_disc_and_track_number():
    assert 'DISCNUMBER' not in POPULAR_TRIM_KEYS
    assert 'TRACKNUMBER' not in POPULAR_TRIM_KEYS
    assert 'ARTIST' in POPULAR_TRIM_KEYS
    assert 'GENRE' in POPULAR_TRIM_KEYS

################################################################################
### process_album_live: unconditional trim/titlecase, real post-edit non_conforming
################################################################################

def test_process_album_live_trims_and_titlecases_unconditionally(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1960] a"
    album.mkdir(parents=True)
    track = album / "01 - Track.flac"
    track.write_text("dummy")
    audio = _FakeAudio({
        'GENRE': [' bebop '], 'ARTIST': [' Davis, Miles '], 'ALBUM': [' a '],
        'DATE': ['1960'], 'TRACKNUMBER': ['1'],
    })
    mocker.patch('src.standardize_popular.FLAC', return_value=audio)

    bundle = process_album_live(str(album), str(root), SCHEMA)

    assert bundle is not None
    assert bundle['errors'] == []
    assert audio.tags['GENRE'] == ['Bebop']
    assert audio.tags['ARTIST'] == ['Davis, Miles']
    assert audio.tags['ALBUM'] == ['A']


def test_process_album_live_collapses_a_raw_multivalue_tag(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1960] a"
    album.mkdir(parents=True)
    track = album / "01 - Track.flac"
    track.write_text("dummy")
    # DATE holds two raw native comments -- _stage_titlecase has no DATE
    # logic of its own, so this isolates the new collapse_multivalue_tags
    # step run first in _apply_album_tag_edits.
    audio = _FakeAudio({
        'GENRE': ['Bebop'], 'ARTIST': ['Davis, Miles'], 'ALBUM': ['A'],
        'DATE': ['1960', '1960'], 'TRACKNUMBER': ['1'],
    })
    mocker.patch('src.standardize_popular.FLAC', return_value=audio)

    bundle = process_album_live(str(album), str(root), SCHEMA)

    assert bundle['errors'] == []
    assert audio.tags['DATE'] == ['1960; 1960']


def test_process_album_live_non_conforming_reflects_post_edit_state(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1960] A"
    album.mkdir(parents=True)
    track = album / "01 - Track.flac"
    track.write_text("dummy")
    # Trimming alone makes this conformant: folder is clean, tag has stray space.
    audio = _FakeAudio({
        'GENRE': ['Bebop'], 'ARTIST': [' Davis, Miles'], 'ALBUM': ['A'],
        'DATE': ['1960'], 'TRACKNUMBER': ['1'],
    })
    mocker.patch('src.standardize_popular.FLAC', return_value=audio)

    bundle = process_album_live(str(album), str(root), SCHEMA)
    assert bundle['non_conforming'] is False
    assert audio.tags['ARTIST'] == ['Davis, Miles']

################################################################################
### run_dry_run / run_live / run_apply
################################################################################

def test_run_dry_run_writes_report_and_retag_companions(tmp_path, mocker):
    root = tmp_path / "lib"
    tracks = _make_album(root, "Jazz/Bebop/Davis, Miles/[1960] A", ["01.flac"])
    audios = _genre_audios(tracks, genre='Bebop', date='1960', album='A')
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    out = tmp_path / "report.csv"
    run_dry_run(Namespace(dir=str(root), dry_run=True, file_list=None, output_file=str(out),
                           scope_file=None, album_list=None, album_list_out=None, jobs=1))

    assert out.is_file()
    assert (tmp_path / "report_genres.csv").is_file()
    assert (tmp_path / "report_artists.csv").is_file()
    assert (tmp_path / "report_albums.csv").is_file()
    assert (tmp_path / "report_titles.csv").is_file()
    with open(out, newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert rows == []  # already filed correctly -> skipped, not written


def test_run_live_applies_naming_rename_and_writes_companions(tmp_path, mocker):
    root = tmp_path / "lib"
    # A bracketed-but-wrong name is the "safe rename" case (rename_needed);
    # a folder with no bracket at all is fundamentally malformed and stays
    # flag-only, by design.
    tracks = _make_album(root, "Jazz/Bebop/Davis, Miles/[1900] Wrong", ["01.flac"])
    audios = _genre_audios(tracks, genre='Bebop', date='1960', album='A')
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    out = tmp_path / "review.csv"
    run_live(Namespace(dir=str(root), output_file=str(out), scope_file=None,
                        album_list=None, album_list_out=None, jobs=1))

    new_album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1960] A"
    assert new_album.is_dir()
    assert (tmp_path / "review_genres.csv").is_file()


def test_run_apply_moves_planned_row(tmp_path):
    root = tmp_path / "lib"
    src = root / "Jazz" / "Bebop" / "Davis, Miles" / "Old"
    src.mkdir(parents=True)
    (src / "01.flac").write_text("dummy")
    dest = root / "Jazz" / "Bebop" / "Davis, Miles" / "New"

    row = {key: '' for key in POPULAR_FIELDNAMES}
    row.update({'type': 'album', 'path': str(src), 'status': 'planned', 'new_path': str(dest)})
    plan = tmp_path / "plan.csv"
    _write_report(plan, [row])

    run_apply(Namespace(dir=str(root), file_list=str(plan), dry_run=False, output_file=None))
    assert dest.is_dir()
    assert not src.exists()


def test_run_apply_retag_requires_output_file(tmp_path):
    map_csv = tmp_path / "report_genres.csv"
    with open(map_csv, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['original_genre', 'new_genre'])
        writer.writerow(['Old', 'New'])

    root = tmp_path / "lib"
    root.mkdir()
    with pytest.raises(ValueError, match="--output-file is required"):
        run_apply(Namespace(dir=str(root), file_list=str(map_csv), dry_run=False, output_file=None))

################################################################################
### POPULAR_RETAG_KINDS registration
################################################################################

def test_popular_retag_kinds_cover_genre_artist_album_title():
    assert {k.key for k in POPULAR_RETAG_KINDS} == {'genre', 'artist', 'album', 'title'}


def test_popular_retag_kinds_artist_pools_two_groups():
    artist_kind = next(k for k in POPULAR_RETAG_KINDS if k.key == 'artist')
    assert len(artist_kind.groups) == 2
    record_keys = {g.record_key for g in artist_kind.groups}
    assert record_keys == {'artist', 'album_artist'}

################################################################################
### Dead code stays dead
################################################################################

def test_removed_functions_are_gone():
    import src.standardize_popular as module
    for name in (
        'apply_live_whitespace_cleanup', 'apply_tag_whitespace_cleanup',
        '_decide_whitespace_trims', 'find_artist_folder_problems', 'record_artist_folder',
    ):
        assert not hasattr(module, name), f"{name} should have been removed"
