################################################################################
### test_standardize_popular.py
### Copyright (c) 2026, Joshua J Hamilton
################################################################################

################################################################################
### Import packages
################################################################################

import csv
import logging
import os
import unicodedata
from argparse import Namespace

import pytest

import src.standardize_popular as _sp
# Bare import, not src.utils: src/standardize_popular.py itself does
# `from utils import ...` (per pytest.ini's pythonpath=src), so its internal
# calls resolve via sys.modules['utils'] -- a different module object from
# sys.modules['src.utils']. Patching the latter would silently miss calls
# made from inside utils.py's own functions.
import utils as _utils
from src.popular import PopularPath, decompose_popular_track_path
from src.schema import get_schema
from src.standardize import find_album_folders
from src.standardize_popular import (
    POPULAR_REPORT_FIELDNAMES,
    apply_artist_retag,
    apply_genre_move,
    apply_grouping_rename,
    apply_live_whitespace_cleanup,
    apply_popular_rows,
    apply_tag_whitespace_cleanup,
    build_popular_report,
    canonical_artist_name,
    check_album_artist,
    check_album_naming,
    classify_album,
    cleanup_empty_ancestors,
    collect_album_tracks,
    find_album_folders_under_paths,
    find_album_name_collisions,
    find_artist_folder_problems,
    find_disallowed_groupings,
    find_genre_folder_problems,
    is_compound_album_basename,
    is_four_digit_year,
    map_album_colons,
    new_album_path,
    process_album_live,
    read_popular_file_list,
    read_scoped_album_paths,
    record_album_key,
    run_apply,
    run_dry_run,
    run_live,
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


def _genre_audios(tracks, **genre_audio_kwargs):
    """
    Build a path -> _genre_audio dict for one album's track files, writing
    each file and giving each a TRACKNUMBER equal to its 1-based position
    (padded to the album's track count). Use this instead of a shared
    return_value / hand-rolled loop so the disc/track check sees a valid
    1..N TRACKNUMBER sequence and doesn't flag the album.
    """
    width = len(str(len(tracks)))
    audios = {}
    for index, path in enumerate(tracks, start=1):
        path.write_text("dummy")
        audios[str(path)] = _genre_audio(
            tracknumber=str(index).zfill(width), **genre_audio_kwargs
        )
    return audios


def _tracks(genres, artists=None, album_artists=None, dates=None, albums=None):
    """
    Build a track_tags list (collect_album_tracks' shape) from parallel
    lists. artists defaults to the _popular_path default folder name so a
    genre-only test raises no ARTIST flags; album_artists defaults to '';
    dates and albums default to '' (so a genre/artist-only test does not
    have to care about ALBUM naming).
    """
    n = len(genres)
    artists = artists if artists is not None else ['Davis, Miles'] * n
    album_artists = album_artists if album_artists is not None else [''] * n
    dates = dates if dates is not None else [''] * n
    albums = albums if albums is not None else [''] * n
    return [
        {'genre': g, 'artist': a, 'album_artist': aa, 'date': d, 'album': al}
        for g, a, aa, d, al in zip(genres, artists, album_artists, dates, albums)
    ]


def _genre_audio(genre, artist='Davis, Miles', album_artist=None, date=None, album=None,
                 discnumber=None, tracknumber='1'):
    # tracknumber defaults to '1' so a single-track fixture passes the
    # disc/track check; multi-track fixtures pass explicit values (or use
    # _genre_audios, which numbers them 1..N).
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
        # mutagen VComment keys are case-insensitive: setting one replaces
        # any existing case variant.
        for existing in [k for k in self.tags if k.lower() == key.lower() and k != key]:
            del self.tags[existing]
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


def test_classify_album_safe_rename_is_planned_with_blank_flag_reason():
    # rename_needed=True with album_reasons present, genre already correct:
    # the row is planned (not flagged), and album_reasons don't leak into
    # flag_reason -- they're symptoms of the one fixable fact the rename
    # resolves.
    popular_path = _popular_path(genre_segments=['Bebop'])
    row = classify_album(
        '/lib', popular_path, ['Bebop'], SCHEMA,
        album_reasons=["year has a letter suffix ('[1949a]'); use '[1949]'"],
        new_album='[1949] Kind of Blue', rename_needed=True,
    )

    assert row['status'] == 'planned'
    assert row['flag_reason'] == ''
    assert row['new_path'] == '/lib/Jazz/Bebop/Davis, Miles/[1949] Kind of Blue'


def test_classify_album_safe_rename_combined_with_genre_move():
    # genre is also wrong: one row, one destination reflecting both fixes.
    popular_path = _popular_path(super_genre='Rock', genre_segments=['Bebop'],
                                  album_path='/lib/Rock/Bebop/Davis, Miles/[1949a] A')
    row = classify_album(
        '/lib', popular_path, ['Bebop'], SCHEMA,
        album_reasons=["year has a letter suffix ('[1949a]'); use '[1949]'"],
        new_album='[1949] Kind of Blue', rename_needed=True,
    )

    assert row['status'] == 'planned'
    assert row['flag_reason'] == ''
    assert row['new_super_genre'] == 'Jazz'
    assert row['new_path'] == '/lib/Jazz/Bebop/Davis, Miles/[1949] Kind of Blue'


def test_classify_album_safe_rename_still_flagged_alongside_artist_reasons():
    # rename_needed=True but an unrelated ARTIST problem also fires --
    # album_reasons are still dropped, but the artist reason keeps the row
    # flagged (rename_needed only ever excuses album_reasons).
    popular_path = _popular_path(genre_segments=['Bebop'])
    row = classify_album(
        '/lib', popular_path, ['Bebop'], SCHEMA,
        artist_reasons=["compilation billed to 'Davis, Miles'; ALBUMARTIST reads X"],
        album_reasons=["year has a letter suffix ('[1949a]'); use '[1949]'"],
        new_album='[1949] Kind of Blue', rename_needed=True,
    )

    assert row['status'] == 'flagged'
    assert row['new_path'] == ''
    assert row['flag_reason'] == "compilation billed to 'Davis, Miles'; ALBUMARTIST reads X"

################################################################################
### new_album_path
################################################################################

def test_new_album_path_default_basename_preserves_current_behavior():
    popular_path = _popular_path(grouping='Studio')
    assert new_album_path('/lib', popular_path, 'Jazz', 'Bebop') == (
        '/lib/Jazz/Bebop/Davis, Miles/Studio/[1949] A'
    )


def test_new_album_path_basename_override():
    popular_path = _popular_path(grouping='Studio')
    assert new_album_path('/lib', popular_path, 'Jazz', 'Bebop', basename='[1949] Kind of Blue') == (
        '/lib/Jazz/Bebop/Davis, Miles/Studio/[1949] Kind of Blue'
    )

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

def test_check_album_artist_folder_colon_stands_in_for_tag_slash():
    # macOS Finder stores 'AC/DC' as the folder 'AC:DC'; the tag keeps '/'.
    # canonical_artist_name folds both sides, so the identity matches and
    # nothing is flagged.
    pp = _popular_path(super_genre='Rock', genre_segments=['Hard Rock'], artist='AC:DC')
    reasons, non_conforming, effective = check_album_artist(
        pp, _tracks(['Hard Rock', 'Hard Rock'], artists=['AC/DC', 'AC/DC']),
    )
    assert reasons == []
    assert non_conforming is False
    assert effective == {'AC/DC'}

def test_check_album_artist_folder_backslash_stands_in_for_tag_slash():
    pp = _popular_path(super_genre='Rock', genre_segments=['Rock'],
                       artist='John and Yoko \\ Plastic Ono Band')
    reasons, non_conforming, _ = check_album_artist(
        pp, _tracks(['Rock'], artists=['John and Yoko / Plastic Ono Band']),
    )
    assert reasons == []
    assert non_conforming is False

def test_check_album_artist_still_flags_a_real_mismatch_under_a_colon_folder():
    pp = _popular_path(super_genre='Rock', genre_segments=['Hard Rock'], artist='AC:DC')
    reasons, non_conforming, _ = check_album_artist(
        pp, _tracks(['Hard Rock', 'Hard Rock'], artists=['AC/DC', 'ACDC']),
    )
    assert non_conforming is True
    # the shape-mismatch reason (always last) speaks in the canonical (tag)
    # form the user sees in Finder
    assert "'AC/DC'" in reasons[-1]
    assert 'AC:DC' not in reasons[-1]

def test_check_album_artist_flags_padded_artist_alongside_the_shape_problem_it_causes():
    # a stray space makes the tag genuinely unequal to the folder (exact
    # match, no trimming), so it also trips the shape check -- both the
    # whitespace defect and the resulting mismatch are reported
    pp = _popular_path()
    reasons, non_conforming, _ = check_album_artist(
        pp, _tracks(['Bebop', 'Bebop'], artists=['Davis, Miles ', 'Davis, Miles']),
    )
    assert 'ARTIST has leading/trailing whitespace on 1 of 2 track(s)' in reasons
    assert len(reasons) == 2
    assert non_conforming is True

def test_check_album_artist_whitespace_flagged_even_when_shape_is_conformant():
    # folder and every track's ARTIST carry the identical leading space --
    # the exact-match shape check sees no problem, but the whitespace
    # itself is still a defect and gets its own reason on both sides.
    pp = _popular_path(artist=' Davis, Miles')
    reasons, non_conforming, _ = check_album_artist(
        pp, _tracks(['Bebop'], artists=[' Davis, Miles']),
    )
    assert non_conforming is False
    assert set(reasons) == {
        'artist folder name has leading/trailing whitespace',
        'ARTIST has leading/trailing whitespace on 1 of 1 track(s)',
    }

def test_check_album_artist_flags_padded_albumartist_alongside_a_real_shape_problem():
    pp = _popular_path()
    reasons, _, _ = check_album_artist(
        pp, _tracks(['Bebop'], artists=['Guest, A'], album_artists=[' Davis, Miles']),
    )
    assert 'ALBUMARTIST has leading/trailing whitespace on 1 of 1 track(s)' in reasons
    # the padded value also fails the exact-match compilation shape check
    assert any('compilation billed to' in r for r in reasons)

def test_check_album_artist_ellipsis_with_no_edge_whitespace_is_clean():
    # the ellipsis-spacing rule is gone; an ellipsis with no leading or
    # trailing whitespace is fine, wherever it sits.
    name = '...And You Will Know Us by the Trail of Dead'
    pp = _popular_path(artist=name)
    reasons, non_conforming, _ = check_album_artist(pp, _tracks(['Rock'], artists=[name]))
    assert reasons == []
    assert non_conforming is False

def test_check_album_artist_leading_space_before_ellipsis_is_a_whitespace_defect():
    # a leading space is a plain whitespace defect now, even against an
    # ellipsis. Folder and tag carry the identical defect, so the
    # exact-match shape check is still conformant.
    name = ' ...And You Will Know Us by the Trail of Dead'
    pp = _popular_path(artist=name)
    reasons, non_conforming, _ = check_album_artist(pp, _tracks(['Rock'], artists=[name]))
    assert non_conforming is False
    assert set(reasons) == {
        'artist folder name has leading/trailing whitespace',
        'ARTIST has leading/trailing whitespace on 1 of 1 track(s)',
    }

################################################################################
### canonical_artist_name
################################################################################

def test_canonical_artist_name_maps_ascii_colon_and_backslash_to_slash():
    assert canonical_artist_name('AC:DC') == 'AC/DC'
    assert canonical_artist_name('John and Yoko : Plastic Ono Band') == 'John and Yoko / Plastic Ono Band'
    assert canonical_artist_name('AC\\DC') == 'AC/DC'
    assert canonical_artist_name('Davis, Miles') == 'Davis, Miles'
    assert canonical_artist_name('') == ''
    # full-width colon is a real colon, left alone
    assert canonical_artist_name('Godspeed You! Black Emperor：') == 'Godspeed You! Black Emperor：'

################################################################################
### map_album_colons / is_compound_album_basename
################################################################################

def test_map_album_colons_maps_ascii_colon_and_slashes_only():
    assert map_album_colons('Volume 2: The Sessions') == 'Volume 2 - The Sessions'
    assert map_album_colons('AC/DC \\ Live') == 'AC-DC - Live'
    # full-width colon and semicolon are left untouched (folder-only chars)
    assert map_album_colons('Volume 2： The Sessions') == 'Volume 2： The Sessions'
    assert map_album_colons('Monk Alone; Complete Solo') == 'Monk Alone; Complete Solo'
    assert map_album_colons('Kind of Blue') == 'Kind of Blue'


def test_is_compound_album_basename():
    assert is_compound_album_basename(
        '[1966a] Forest Flower (Live at Monterey) , [1968] Soundtrack'
    )
    assert not is_compound_album_basename('[1966] Forest Flower (Live at Monterey)')
    assert not is_compound_album_basename('Forest Flower')


def test_is_four_digit_year():
    assert is_four_digit_year('1975')
    # whitespace padding is its own defect (has_untrimmed_whitespace); once
    # trimmed the content itself is still a valid four-digit year
    assert is_four_digit_year('1975 ')
    assert is_four_digit_year(' 1975')
    assert not is_four_digit_year('1975-03-01')
    assert not is_four_digit_year('c. 1975')
    assert not is_four_digit_year('19750301')
    assert not is_four_digit_year('75')
    assert not is_four_digit_year('')
    assert not is_four_digit_year(None)

################################################################################
### check_album_naming
################################################################################

def _album_pp(basename, artist='Davis, Miles'):
    return _popular_path(
        genre_segments=['Bebop'], artist=artist,
        album_path=f'/lib/Jazz/Bebop/{artist}/{basename}', album_basename=basename,
    )


def test_check_album_naming_clean_album_has_no_reasons():
    reasons, key, rename_needed = check_album_naming(
        _album_pp('[1959] Kind of Blue'),
        _tracks(['Bebop', 'Bebop'], dates=['1959', '1959'],
                albums=['Kind of Blue', 'Kind of Blue']),
    )
    assert reasons == []
    assert key == ('1959', 'Kind of Blue')
    # folder already matches the derived name -- nothing to rename
    assert rename_needed is False


def test_check_album_naming_no_artist_folder_returns_empty():
    reasons, key, rename_needed = check_album_naming(
        _popular_path(artist=None, album_basename='[1959] X'), _tracks(['Bebop']),
    )
    assert (reasons, key, rename_needed) == ([], None, False)


def test_check_album_naming_malformed_folder_name_stops_early():
    reasons, key, rename_needed = check_album_naming(
        _album_pp('Kind of Blue'),
        _tracks(['Bebop'], dates=['1959'], albums=['Kind of Blue']),
    )
    assert reasons == ["album folder name is not '[YYYY] Title'"]
    assert key is None
    assert rename_needed is False


def test_check_album_naming_compound_folder():
    reasons, key, rename_needed = check_album_naming(
        _album_pp('[1966a] Forest Flower (Live at Monterey) , [1968] Soundtrack'),
        _tracks(['Bebop'], dates=['1966'], albums=['Forest Flower']),
    )
    assert len(reasons) == 1
    assert 'compound album folder' in reasons[0]
    assert key is None
    assert rename_needed is False


def test_check_album_naming_year_letter_suffix():
    reasons, key, rename_needed = check_album_naming(
        _album_pp('[1968b] In My Own Dream'),
        _tracks(['Bebop'], dates=['1968'], albums=['In My Own Dream']),
    )
    assert "year has a letter suffix ('[1968b]'); use '[1968]'" in reasons
    # the derived key still strips the letter, so a collision can be found
    assert key == ('1968', 'In My Own Dream')
    # the letter suffix is a symptom of the rename it needs, not a blocker
    assert rename_needed is True


def test_check_album_naming_missing_album_on_some_tracks():
    reasons, key, rename_needed = check_album_naming(
        _album_pp('[1959] Kind of Blue'),
        _tracks(['Bebop', 'Bebop'], dates=['1959', '1959'],
                albums=['Kind of Blue', '']),
    )
    assert 'missing ALBUM tag on 1 of 2 tracks' in reasons
    assert key is None
    assert rename_needed is False


def test_check_album_naming_mixed_album_across_tracks_flags_box_set():
    reasons, key, rename_needed = check_album_naming(
        _album_pp('[1996] Complete Bitches Brew Sessions'),
        _tracks(['Fusion', 'Fusion'], dates=['1969', '1970'],
                albums=['Bitches Brew', 'Big Fun']),
    )
    assert 'mixed ALBUM across tracks: Big Fun | Bitches Brew' in reasons
    assert key is None
    assert rename_needed is False


def test_check_album_naming_no_date_tag():
    reasons, key, rename_needed = check_album_naming(
        _album_pp('[1959] Kind of Blue'),
        _tracks(['Bebop'], albums=['Kind of Blue']),
    )
    assert 'no DATE tag on any track' in reasons
    assert key is None
    assert rename_needed is False


def test_check_album_naming_folder_year_not_earliest_date():
    reasons, key, rename_needed = check_album_naming(
        _album_pp('[1957] Birth of the Cool'),
        _tracks(['Bebop', 'Bebop'], dates=['1949', '1950'],
                albums=['Birth of the Cool', 'Birth of the Cool']),
    )
    assert 'folder year 1957 is not the earliest DATE tag (1949)' in reasons
    assert "expected '[1949] Birth of the Cool'" in '; '.join(reasons)
    assert key == ('1949', 'Birth of the Cool')
    # year mismatch is a symptom of the rename it needs, not a blocker
    assert rename_needed is True


def test_check_album_naming_folder_does_not_match_album_tag():
    reasons, key, rename_needed = check_album_naming(
        _album_pp('[1972] Close To The Edge'),
        _tracks(['Bebop'], dates=['1972'], albums=['Close to the Edge']),
    )
    assert reasons == [
        "folder name does not match the ALBUM tag; expected '[1972] Close to the Edge'"
    ]
    assert key == ('1972', 'Close to the Edge')
    assert rename_needed is True


def test_check_album_naming_maps_colon_when_deriving_expected_name():
    reasons, key, rename_needed = check_album_naming(
        _album_pp('[1999] Volume 2： The Bluegrass Sessions'),
        _tracks(['Bluegrass'], dates=['1999'],
                albums=['Volume 2: The Bluegrass Sessions']),
    )
    assert reasons == [
        "folder name does not match the ALBUM tag; "
        "expected '[1999] Volume 2 - The Bluegrass Sessions'"
    ]
    assert key == ('1999', 'Volume 2 - The Bluegrass Sessions')
    assert rename_needed is True


def test_check_album_naming_padded_album_blocks_derivation():
    # every track carries the identical padded value, so there's no "mixed
    # ALBUM" -- only the whitespace defect, which still blocks deriving a
    # key from it (its full text goes verbatim into the derived name).
    reasons, key, rename_needed = check_album_naming(
        _album_pp('[1959] Kind of Blue'),
        _tracks(['Bebop', 'Bebop'], dates=['1959', '1959'],
                albums=['Kind of Blue ', 'Kind of Blue ']),
    )
    assert reasons == ['ALBUM has leading/trailing whitespace on 2 of 2 tracks']
    assert key is None
    assert rename_needed is False


def test_check_album_naming_ellipsis_in_album_is_clean():
    # the ellipsis-spacing rule is gone; an ALBUM value with an ellipsis
    # (no leading/trailing whitespace) is fine and derives normally.
    reasons, key, rename_needed = check_album_naming(
        _album_pp('[1956] A New Sound...A New Star'),
        _tracks(['Bebop', 'Bebop'], dates=['1956', '1956'],
                albums=['A New Sound...A New Star', 'A New Sound...A New Star']),
    )
    assert reasons == []
    assert key == ('1956', 'A New Sound...A New Star')
    assert rename_needed is False

def test_check_album_naming_album_tag_with_leading_space_is_flagged_and_blocks_derivation():
    # leading whitespace on the ALBUM tag is its own reason and blocks
    # deriving album_key -- the full text goes verbatim into the derived
    # name (map_album_colons does not trim).
    reasons, key, rename_needed = check_album_naming(
        _album_pp('[2025]  ... Returns!'),
        _tracks(['Rock'], dates=['2025'], albums=[' ... Returns!']),
    )
    assert reasons == ['ALBUM has leading/trailing whitespace on 1 of 1 tracks']
    assert key is None
    assert rename_needed is False

def test_check_album_naming_padded_date_blocks_derivation():
    # a padded DATE is a defective DATE tag just like a malformed one --
    # don't trust extraction from it, so no album_key.
    reasons, key, rename_needed = check_album_naming(
        _album_pp('[1959] Kind of Blue'),
        _tracks(['Bebop', 'Bebop'], dates=[' 1959', '1959'],
                albums=['Kind of Blue', 'Kind of Blue']),
    )
    assert reasons == ['DATE has leading/trailing whitespace on 1 of 2 tracks']
    assert key is None
    assert rename_needed is False


def test_check_album_naming_malformed_date_blocks_derivation():
    # a full date, not a bare four-digit year -- is_four_digit_year rejects
    # it, and the malformed DATE blocks deriving album_key.
    reasons, key, rename_needed = check_album_naming(
        _album_pp('[1959] Kind of Blue'),
        _tracks(['Bebop', 'Bebop'], dates=['1959-08-17', '1959-08-17'],
                albums=['Kind of Blue', 'Kind of Blue']),
    )
    assert reasons == ['DATE is not a four-digit year on 2 of 2 tracks']
    assert key is None
    assert rename_needed is False


def test_check_album_naming_digits_run_together_date_blocks_derivation():
    # earliest_year's plain \d{4} search would otherwise extract '0817' (the
    # lexicographic min of '1959' and '0817') as the "year" -- is_four_digit_year
    # rejects the whole malformed value instead of letting that happen.
    reasons, key, rename_needed = check_album_naming(
        _album_pp('[1959] Kind of Blue'),
        _tracks(['Bebop', 'Bebop'], dates=['19590817', '19590817'],
                albums=['Kind of Blue', 'Kind of Blue']),
    )
    assert reasons == ['DATE is not a four-digit year on 2 of 2 tracks']
    assert key is None
    assert rename_needed is False


def test_check_album_naming_malformed_date_suppresses_year_disagreement_reason():
    # a malformed DATE gives no trustworthy earliest year, so the separate
    # "folder year is not the earliest DATE" reason must not also fire.
    reasons, key, rename_needed = check_album_naming(
        _album_pp('[1959] Kind of Blue'),
        _tracks(['Bebop', 'Bebop'], dates=['1960-01-01', '1960-01-01'],
                albums=['Kind of Blue', 'Kind of Blue']),
    )
    assert reasons == ['DATE is not a four-digit year on 2 of 2 tracks']
    assert key is None
    assert rename_needed is False


def test_check_album_naming_malformed_date_alongside_otherwise_clean_album():
    # ALBUM and folder name are both clean and already matching -- the
    # malformed DATE alone is still enough to flag and block derivation.
    reasons, key, rename_needed = check_album_naming(
        _album_pp('[1959] Kind of Blue'),
        _tracks(['Bebop', 'Bebop'], dates=['c. 1959', 'c. 1959'],
                albums=['Kind of Blue', 'Kind of Blue']),
    )
    assert reasons == ['DATE is not a four-digit year on 2 of 2 tracks']
    assert key is None
    assert rename_needed is False


def test_check_album_naming_padded_folder_basename_has_its_own_reason():
    # trailing space on the folder itself; once stripped it matches the
    # derived name exactly, so the generic "doesn't match" message (which
    # would just show two near-identical quoted strings) is suppressed.
    # No tag involved -- renaming to the always-clean new_album resolves
    # this too, so it counts as safe the same as the letter-suffix case.
    reasons, key, rename_needed = check_album_naming(
        _album_pp('[1959] Kind of Blue '),
        _tracks(['Bebop', 'Bebop'], dates=['1959', '1959'],
                albums=['Kind of Blue', 'Kind of Blue']),
    )
    assert reasons == ['album folder name has leading/trailing whitespace']
    assert key == ('1959', 'Kind of Blue')
    assert rename_needed is True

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
            'DATE': ['1959'],
            'ALBUM': ['Kind of Blue'],
        }),
        str(untagged): FakeAudio({}),
    }
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    sample_path, track_tags, _scan = collect_album_tracks(str(album))

    assert sample_path == str(tagged)
    assert track_tags == [
        {'genre': 'Bebop', 'artist': 'Davis, Miles; Coltrane, John',
         'album_artist': 'Davis, Miles', 'date': '1959', 'album': 'Kind of Blue',
         'discnumber': '', 'tracknumber': '', 'disc_folder': None,
         'file_basename': '01.flac', 'full_path': str(tagged)},
        {'genre': '', 'artist': '', 'album_artist': '', 'date': '', 'album': '',
         'discnumber': '', 'tracknumber': '', 'disc_folder': None,
         'file_basename': '02.flac', 'full_path': str(untagged)},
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

    _, track_tags, _scan = collect_album_tracks(str(album))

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

    sample_path, track_tags, _scan = collect_album_tracks(str(album))

    # the unreadable file still counts as the sample path candidate order
    # (it's a plain filename check, no FLAC() call), but contributes no
    # record since it couldn't be opened
    assert sample_path == str(good)
    assert track_tags == [
        {'genre': 'Bebop', 'artist': 'Davis, Miles', 'album_artist': '', 'date': '', 'album': '',
         'discnumber': '', 'tracknumber': '', 'disc_folder': None,
         'file_basename': '01.flac', 'full_path': str(good)},
    ]

def test_collect_album_tracks_no_flac_files_returns_none_sample():
    album_with_no_tracks = "/nonexistent/Album"
    assert collect_album_tracks(album_with_no_tracks)[:2] == (None, [])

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

def test_find_genre_folder_problems_ignores_synology_eadir(tmp_path):
    # Synology creates a hidden @eaDir sibling in the library root; it must
    # never be reported as an invalid Super-Genre folder.
    (tmp_path / "Jazz" / "Bebop").mkdir(parents=True)
    (tmp_path / "@eaDir").mkdir()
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
### find_album_name_collisions
################################################################################

def _record_key(records, identity, key, basename, album_path,
                super_genre='Jazz', genre_folder='Bebop'):
    records.setdefault(identity, {}).setdefault(key, []).append({
        'basename': basename, 'album_path': album_path,
        'super_genre': super_genre, 'genre_folder': genre_folder,
    })


def test_find_album_name_collisions_flags_two_folders_with_the_same_key():
    records = {}
    key = ('1970', 'Live-Evil')
    _record_key(records, 'Davis, Miles', key, '[1970] Live-Evil',
                '/lib/Jazz/Fusion/Davis, Miles/[1970] Live-Evil', genre_folder='Fusion')
    _record_key(records, 'Davis, Miles', key, '[1970] Live Evil',
                '/lib/Jazz/Jazz/Davis, Miles/[1970] Live Evil', genre_folder='Jazz')

    rows = find_album_name_collisions(records)

    assert len(rows) == 1
    assert rows[0]['type'] == 'album-collision'
    assert rows[0]['status'] == 'flagged'
    assert rows[0]['artist'] == 'Davis, Miles'
    assert rows[0]['album_tag'] == '[1970] Live-Evil'
    assert rows[0]['path'] == '/lib/Jazz/Fusion/Davis, Miles/[1970] Live-Evil'
    assert '[1970] Live Evil' in rows[0]['flag_reason']
    assert '[1970] Live-Evil' in rows[0]['flag_reason']
    assert rows[0]['new_path'] == ''


def test_find_album_name_collisions_no_row_for_unique_keys():
    records = {}
    _record_key(records, 'Davis, Miles', ('1959', 'Kind of Blue'),
                '[1959] Kind of Blue', '/lib/a')
    _record_key(records, 'Davis, Miles', ('1970', 'Live-Evil'),
                '[1970] Live-Evil', '/lib/b')
    assert find_album_name_collisions(records) == []


def test_find_album_name_collisions_same_key_under_two_identities_is_not_a_collision():
    records = {}
    _record_key(records, 'Davis, Miles', ('1970', 'Genius'), '[1970] Genius', '/lib/a')
    _record_key(records, 'Hancock, Herbie', ('1970', 'Genius'), '[1970] Genius', '/lib/b')
    assert find_album_name_collisions(records) == []


def test_record_album_key_skips_when_identity_or_key_is_none():
    records = {}
    pp = _album_pp('[1970] X')
    record_album_key(records, None, pp, ('1970', 'X'))
    record_album_key(records, 'Davis, Miles', pp, None)
    assert records == {}

################################################################################
### build_popular_report / write_popular_report / run_dry_run (e2e)
################################################################################

def test_build_popular_report_jobs_gt_1_produces_the_same_rows(tmp_path, mocker):
    root = tmp_path / "lib"
    audios = {}
    for artist, album in (("Davis, Miles", "A"), ("Silver, Horace", "B"), ("Monk, Thelonious", "C")):
        tracks = _make_album(root, f"Jazz/Bebop/{artist}/[1958] {album}", ["01.flac", "02.flac"])
        audios.update(_genre_audios(tracks, genre='Bebop', artist=artist, date='1958', album=album))
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    def key_rows(jobs):
        rows = build_popular_report(str(root), str(root), SCHEMA, jobs=jobs)
        return sorted((r['type'], r['path'], r['status'], r['flag_reason']) for r in rows)

    assert key_rows(1) == key_rows(4)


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

    # Every track's ARTIST matches its Artist folder and every album folder
    # matches its DATE/ALBUM tags, so the artist and ALBUM-naming checks add
    # no rows here -- this test is about GENRE and Grouping.
    audios = {}
    audios.update(_genre_audios(skipped_tracks, genre='Bebop', artist='Davis, Miles', date='1949', album='A'))
    audios.update(_genre_audios(grouping_tracks, genre='Bebop', artist='Coltrane, John', date='1957', album='E'))
    audios.update(_genre_audios(wrong_super_tracks, genre='Bebop', artist='Silver, Horace', date='1958', album='B'))
    audios.update(_genre_audios(wrong_folder_tracks, genre='Dixieland Jazz', artist='Parker, Charlie', date='1945', album='C'))
    for path in missing_tag_tracks:
        path.write_text("dummy")
        audios[str(path)] = FakeAudio({'ARTIST': ['Monk, Thelonious']})  # GENRE/DATE/ALBUM missing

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
    assert 'missing ALBUM tag' in missing_tag_row['flag_reason']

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
        str(stray[0]): _genre_audio('Progressive Rock', artist='Yes',
                                    date='1972', album='Close to the Edge'),
        str(stray[1]): _genre_audio('Progressive Rock', artist='Yes', album_artist='Yes',
                                    date='1972', album='Close to the Edge'),
        str(off[0]): _genre_audio('Progressive Rock', artist='Anderson, Jon',
                                  date='1975', album='Solo Stuff'),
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

def test_build_popular_report_no_artist_flag_when_colon_folder_matches_slash_tag(tmp_path, mocker):
    root = tmp_path / "lib"
    # 'AC:DC' on disk (macOS stores the '/' the user typed as ':'); tag is 'AC/DC'.
    # canonical_artist_name folds both sides, so the identity matches and
    # nothing about the album is flagged.
    album = _make_album(root, "Rock/Hard Rock/AC:DC/[1980] Back in Black", ["01.flac", "02.flac"])
    audios = _genre_audios(album, genre='Hard Rock', artist='AC/DC', date='1980', album='Back in Black')
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    rows = build_popular_report(str(root), str(root), SCHEMA)

    assert [r for r in rows if r['type'] == 'artist-folder'] == []
    album_rows = [r for r in rows if r['type'] == 'album']
    assert len(album_rows) == 1
    assert album_rows[0]['status'] == 'skipped'
    assert album_rows[0]['flag_reason'] == ''

def test_build_popular_report_flags_album_naming_and_fills_columns(tmp_path, mocker):
    root = tmp_path / "lib"
    # tracks disagree on ALBUM -- no derivable album_key, so this stays
    # genuinely flagged (not a safe rename: no derived name to rename to)
    tracks = _make_album(root, "Jazz/Bebop/Davis, Miles/[1957] Birth Of The Cool",
                         ["01.flac", "02.flac"])
    for path in tracks:
        path.write_text("dummy")
    audios = {
        str(tracks[0]): _genre_audio('Bebop', date='1949', album='Birth of the Cool'),
        str(tracks[1]): _genre_audio('Bebop', date='1950', album='Birth Of The Cool (Legacy Edition)'),
    }
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    rows = build_popular_report(str(root), str(root), SCHEMA)
    album_row = next(r for r in rows if r['type'] == 'album')

    assert album_row['status'] == 'flagged'
    assert 'mixed ALBUM across tracks' in album_row['flag_reason']
    assert album_row['album_tag'] == 'Birth Of The Cool (Legacy Edition); Birth of the Cool'
    assert album_row['date_tag'] == '1949; 1950'
    assert album_row['new_album'] == ''
    assert album_row['new_path'] == ''


def test_build_popular_report_plans_a_naming_only_rename(tmp_path, mocker):
    root = tmp_path / "lib"
    # folder year is wrong and the title case does not match the ALBUM tag,
    # but ALBUM/DATE are otherwise clean on every track -- album_key derives
    # cleanly, so this is a safe rename: planned, not flagged.
    tracks = _make_album(root, "Jazz/Bebop/Davis, Miles/[1957] Birth Of The Cool",
                         ["01.flac", "02.flac"])
    for path in tracks:
        path.write_text("dummy")
    audios = {
        str(tracks[0]): _genre_audio('Bebop', date='1949', album='Birth of the Cool', tracknumber='1'),
        str(tracks[1]): _genre_audio('Bebop', date='1950', album='Birth of the Cool', tracknumber='2'),
    }
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    rows = build_popular_report(str(root), str(root), SCHEMA)
    album_row = next(r for r in rows if r['type'] == 'album')

    assert album_row['status'] == 'planned'
    assert album_row['flag_reason'] == ''
    assert album_row['album_tag'] == 'Birth of the Cool'
    assert album_row['date_tag'] == '1949; 1950'
    assert album_row['new_album'] == '[1949] Birth of the Cool'
    assert album_row['new_path'] == str(
        root / "Jazz" / "Bebop" / "Davis, Miles" / "[1949] Birth of the Cool"
    )


def test_build_popular_report_flags_disc_track_problems_and_fills_columns(tmp_path, mocker):
    root = tmp_path / "lib"
    # a two-disc album: disc folders are misnamed with trailing text, the
    # DISCNUMBER tags carry a "N/total" form, and disc 2 continues the
    # track numbering instead of restarting at 1.
    disc1 = _make_album(
        root, "Jazz/Bebop/Davis, Miles/[1965] Live/Disc 1 - Chicago",
        ["01.flac", "02.flac"],
    )
    disc2 = _make_album(
        root, "Jazz/Bebop/Davis, Miles/[1965] Live/Disc 2 - New York",
        ["03.flac", "04.flac"],
    )
    for path in disc1 + disc2:
        path.write_text("dummy")
    audios = {
        str(disc1[0]): _genre_audio('Bebop', date='1965', album='Live', discnumber='1/2', tracknumber='01'),
        str(disc1[1]): _genre_audio('Bebop', date='1965', album='Live', discnumber='1/2', tracknumber='02'),
        str(disc2[0]): _genre_audio('Bebop', date='1965', album='Live', discnumber='2/2', tracknumber='03'),
        str(disc2[1]): _genre_audio('Bebop', date='1965', album='Live', discnumber='2/2', tracknumber='04'),
    }
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    rows = build_popular_report(str(root), str(root), SCHEMA)
    album_row = next(r for r in rows if r['type'] == 'album')

    assert album_row['status'] == 'flagged'
    assert 'extra text' in album_row['flag_reason']            # disc subtitles
    assert "'/total' will be dropped" in album_row['flag_reason']  # "1/2"
    assert 'continuing across discs' in album_row['flag_reason']          # disc 2: 3,4
    assert album_row['discnumber_observed'] == '1/2; 2/2'
    assert album_row['tracknumber_observed'] == '01; 02; 03; 04'
    assert album_row['new_path'] == ''


def test_build_popular_report_omits_a_padding_only_album(tmp_path, mocker, caplog):
    root = tmp_path / "lib"
    tracks = _make_album(root, "Jazz/Bebop/Davis, Miles/[1959] Kind of Blue",
                         [f"{n}.flac" for n in range(1, 11)])
    audios = {}
    for n, path in enumerate(tracks, start=1):
        path.write_text("dummy")
        audios[str(path)] = _genre_audio('Bebop', date='1959', album='Kind of Blue',
                                         tracknumber=str(n))  # unpadded, width 2
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    import logging
    with caplog.at_level(logging.INFO, logger='src.standardize_popular'):
        rows = build_popular_report(str(root), str(root), SCHEMA)

    # the only problem is track-number padding -> the album is 'skipped'
    # (run_dry_run then leaves it out of the written report), not 'flagged'
    album_row = next(r for r in rows if r['type'] == 'album')
    assert album_row['status'] == 'skipped'
    assert album_row['flag_reason'] == ''
    assert any('unpadded track numbers' in m for m in caplog.messages)


def test_build_popular_report_flags_a_multi_cue_folder(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Jazz/Bebop/Davis, Miles/[1959] Kind of Blue"
    tracks = _make_album(root, str(album.relative_to(root)), ["01.flac", "02.flac"])
    for path in tracks:
        path.write_text("dummy")
    (album / "FLAC - Image.cue").write_text("x")
    (album / "WAV - Image.cue").write_text("x")
    audios = {
        str(tracks[0]): _genre_audio('Bebop', date='1959', album='Kind of Blue', tracknumber='1'),
        str(tracks[1]): _genre_audio('Bebop', date='1959', album='Kind of Blue', tracknumber='2'),
    }
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    rows = build_popular_report(str(root), str(root), SCHEMA)
    album_row = next(r for r in rows if r['type'] == 'album')

    assert album_row['status'] == 'flagged'
    # reason leads, then the comma-joined sorted file names -- one entry for
    # the folder, so the flag_reason column sorts with related flags adjacent
    assert (
        'multiple .cue files in one folder -- rename by hand: '
        'FLAC - Image.cue, WAV - Image.cue'
    ) in album_row['flag_reason']


def test_build_popular_report_emits_album_collision_keyed_on_albumartist(tmp_path, mocker):
    root = tmp_path / "lib"
    # two compilations billed to ALBUMARTIST "Various Artists", in different
    # genre trees, whose folders both resolve to "[1994] Forrest Gump"
    a = _make_album(root, "Popular/Pop/Various Artists/[1994] Forrest Gump", ["01.flac"])
    b = _make_album(root, "Rock/Rock/Various Artists/[1994] Forrest Gump", ["01.flac"])
    audios = {
        str(a[0]): _genre_audio('Pop', artist='Presley, Elvis', album_artist='Various Artists',
                                date='1994', album='Forrest Gump'),
        str(b[0]): _genre_audio('Rock', artist='The Doors', album_artist='Various Artists',
                                date='1994', album='Forrest Gump'),
    }
    for path in a + b:
        path.write_text("dummy")
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    rows = build_popular_report(str(root), str(root), SCHEMA)
    collisions = [r for r in rows if r['type'] == 'album-collision']

    assert len(collisions) == 1
    assert collisions[0]['artist'] == 'Various Artists'
    assert collisions[0]['album_tag'] == '[1994] Forrest Gump'
    assert '2 album folders resolve to' in collisions[0]['flag_reason']
    assert collisions[0]['status'] == 'flagged'  # flag-only, never applyable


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
    mocker.patch('src.standardize_popular.FLAC',
                 return_value=_genre_audio('Cool Jazz', date='1958', album='B'))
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
        audios[str(path)] = _genre_audio('Bebop', date='1949', album='A')
    for path in move_tracks:
        path.write_text("dummy")
        audios[str(path)] = _genre_audio('Cool Jazz', date='1958', album='B')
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
    mocker.patch('src.standardize_popular.FLAC',
                 return_value=_genre_audio('Cool Jazz', date='1949', album='A'))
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

def test_run_dry_run_rejects_missing_scope_file():
    args = Namespace(dry_run=True, file_list=None, dir='/lib', output_file='out.csv',
                     scope_file='/does/not/exist.csv')
    with pytest.raises(ValueError, match="--scope-file not found"):
        run_dry_run(args)

def test_run_dry_run_with_scope_file_only_checks_scoped_albums(tmp_path, mocker):
    root = tmp_path / "lib"
    in_scope = _make_album(root, "Jazz/Bebop/Davis, Miles/[1958] B", ["01.flac"])[0]
    in_scope.write_text("dummy")
    out_of_scope = _make_album(root, "Jazz/Bebop/Coltrane, John/[1959] C", ["01.flac"])[0]
    out_of_scope.write_text("dummy")
    audios = {
        str(in_scope): _genre_audio('Cool Jazz', artist='Davis, Miles', date='1958', album='B'),
        str(out_of_scope): _genre_audio('Cool Jazz', artist='Coltrane, John', date='1959', album='C'),
    }
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])
    # find_album_folders_under_paths (utils.py) is what actually walks each
    # scoped path via find_album_folders_quiet -- both live in utils.py, so
    # the call is only visible by spying on that module, not _sp's imported
    # reference to it.
    spy = mocker.spy(_utils, 'find_album_folders_quiet')

    scope_file = tmp_path / "scope.csv"
    _write_report(scope_file, [{'type': 'album', 'path': str(in_scope.parent), 'status': 'flagged'}])
    output_path = tmp_path / "report.csv"

    args = Namespace(dry_run=True, file_list=None, dir=str(root), output_file=str(output_path),
                     scope_file=str(scope_file))
    run_dry_run(args)

    with open(output_path, newline='', encoding='utf-8-sig') as handle:
        rows = list(csv.DictReader(handle))
    album_rows = [r for r in rows if r['type'] == 'album']
    assert len(album_rows) == 1
    assert album_rows[0]['path'] == str(in_scope.parent)
    # only ever called with the scoped path, never with the full library
    # root -- confirms the walk was actually skipped
    assert [call.args[0] for call in spy.call_args_list] == [str(in_scope.parent)]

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
    computed_new_path = tmp_path / "Jazz" / "Bebop" / "Artist" / "Compilation"
    # Real destination folder, so os.path.exists(new_path) is true on any
    # OS -- same_fs_object is mocked below to simulate the case-insensitive
    # "differs only by case" scenario, so the test doesn't need to depend
    # on the actual filesystem's own case-folding behavior (case-sensitive
    # on Linux CI, case-insensitive by default on macOS/APFS).
    computed_new_path.mkdir(parents=True)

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
### apply_tag_whitespace_cleanup
################################################################################

def test_apply_tag_whitespace_cleanup_strips_artist_and_albumartist(tmp_path, mocker):
    album = _retag_album(tmp_path, "A", ["01.flac"])
    audio = _RetagAudio({'ARTIST': [' Davis, Miles'], 'ALBUMARTIST': ['Various '],
                         'ALBUM': [' Kind of Blue ']})
    mocker.patch('src.standardize_popular.FLAC', return_value=audio)

    errors = apply_tag_whitespace_cleanup(str(album), clean_identity=True, clean_album=False)

    assert errors == []
    assert audio.tags['ARTIST'] == ['Davis, Miles']
    assert audio.tags['ALBUMARTIST'] == ['Various']
    assert audio.tags['ALBUM'] == [' Kind of Blue ']  # clean_album=False: left alone
    assert audio.saved == 1

def test_apply_tag_whitespace_cleanup_strips_album_independently(tmp_path, mocker):
    album = _retag_album(tmp_path, "A", ["01.flac"])
    audio = _RetagAudio({'ARTIST': [' Davis, Miles'], 'ALBUM': [' Kind of Blue ']})
    mocker.patch('src.standardize_popular.FLAC', return_value=audio)

    errors = apply_tag_whitespace_cleanup(str(album), clean_identity=False, clean_album=True)

    assert errors == []
    assert audio.tags['ARTIST'] == [' Davis, Miles']  # clean_identity=False: left alone
    assert audio.tags['ALBUM'] == ['Kind of Blue']
    assert audio.saved == 1

def test_apply_tag_whitespace_cleanup_trims_a_leading_space_before_an_ellipsis(tmp_path, mocker):
    album = _retag_album(tmp_path, "A", ["01.flac"])
    audio = _RetagAudio({'ARTIST': [' ...And You Will Know Us by the Trail of Dead']})
    mocker.patch('src.standardize_popular.FLAC', return_value=audio)

    apply_tag_whitespace_cleanup(str(album), clean_identity=True, clean_album=False)

    # a leading space is trimmed like any other, even against an ellipsis
    assert audio.tags['ARTIST'] == ['...And You Will Know Us by the Trail of Dead']

def test_apply_tag_whitespace_cleanup_no_write_when_nothing_to_clean(tmp_path, mocker):
    album = _retag_album(tmp_path, "A", ["01.flac"])
    audio = _RetagAudio({'ARTIST': ['Davis, Miles'], 'ALBUM': ['Kind of Blue']})
    mocker.patch('src.standardize_popular.FLAC', return_value=audio)

    errors = apply_tag_whitespace_cleanup(str(album), clean_identity=True, clean_album=True)

    assert errors == []
    assert audio.saved == 0

def test_apply_tag_whitespace_cleanup_neither_flag_does_nothing(tmp_path, mocker):
    album = _retag_album(tmp_path, "A", ["01.flac"])
    flac_mock = mocker.patch('src.standardize_popular.FLAC')

    errors = apply_tag_whitespace_cleanup(str(album), clean_identity=False, clean_album=False)

    assert errors == []
    flac_mock.assert_not_called()

def test_apply_tag_whitespace_cleanup_unreadable_file_recorded_others_still_done(tmp_path, mocker):
    album = _retag_album(tmp_path, "A", ["01.flac", "02.flac"])
    good = _RetagAudio({'ALBUM': [' Kind of Blue ']})

    def fake(path):
        if path.endswith("02.flac"):
            raise Exception("corrupt file")
        return good

    mocker.patch('src.standardize_popular.FLAC', side_effect=fake)
    errors = apply_tag_whitespace_cleanup(str(album), clean_identity=False, clean_album=True)

    assert len(errors) == 1
    assert "corrupt file" in errors[0]
    assert good.tags['ALBUM'] == ['Kind of Blue']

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
### read_scoped_album_paths / find_album_folders_under_paths
################################################################################

def test_read_scoped_album_paths_dedupes_across_all_row_types(tmp_path):
    path = tmp_path / "report.csv"
    _write_report(path, [
        {'type': 'album', 'path': '/lib/Jazz/Bebop/Davis, Miles/[1959] A', 'status': 'planned'},
        {'type': 'album', 'path': '/lib/Jazz/Bebop/Davis, Miles/[1959] A', 'status': 'planned'},
        {'type': 'grouping-folder', 'path': '/lib/Jazz/Bebop/Coltrane, John/Live', 'status': 'flagged'},
        {'type': 'album-collision', 'path': '/lib/Rock/Rock/X/[1993] Y', 'status': 'flagged'},
        {'type': 'artist-folder', 'path': '', 'status': 'flagged'},  # blank path: skipped
    ])

    paths = read_scoped_album_paths(str(path))

    assert paths == [
        '/lib/Jazz/Bebop/Davis, Miles/[1959] A',
        '/lib/Jazz/Bebop/Coltrane, John/Live',
        '/lib/Rock/Rock/X/[1993] Y',
    ]

def test_find_album_folders_under_paths_resolves_album_and_ancestor_paths(tmp_path):
    # an 'album' row's path is the album folder itself; a
    # 'grouping-folder'/'artist-folder' row's path is an ancestor that can
    # hold more than one
    track_a = _make_album(tmp_path, "Jazz/Bebop/Davis, Miles/[1959] Kind of Blue", ["01.flac"])[0]
    track_a.write_text("dummy")
    album_a = track_a.parent
    grouping = tmp_path / "Jazz" / "Bebop" / "Coltrane, John" / "Live"
    track_b = _make_album(tmp_path, "Jazz/Bebop/Coltrane, John/Live/[1961] Live at the Village Vanguard", ["01.flac"])[0]
    track_b.write_text("dummy")
    album_b = track_b.parent
    track_c = _make_album(tmp_path, "Jazz/Bebop/Coltrane, John/Live/[1963] Impressions", ["01.flac"])[0]
    track_c.write_text("dummy")
    album_c = track_c.parent

    albums = find_album_folders_under_paths([str(album_a), str(grouping)])

    assert albums == sorted([str(album_a), str(album_b), str(album_c)])

def test_find_album_folders_under_paths_stale_path_contributes_nothing(tmp_path):
    stale = tmp_path / "Jazz" / "Bebop" / "Gone, Already" / "[1959] X"
    assert find_album_folders_under_paths([str(stale)]) == []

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
    tags = {'GENRE': ['Bebop'], 'ARTIST': ['Miles Davis'],
            'DATE': ['1959'], 'ALBUM': ['Kind of Blue']}
    audios = {
        str(f1): _RetagAudio(dict(tags, TRACKNUMBER=['1'])),
        str(f2): _RetagAudio(dict(tags, TRACKNUMBER=['2'])),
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


def test_naming_only_rename_dry_run_apply_dry_run_is_idempotent(tmp_path, mocker):
    root = tmp_path / "lib"
    # folder has a year-letter suffix and the wrong year -- ALBUM/DATE are
    # otherwise clean, so this is a safe, tag-free rename.
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1972a] Into the Purple Valley"
    album.mkdir(parents=True)
    f1, f2 = album / "01.flac", album / "02.flac"
    f1.write_text("x")
    f2.write_text("x")
    audios = {
        str(f1): _genre_audio('Bebop', date='1971', album='Into the Purple Valley', tracknumber='1'),
        str(f2): _genre_audio('Bebop', date='1971', album='Into the Purple Valley', tracknumber='2'),
    }
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])
    out = tmp_path / "report.csv"

    # 1. dry-run plans the rename on its own -- no tag edit, nothing to review
    run_dry_run(Namespace(dry_run=True, file_list=None, dir=str(root), output_file=str(out)))
    with open(out, newline='', encoding='utf-8-sig') as handle:
        report = list(csv.DictReader(handle))
    album_row = next(r for r in report if r['type'] == 'album')
    new_path = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1971] Into the Purple Valley"
    assert album_row['status'] == 'planned'
    assert album_row['flag_reason'] == ''
    assert album_row['new_path'] == str(new_path)

    # 2. apply that report as-is -- the folder actually moves on disk
    run_apply(Namespace(dry_run=False, file_list=str(out), dir=str(root), output_file=None))
    assert new_path.is_dir()
    assert not album.exists()

    # 3. a fresh dry-run is now clean -- the album is filed correctly
    audios = {
        str(new_path / "01.flac"): _genre_audio('Bebop', date='1971', album='Into the Purple Valley', tracknumber='1'),
        str(new_path / "02.flac"): _genre_audio('Bebop', date='1971', album='Into the Purple Valley', tracknumber='2'),
    }
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])
    run_dry_run(Namespace(dry_run=True, file_list=None, dir=str(root), output_file=str(out)))
    with open(out, newline='', encoding='utf-8-sig') as handle:
        report2 = list(csv.DictReader(handle))
    assert [r for r in report2 if r['type'] == 'album'] == []

################################################################################
### apply_live_whitespace_cleanup
################################################################################

def test_apply_live_whitespace_cleanup_strips_artist_when_it_becomes_conformant(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1959] Kind of Blue"
    tracks = _make_album(root, str(album.relative_to(root)), ["01.flac"])
    tracks[0].write_text("dummy")
    audio = _RetagAudio({'GENRE': ['Bebop'], 'ARTIST': [' Davis, Miles'],
                         'DATE': ['1959'], 'ALBUM': ['Kind of Blue']})
    mocker.patch('src.standardize_popular.FLAC', return_value=audio)

    errors = apply_live_whitespace_cleanup(str(root), str(root))

    assert errors == []
    assert audio.tags['ARTIST'] == ['Davis, Miles']

def test_apply_live_whitespace_cleanup_leaves_artist_when_shape_stays_ambiguous(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1959] Kind of Blue"
    tracks = _make_album(root, str(album.relative_to(root)), ["01.flac", "02.flac"])
    for t in tracks:
        t.write_text("dummy")
    audios = {
        str(tracks[0]): _RetagAudio({'GENRE': ['Bebop'], 'ARTIST': [' Davis, Miles'],
                                     'DATE': ['1959'], 'ALBUM': ['Kind of Blue']}),
        str(tracks[1]): _RetagAudio({'GENRE': ['Bebop'], 'ARTIST': ['Someone Else'],
                                     'DATE': ['1959'], 'ALBUM': ['Kind of Blue']}),
    }
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    errors = apply_live_whitespace_cleanup(str(root), str(root))

    assert errors == []
    # neither track's ARTIST touched -- cleaning wouldn't have resolved the
    # genuine ambiguity (a second, unrelated artist), so it's left for
    # --file-list instead
    assert audios[str(tracks[0])].tags['ARTIST'] == [' Davis, Miles']
    assert audios[str(tracks[0])].saved == 0

def test_apply_live_whitespace_cleanup_strips_album_regardless_of_unrelated_date_defect(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1959] Kind of Blue"
    tracks = _make_album(root, str(album.relative_to(root)), ["01.flac"])
    tracks[0].write_text("dummy")
    # DATE is malformed (not a bare 4-digit year) -- unrelated to ALBUM,
    # and should not block cleaning the ALBUM tag's own whitespace defect
    audio = _RetagAudio({'GENRE': ['Bebop'], 'ARTIST': ['Davis, Miles'],
                         'DATE': ['1959-01-01'], 'ALBUM': [' Kind of Blue ']})
    mocker.patch('src.standardize_popular.FLAC', return_value=audio)

    errors = apply_live_whitespace_cleanup(str(root), str(root))

    assert errors == []
    assert audio.tags['ALBUM'] == ['Kind of Blue']

def test_apply_live_whitespace_cleanup_shared_whitespace_cleans_tag_and_renames_folder(tmp_path, mocker):
    # folder and tag share the identical padding -- both get fixed: the
    # tag because cleaning it (together with the folder) makes the shape
    # conform, the folder because every album under it already conforms
    root = tmp_path / "lib"
    folder = root / "Jazz" / "Bebop" / " Trail of Dead"
    album = folder / "[1993] Madonna"
    tracks = _make_album(root, str(album.relative_to(root)), ["01.flac"])
    tracks[0].write_text("dummy")
    audio = _RetagAudio({'GENRE': ['Bebop'], 'ARTIST': [' Trail of Dead'],
                         'DATE': ['1993'], 'ALBUM': ['Madonna']})
    mocker.patch('src.standardize_popular.FLAC', return_value=audio)

    errors = apply_live_whitespace_cleanup(str(root), str(root))

    assert errors == []
    assert audio.tags['ARTIST'] == ['Trail of Dead']
    new_folder = root / "Jazz" / "Bebop" / "Trail of Dead"
    assert new_folder.is_dir()
    assert not folder.exists()

def test_apply_live_whitespace_cleanup_does_not_rename_artist_folder_if_any_album_is_non_conforming(tmp_path, mocker):
    root = tmp_path / "lib"
    folder = root / "Jazz" / "Bebop" / " Trail of Dead"
    album = folder / "[1993] Madonna"
    tracks = _make_album(root, str(album.relative_to(root)), ["01.flac"])
    tracks[0].write_text("dummy")
    # ARTIST doesn't resolve to the folder at all -- genuinely non-conforming
    audio = _RetagAudio({'GENRE': ['Bebop'], 'ARTIST': ['Someone Else'],
                         'DATE': ['1993'], 'ALBUM': ['Madonna']})
    mocker.patch('src.standardize_popular.FLAC', return_value=audio)

    errors = apply_live_whitespace_cleanup(str(root), str(root))

    assert errors == []
    assert folder.is_dir()  # left alone
    assert audio.tags['ARTIST'] == ['Someone Else']  # left alone

def test_apply_live_whitespace_cleanup_leaves_colon_folder_and_slash_tag_alone(tmp_path, mocker):
    # 'AC:DC' folder (macOS stores a typed '/' as ':') vs 'AC/DC' tag --
    # canonical_artist_name folds both, the identity matches, and neither
    # value has any leading/trailing whitespace, so nothing is touched.
    root = tmp_path / "lib"
    album = root / "Rock" / "Hard Rock" / "AC:DC" / "[1980] Back in Black"
    tracks = _make_album(root, str(album.relative_to(root)), ["01.flac"])
    tracks[0].write_text("dummy")
    audio = _RetagAudio({'GENRE': ['Hard Rock'], 'ARTIST': ['AC/DC'],
                         'DATE': ['1980'], 'ALBUM': ['Back in Black']})
    mocker.patch('src.standardize_popular.FLAC', return_value=audio)

    errors = apply_live_whitespace_cleanup(str(root), str(root))

    assert errors == []
    assert audio.tags['ARTIST'] == ['AC/DC']  # left alone
    assert audio.saved == 0
    assert album.parent.is_dir()  # folder left alone too

################################################################################
### run_live
################################################################################

def test_run_live_requires_dir():
    with pytest.raises(ValueError, match="--dir is required"):
        run_live(Namespace(dir=None))

def test_run_live_renames_naming_only_album(tmp_path, mocker):
    root = tmp_path / "lib"
    # year-letter suffix and wrong year, but ALBUM/DATE are otherwise clean
    # and the Genre is already correct -- a pure, tag-free rename.
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1972a] Into the Purple Valley"
    tracks = _make_album(root, str(album.relative_to(root)), ["01.flac", "02.flac"])
    for path in tracks:
        path.write_text("dummy")
    audios = _genre_audios(tracks, genre='Bebop', date='1971', album='Into the Purple Valley')
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    run_live(Namespace(dir=str(root), output_file=str(tmp_path / "review.csv")))

    new_path = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1971] Into the Purple Valley"
    assert new_path.is_dir()
    assert not album.exists()

def test_run_live_pads_track_numbers_and_deletes_artwork_folder(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1959] Kind of Blue"
    # 10 tracks, unpadded filenames and TRACKNUMBER tags -> album width 2.
    names = [f"{n} - Track {n}.flac" for n in range(1, 11)]
    tracks = _make_album(root, str(album.relative_to(root)), names)
    audios = {}
    for n, path in enumerate(tracks, start=1):
        path.write_text("dummy")
        audios[str(path)] = _RetagAudio({
            'GENRE': ['Bebop'], 'ARTIST': ['Davis, Miles'], 'DATE': ['1959'],
            'ALBUM': ['Kind of Blue'], 'TRACKNUMBER': [str(n)],
        })
    art = album / "Artwork"
    art.mkdir()
    (art / "front.jpg").write_text("img")

    def flac(path):
        if path in audios:
            return audios[path]
        # a track file the disc/track pass already renamed -- the report
        # re-walk sees the new name; return a clean stand-in.
        return _RetagAudio({'GENRE': ['Bebop'], 'ARTIST': ['Davis, Miles'],
                            'DATE': ['1959'], 'ALBUM': ['Kind of Blue'], 'TRACKNUMBER': ['1']})

    mocker.patch('src.standardize_popular.FLAC', side_effect=flac)
    mocker.patch('disc_track.FLAC', side_effect=flac)

    run_live(Namespace(dir=str(root), output_file=str(tmp_path / "review.csv")))

    assert (album / "01 - Track 1.flac").is_file()
    assert (album / "09 - Track 9.flac").is_file()
    assert (album / "10 - Track 10.flac").is_file()
    t0 = audios[str(tracks[0])].tags
    assert next(v for k, v in t0.items() if k.lower() == 'tracknumber') == ['01']
    assert not art.exists()


def test_run_live_jobs_gt_1_pads_every_album(tmp_path, mocker):
    root = tmp_path / "lib"
    audios = {}
    albums = []
    for letter in "ABCDE":
        album = root / "Jazz" / "Bebop" / "Davis, Miles" / f"[1959] {letter}"
        albums.append(album)
        names = [f"{n} - T{n}.flac" for n in range(1, 11)]  # width 2
        tracks = _make_album(root, str(album.relative_to(root)), names)
        for n, path in enumerate(tracks, start=1):
            path.write_text("dummy")
            audios[str(path)] = _RetagAudio({
                'GENRE': ['Bebop'], 'ARTIST': ['Davis, Miles'], 'DATE': ['1959'],
                'ALBUM': [letter], 'TRACKNUMBER': [str(n)],
            })

    def flac(path):
        return audios.get(path) or _RetagAudio({
            'GENRE': ['Bebop'], 'ARTIST': ['Davis, Miles'], 'DATE': ['1959'],
            'ALBUM': ['?'], 'TRACKNUMBER': ['1'],
        })
    mocker.patch('src.standardize_popular.FLAC', side_effect=flac)
    mocker.patch('disc_track.FLAC', side_effect=flac)

    run_live(Namespace(dir=str(root), jobs=4, output_file=str(tmp_path / "review.csv")))

    for album in albums:
        assert (album / "01 - T1.flac").is_file()
        assert (album / "10 - T10.flac").is_file()


def test_process_album_live_one_open_per_flac_for_trim_plus_pad(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1959] Kind of Blue"
    names = [f"{n} - T{n}.flac" for n in range(1, 11)]  # width 2 -> padding needed
    tracks = _make_album(root, str(album.relative_to(root)), names)
    audios = {}
    for n, path in enumerate(tracks, start=1):
        path.write_text("dummy")
        audios[str(path)] = _RetagAudio({
            'GENRE': ['Bebop'], 'ARTIST': ['Davis, Miles'], 'DATE': ['1959'],
            'ALBUM': ['Kind of Blue '],  # trailing-space defect -> trim
            'TRACKNUMBER': [str(n)],
        })
    flac_mock = mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    result = process_album_live(str(album), str(root), SCHEMA)

    assert result['errors'] == []
    assert flac_mock.call_count == 10          # one open per FLAC -- trim + pad together
    assert audios[str(tracks[0])].tags['ALBUM'] == ['Kind of Blue']
    assert next(v for k, v in audios[str(tracks[0])].tags.items()
                if k.lower() == 'tracknumber') == ['01']
    assert (album / "01 - T1.flac").is_file()
    assert audios[str(tracks[0])].saved == 1   # one save per changed file


def test_process_album_live_blocked_album_still_renames_disc_folders(tmp_path, mocker):
    # A gap in Disc 1's track numbers blocks the album (TRACKNUMBER padding
    # is the only tag work that still happens), but a plain padding-mismatch
    # disc-folder rename never depends on resolving that gap.
    root = tmp_path / "lib"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1990] Box"
    d1 = album / "Disc 01"
    d2 = album / "Disc 02"
    audios = {}
    for disc, disc_no, nums in (
        (d1, "1", (1, 3, 4, 5)),  # gap at 2 -> blocked
        (d2, "2", (1, 2)),
    ):
        disc.mkdir(parents=True)
        for n in nums:
            path = disc / f"{n} - T{n}.flac"
            path.write_text("dummy")
            audios[str(path)] = _genre_audio(
                'Bebop', date='1990', album='Box', discnumber=disc_no, tracknumber=str(n),
            )
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    result = process_album_live(str(album), str(root), SCHEMA)

    assert result['errors'] == []
    assert (album / "Disc 1").is_dir()
    assert (album / "Disc 2").is_dir()
    assert not d1.exists()


def test_process_album_live_blocked_album_leaves_ambiguous_disc_folder(tmp_path, mocker):
    # "Disc 1 - 2" could itself name a second disc -- never safe to rename,
    # blocked or not.
    root = tmp_path / "lib"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1990] Box"
    d1 = album / "Disc 1 - 2"
    d2 = album / "Disc 3"
    audios = {}
    for disc, disc_no, nums in (
        (d1, "1", (1, 3, 4, 5)),  # gap at 2 -> blocked
        (d2, "3", (1, 2)),
    ):
        disc.mkdir(parents=True)
        for n in nums:
            path = disc / f"{n} - T{n}.flac"
            path.write_text("dummy")
            audios[str(path)] = _genre_audio(
                'Bebop', date='1990', album='Box', discnumber=disc_no, tracknumber=str(n),
            )
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    result = process_album_live(str(album), str(root), SCHEMA)

    assert result['errors'] == []
    assert d1.is_dir()
    assert d2.is_dir()


def test_run_live_renames_cue_log_and_leaves_multi_cue_folder(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Rock" / "Hard Rock" / "AC-DC" / "[1978] If You Want Blood"
    d1 = album / "Disc 01"
    d2 = album / "Disc 02"
    tracks = (
        _make_album(root, str(d1.relative_to(root)), ["01.flac"])
        + _make_album(root, str(d2.relative_to(root)), ["01.flac"])
    )
    audios = {}
    for path, disc in zip(tracks, ("1", "2")):
        path.write_text("dummy")
        audios[str(path)] = _RetagAudio({
            'GENRE': ['Hard Rock'], 'ARTIST': ['AC-DC'], 'DATE': ['1978'],
            'ALBUM': ['If You Want Blood'], 'DISCNUMBER': [disc], 'TRACKNUMBER': ['1'],
        })
    # album-folder CUE to rename; a two-.log folder to leave alone
    (album / "rip.cue").write_text("x")
    (d1 / "CDImage.cue").write_text("x")
    (album / "a.log").write_text("x")
    (album / "b.log").write_text("x")

    def flac(path):
        return audios.get(path) or _RetagAudio({
            'GENRE': ['Hard Rock'], 'ARTIST': ['AC-DC'], 'DATE': ['1978'],
            'ALBUM': ['If You Want Blood'], 'TRACKNUMBER': ['1'],
        })
    mocker.patch('src.standardize_popular.FLAC', side_effect=flac)
    mocker.patch('disc_track.FLAC', side_effect=flac)

    run_live(Namespace(dir=str(root), output_file=str(tmp_path / "review.csv")))

    # 2-disc album -> width 1 -> "Disc 1" / "Disc 2"; CUEs follow
    assert (album / "Disc 1" / "If You Want Blood - Disc 1.cue").is_file()
    assert (album / "If You Want Blood.cue").is_file()
    assert not (album / "rip.cue").exists()
    # the two .log files are left untouched
    assert (album / "a.log").is_file()
    assert (album / "b.log").is_file()


def test_run_live_chains_album_whitespace_cleanup_into_a_rename_in_the_same_run(tmp_path, mocker):
    # ALBUM has a trailing-space defect, which today blocks deriving a
    # folder name at all -- cleaning it live makes the rename derivable,
    # and it's applied in the same run (re-derived fresh after cleanup).
    # A folder name unrelated to the eventual title, not just a case or
    # whitespace variant of it, avoids any ambiguity on a case-insensitive
    # filesystem.
    album = tmp_path / "lib" / "Jazz" / "Bebop" / "Davis, Miles" / "[1959] Wrong Title"
    root = tmp_path / "lib"
    tracks = _make_album(root, str(album.relative_to(root)), ["01.flac"])
    tracks[0].write_text("dummy")
    audio = _RetagAudio({'GENRE': ['Bebop'], 'ARTIST': ['Davis, Miles'],
                         'DATE': ['1959'], 'ALBUM': ['Kind of Blue '], 'TRACKNUMBER': ['1']})
    mocker.patch('src.standardize_popular.FLAC', return_value=audio)

    run_live(Namespace(dir=str(root), output_file=str(tmp_path / "review.csv")))

    assert audio.tags['ALBUM'] == ['Kind of Blue']
    new_path = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1959] Kind of Blue"
    assert new_path.is_dir()
    assert not album.exists()

def test_run_live_skips_a_rename_combined_with_a_genre_move(tmp_path, mocker):
    root = tmp_path / "lib"
    # GENRE says Cool Jazz (folder says Bebop) *and* the folder name needs
    # to change -- both fixes land in one destination under a full
    # --dry-run/--file-list round, so a live run must leave it alone.
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1972a] Into the Purple Valley"
    tracks = _make_album(root, str(album.relative_to(root)), ["01.flac"])
    tracks[0].write_text("dummy")
    mocker.patch('src.standardize_popular.FLAC',
                 return_value=_genre_audio('Cool Jazz', date='1971', album='Into the Purple Valley'))

    run_live(Namespace(dir=str(root), output_file=str(tmp_path / "review.csv")))

    assert album.is_dir()

def test_run_live_skips_two_different_sources_that_collide_on_one_destination(tmp_path, mocker, caplog):
    # two distinct, individually-clean album folders for the same artist
    # whose ALBUM/DATE tags derive the identical name -- a real content
    # collision (find_album_name_collisions would flag it in --dry-run),
    # but that never feeds back into either row's own status, so a live
    # run must catch it itself.
    root = tmp_path / "lib"
    album_a = root / "Classical, Instrumental, New Age" / "New Age" / "Ciani, Suzanne" / "Studio" / "[1982] Waves"
    album_b = root / "Classical, Instrumental, New Age" / "New Age" / "Ciani, Suzanne" / "Studio" / "[1983] Seven Waves"
    tracks_a = _make_album(root, str(album_a.relative_to(root)), ["01.flac"])
    tracks_b = _make_album(root, str(album_b.relative_to(root)), ["01.flac"])
    tracks_a[0].write_text("dummy")
    tracks_b[0].write_text("dummy")
    audios = {
        str(tracks_a[0]): _genre_audio('New Age', artist='Ciani, Suzanne',
                                        date='1982', album='Seven Waves'),
        str(tracks_b[0]): _genre_audio('New Age', artist='Ciani, Suzanne',
                                        date='1982', album='Seven Waves'),
    }
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    with caplog.at_level(logging.WARNING, logger='src.standardize_popular'):
        run_live(Namespace(dir=str(root), output_file=str(tmp_path / "review.csv")))  # should not raise

    assert album_a.is_dir()
    assert album_b.is_dir()
    assert "contested" in caplog.text

def test_run_live_skips_a_flagged_album(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1973] X"
    tracks = _make_album(root, str(album.relative_to(root)), ["01.flac", "02.flac"])
    audios = {
        str(tracks[0]): _genre_audio('Bebop', date='1973', album='X'),
        str(tracks[1]): _genre_audio('Bebop', date='1973', album='Y'),  # mixed ALBUM
    }
    for path in tracks:
        path.write_text("dummy")
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    run_live(Namespace(dir=str(root), output_file=str(tmp_path / "review.csv")))

    assert album.is_dir()

def test_run_live_skips_an_already_conformant_album(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1959] Kind of Blue"
    tracks = _make_album(root, str(album.relative_to(root)), ["01.flac"])
    tracks[0].write_text("dummy")
    mocker.patch('src.standardize_popular.FLAC',
                 return_value=_genre_audio('Bebop', date='1959', album='Kind of Blue'))

    run_live(Namespace(dir=str(root), output_file=str(tmp_path / "review.csv")))

    # status was 'skipped' -- nothing to do, and nothing should have moved
    assert album.is_dir()

def test_run_live_ignores_non_album_row_types(tmp_path, mocker):
    root = tmp_path / "lib"
    grouping_dir = root / "Jazz" / "Bebop" / "Davis, Miles" / "Bad Grouping"
    album = grouping_dir / "[1959] Kind of Blue"
    tracks = _make_album(root, str(album.relative_to(root)), ["01.flac"])
    tracks[0].write_text("dummy")
    mocker.patch('src.standardize_popular.FLAC',
                 return_value=_genre_audio('Bebop', date='1959', album='Kind of Blue'))

    run_live(Namespace(dir=str(root), output_file=str(tmp_path / "review.csv")))  # should not raise or touch the folder

    assert album.is_dir()

def test_run_live_renames_multiple_eligible_albums(tmp_path, mocker):
    root = tmp_path / "lib"
    album_a = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1972a] Into the Purple Valley"
    album_b = root / "Jazz" / "Bebop" / "Coltrane, John" / "[1965a] A Love Supreme"
    tracks_a = _make_album(root, str(album_a.relative_to(root)), ["01.flac"])
    tracks_b = _make_album(root, str(album_b.relative_to(root)), ["01.flac"])
    for path in tracks_a:
        path.write_text("dummy")
    for path in tracks_b:
        path.write_text("dummy")
    audios = {
        str(tracks_a[0]): _genre_audio('Bebop', artist='Davis, Miles',
                                        date='1971', album='Into the Purple Valley'),
        str(tracks_b[0]): _genre_audio('Bebop', artist='Coltrane, John',
                                        date='1965', album='A Love Supreme'),
    }
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    run_live(Namespace(dir=str(root), output_file=str(tmp_path / "review.csv")))

    assert (root / "Jazz" / "Bebop" / "Davis, Miles" / "[1971] Into the Purple Valley").is_dir()
    assert (root / "Jazz" / "Bebop" / "Coltrane, John" / "[1965] A Love Supreme").is_dir()
    assert not album_a.exists()
    assert not album_b.exists()

def test_run_live_skips_a_destination_that_already_exists(tmp_path, mocker, caplog):
    # a folder already sits at the derived name (e.g. it's the already-
    # conformant twin of a real ALBUM/DATE collision) -- run_live must
    # check for this itself rather than letting apply_genre_move discover
    # it mid-batch, since there's no human here to review the error.
    root = tmp_path / "lib"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1972a] Into the Purple Valley"
    tracks = _make_album(root, str(album.relative_to(root)), ["01.flac"])
    tracks[0].write_text("dummy")
    mocker.patch('src.standardize_popular.FLAC',
                 return_value=_genre_audio('Bebop', date='1971', album='Into the Purple Valley'))
    dest = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1971] Into the Purple Valley"
    dest.mkdir(parents=True)

    with caplog.at_level(logging.WARNING, logger='src.standardize_popular'):
        run_live(Namespace(dir=str(root), output_file=str(tmp_path / "review.csv")))  # should not raise

    assert album.is_dir()  # left in place, not moved into the existing folder
    assert dest.is_dir()
    assert "contested" in caplog.text

def test_run_live_raises_runtime_error_on_apply_failure(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1972a] Into the Purple Valley"
    tracks = _make_album(root, str(album.relative_to(root)), ["01.flac"])
    tracks[0].write_text("dummy")
    mocker.patch('src.standardize_popular.FLAC',
                 return_value=_genre_audio('Bebop', date='1971', album='Into the Purple Valley'))
    mocker.patch('src.standardize_popular.apply_genre_move',
                 return_value=["some unexpected apply failure"])

    with pytest.raises(RuntimeError, match="live-rename error"):
        run_live(Namespace(dir=str(root), output_file=str(tmp_path / "review.csv")))

def test_run_live_rejects_missing_scope_file():
    with pytest.raises(ValueError, match="--scope-file not found"):
        run_live(Namespace(dir='/lib', scope_file='/does/not/exist.csv', output_file='out.csv'))

def test_run_live_requires_output_file():
    with pytest.raises(ValueError, match="--output-file is required for a live run"):
        run_live(Namespace(dir='/lib', output_file=None))

def test_run_live_review_report_lists_leftovers_not_fixes(tmp_path, mocker):
    root = tmp_path / "lib"
    # 1. already conformant -> not in the report
    clean = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1959] Kind of Blue"
    # 2. needs a genre move (live never does these) -> in the report, planned
    genre_move = root / "Jazz" / "Bebop" / "Coltrane, John" / "[1965] A Love Supreme"
    # 3. naming-only rename (live applies it) -> not in the report
    renamed = root / "Jazz" / "Bebop" / "Monk, Thelonious" / "[1957a] Brilliant Corners"
    for rel in (clean, genre_move, renamed):
        _make_album(root, str(rel.relative_to(root)), ["01.flac"])[0].write_text("dummy")
    audios = {
        str(clean / "01.flac"): _genre_audio('Bebop', artist='Davis, Miles',
                                             date='1959', album='Kind of Blue'),
        str(genre_move / "01.flac"): _genre_audio('Cool Jazz', artist='Coltrane, John',
                                                  date='1965', album='A Love Supreme'),
        str(renamed / "01.flac"): _genre_audio('Bebop', artist='Monk, Thelonious',
                                               date='1957', album='Brilliant Corners'),
    }
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    out = tmp_path / "review.csv"
    run_live(Namespace(dir=str(root), output_file=str(out)))

    with open(out, encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    album_rows = [r for r in rows if r['type'] == 'album']
    assert len(album_rows) == 1
    assert album_rows[0]['path'] == str(genre_move)
    assert album_rows[0]['status'] == 'planned'
    # the naming-only rename was applied, not reported
    assert (root / "Jazz" / "Bebop" / "Monk, Thelonious" / "[1957] Brilliant Corners").is_dir()

def test_run_live_review_report_includes_a_contested_rename(tmp_path, mocker, caplog):
    root = tmp_path / "lib"
    album_a = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1982] Waves"
    album_b = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1983] Seven Waves"
    _make_album(root, str(album_a.relative_to(root)), ["01.flac"])[0].write_text("dummy")
    _make_album(root, str(album_b.relative_to(root)), ["01.flac"])[0].write_text("dummy")
    audios = {
        str(album_a / "01.flac"): _genre_audio('Bebop', date='1982', album='Seven Waves'),
        str(album_b / "01.flac"): _genre_audio('Bebop', date='1982', album='Seven Waves'),
    }
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])

    out = tmp_path / "review.csv"
    with caplog.at_level(logging.WARNING, logger='src.standardize_popular'):
        run_live(Namespace(dir=str(root), output_file=str(out)))

    with open(out, encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    contested = [r for r in rows if r['type'] == 'album' and r['status'] == 'planned']
    assert {r['path'] for r in contested} == {str(album_a), str(album_b)}
    assert album_a.is_dir() and album_b.is_dir()

def test_run_live_review_report_is_header_only_when_nothing_to_review(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1959] Kind of Blue"
    _make_album(root, str(album.relative_to(root)), ["01.flac"])[0].write_text("dummy")
    mocker.patch('src.standardize_popular.FLAC',
                 return_value=_genre_audio('Bebop', date='1959', album='Kind of Blue'))

    out = tmp_path / "review.csv"
    run_live(Namespace(dir=str(root), output_file=str(out)))

    with open(out, encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert rows == []

def test_run_live_with_scope_file_only_renames_scoped_album(tmp_path, mocker):
    root = tmp_path / "lib"
    in_scope = root / "Jazz" / "Bebop" / "Davis, Miles" / "[1972a] Into the Purple Valley"
    tracks_a = _make_album(root, str(in_scope.relative_to(root)), ["01.flac"])
    tracks_a[0].write_text("dummy")
    out_of_scope = root / "Jazz" / "Bebop" / "Coltrane, John" / "[1965a] A Love Supreme"
    tracks_b = _make_album(root, str(out_of_scope.relative_to(root)), ["01.flac"])
    tracks_b[0].write_text("dummy")
    audios = {
        str(tracks_a[0]): _genre_audio('Bebop', artist='Davis, Miles',
                                        date='1971', album='Into the Purple Valley'),
        str(tracks_b[0]): _genre_audio('Bebop', artist='Coltrane, John',
                                        date='1965', album='A Love Supreme'),
    }
    mocker.patch('src.standardize_popular.FLAC', side_effect=lambda p: audios[p])
    # find_album_folders_under_paths (utils.py) is what actually walks each
    # scoped path via find_album_folders_quiet -- both live in utils.py, so
    # the call is only visible by spying on that module, not _sp's imported
    # reference to it.
    spy = mocker.spy(_utils, 'find_album_folders_quiet')

    scope_file = tmp_path / "scope.csv"
    _write_report(scope_file, [{'type': 'album', 'path': str(in_scope), 'status': 'flagged'}])

    run_live(Namespace(dir=str(root), scope_file=str(scope_file), output_file=str(tmp_path / "review.csv")))

    assert (root / "Jazz" / "Bebop" / "Davis, Miles" / "[1971] Into the Purple Valley").is_dir()
    assert not in_scope.exists()
    assert out_of_scope.is_dir()  # not renamed: outside the scope file
    # only ever called with the scoped path, never with the full library
    # root
    assert [call.args[0] for call in spy.call_args_list] == [str(in_scope)]
