################################################################################
### test_popular.py
### Copyright (c) 2026, Joshua J Hamilton
################################################################################

################################################################################
### Import packages
################################################################################

import unicodedata

from src.popular import (
    PopularPath,
    decompose_popular_track_path,
    find_library_root,
    library_scope_depth,
    resolve_library_root,
)
from src.schema import get_schema

SCHEMA = get_schema('popular')

################################################################################
### decompose_popular_track_path
################################################################################

ROOT = "/lib"

def test_no_grouping():
    result = decompose_popular_track_path(
        f"{ROOT}/Jazz/Bebop/Davis, Miles/[1949] Kind of Blue/01 - So What.flac", ROOT,
    )
    assert result == PopularPath(
        super_genre="Jazz",
        genre_segments=["Bebop"],
        artist="Davis, Miles",
        grouping=None,
        album_path=f"{ROOT}/Jazz/Bebop/Davis, Miles/[1949] Kind of Blue",
        album_basename="[1949] Kind of Blue",
    )

def test_with_grouping():
    result = decompose_popular_track_path(
        f"{ROOT}/Jazz/Fusion/Corea, Chick/Studio/[1987] Light Years/01 - Light Years.flac", ROOT,
    )
    assert result == PopularPath(
        super_genre="Jazz",
        genre_segments=["Fusion"],
        artist="Corea, Chick",
        grouping="Studio",
        album_path=f"{ROOT}/Jazz/Fusion/Corea, Chick/Studio/[1987] Light Years",
        album_basename="[1987] Light Years",
    )

def test_grouping_and_disc_folder():
    result = decompose_popular_track_path(
        f"{ROOT}/Jazz/Bebop/Monk, Thelonious/Box Sets/[1952] Complete/Disc 1/01 - Humph.flac", ROOT,
    )
    assert result == PopularPath(
        super_genre="Jazz",
        genre_segments=["Bebop"],
        artist="Monk, Thelonious",
        grouping="Box Sets",
        album_path=f"{ROOT}/Jazz/Bebop/Monk, Thelonious/Box Sets/[1952] Complete",
        album_basename="[1952] Complete",
    )

def test_unrecognized_grouping_name_is_preserved_verbatim():
    # The actual bug report: a Grouping folder not on any hardcoded list
    # (there is no such list any more) used to get misread as the artist,
    # swallowing the real artist into what the old code thought was the
    # genre path. Position, not name, decides now.
    result = decompose_popular_track_path(
        f"{ROOT}/Americana, Bluegrass, Blues, Country, Folk/Blues/Bishop, Elvin/"
        f"Collaborations/[2020] One Hundred Years Of Blues/01 - Track.flac",
        ROOT,
    )
    assert result == PopularPath(
        super_genre="Americana, Bluegrass, Blues, Country, Folk",
        genre_segments=["Blues"],
        artist="Bishop, Elvin",
        grouping="Collaborations",
        album_path=(
            f"{ROOT}/Americana, Bluegrass, Blues, Country, Folk/Blues/Bishop, Elvin/"
            f"Collaborations/[2020] One Hundred Years Of Blues"
        ),
        album_basename="[2020] One Hundred Years Of Blues",
    )

def test_multiple_extra_levels_are_joined_into_grouping():
    result = decompose_popular_track_path(
        f"{ROOT}/Jazz/Bebop/Davis, Miles/Live/1960s/[1964] My Funny Valentine/01 - Track.flac", ROOT,
    )
    assert result == PopularPath(
        super_genre="Jazz",
        genre_segments=["Bebop"],
        artist="Davis, Miles",
        grouping="Live/1960s",
        album_path=f"{ROOT}/Jazz/Bebop/Davis, Miles/Live/1960s/[1964] My Funny Valentine",
        album_basename="[1964] My Funny Valentine",
    )

def test_no_genre_folder_has_no_artist_either():
    # Only one folder between the Super-Genre and the album: the fixed
    # layout requires both a Genre and an Artist folder, so this is
    # incomplete either way. Position 0 is read as the Genre, leaving no
    # Artist -- which is exactly what should get flagged upstream.
    result = decompose_popular_track_path(
        f"{ROOT}/Popular/Lehrer, Tom/[2000] The Remains/Disc 2/01 - Poisoning Pigeons.flac", ROOT,
    )
    assert result == PopularPath(
        super_genre="Popular",
        genre_segments=["Lehrer, Tom"],
        artist=None,
        grouping=None,
        album_path=f"{ROOT}/Popular/Lehrer, Tom/[2000] The Remains",
        album_basename="[2000] The Remains",
    )

def test_album_directly_under_super_genre_has_no_artist():
    result = decompose_popular_track_path(f"{ROOT}/Jazz/[1949] Kind of Blue/01 - So What.flac", ROOT)
    assert result == PopularPath(
        super_genre="Jazz",
        genre_segments=[],
        artist=None,
        grouping=None,
        album_path=f"{ROOT}/Jazz/[1949] Kind of Blue",
        album_basename="[1949] Kind of Blue",
    )

def test_path_outside_root_returns_none():
    assert decompose_popular_track_path("/other/place/track.flac", ROOT) is None

def test_path_is_root_itself_returns_none():
    assert decompose_popular_track_path(ROOT, ROOT) is None

def test_nfd_path_segments_are_normalized_to_nfc():
    # An SMB share returns folder names decomposed (NFD); tag values are
    # NFC. decompose must return NFC so the two compare equal downstream.
    nfd_artist = unicodedata.normalize('NFD', "Ulvaeus, Björn")
    nfd_album = unicodedata.normalize('NFD', "[1974] Wåterloo")
    assert nfd_artist != unicodedata.normalize('NFC', "Ulvaeus, Björn")  # sanity

    result = decompose_popular_track_path(
        f"{ROOT}/Jazz/Bebop/{nfd_artist}/{nfd_album}/01 - Track.flac", ROOT,
    )
    assert result.artist == unicodedata.normalize('NFC', "Ulvaeus, Björn")
    assert result.album_basename == unicodedata.normalize('NFC', "[1974] Wåterloo")
    assert result.artist == unicodedata.normalize('NFC', result.artist)

def test_nfd_album_path_keeps_the_on_disk_spelling():
    # album_path must name the real folder. A folder stored as NFD is only
    # found by its NFD name, so a rename or move built on an NFC album_path
    # fails with "missing source".
    nfd_album = unicodedata.normalize('NFD', "[1953] Rendez-Vous avec André Réwéliotty")
    result = decompose_popular_track_path(
        f"{ROOT}/Jazz/Bebop/Bechet, Sidney/Studio/{nfd_album}/01 - Track.flac", ROOT,
    )
    assert result.album_path == f"{ROOT}/Jazz/Bebop/Bechet, Sidney/Studio/{nfd_album}"
    assert result.album_basename == unicodedata.normalize('NFC', nfd_album)

################################################################################
### resolve_library_root
################################################################################

def test_resolve_library_root_dir_is_already_root():
    assert resolve_library_root("/Volumes/TheLibrary/Audio/Lossless", SCHEMA) == \
        "/Volumes/TheLibrary/Audio/Lossless"

def test_resolve_library_root_dir_is_a_super_genre_folder():
    assert resolve_library_root("/Volumes/TheLibrary/Audio/Lossless/Jazz", SCHEMA) == \
        "/Volumes/TheLibrary/Audio/Lossless"

def test_resolve_library_root_dir_is_a_super_genre_with_commas():
    assert resolve_library_root("/Volumes/TheLibrary/Audio/Lossless/Hip-Hop, Rap", SCHEMA) == \
        "/Volumes/TheLibrary/Audio/Lossless"

def test_resolve_library_root_dir_is_a_genre_folder():
    assert resolve_library_root("/Volumes/TheLibrary/Audio/Lossless/Jazz/Bebop", SCHEMA) == \
        "/Volumes/TheLibrary/Audio/Lossless"

def test_resolve_library_root_dir_is_an_artist_folder():
    assert resolve_library_root(
        "/Volumes/TheLibrary/Audio/Lossless/Jazz/Bebop/Davis, Miles", SCHEMA,
    ) == "/Volumes/TheLibrary/Audio/Lossless"

def test_resolve_library_root_no_super_genre_ancestor_falls_back_to_dir():
    assert resolve_library_root("/Volumes/SomeOtherDrive/Music", SCHEMA) == \
        "/Volumes/SomeOtherDrive/Music"

def test_resolve_library_root_genre_shares_super_genre_name():
    # "Rock" is both a Super-Genre and the catch-all Genre inside it
    # (config/library-schema.yml) -- the walk must not stop at the first,
    # inner "Rock" it finds, or every folder below reads off by one level.
    assert resolve_library_root(
        "/Volumes/TheLibrary/Audio/Lossless/Rock/Rock/Zevon, Warren", SCHEMA,
    ) == "/Volumes/TheLibrary/Audio/Lossless"

def test_resolve_library_root_genre_shares_super_genre_name_dir_is_the_genre_folder():
    assert resolve_library_root(
        "/Volumes/TheLibrary/Audio/Lossless/Rock/Rock", SCHEMA,
    ) == "/Volumes/TheLibrary/Audio/Lossless"

def test_resolve_library_root_genre_shares_super_genre_name_dir_is_an_album():
    assert resolve_library_root(
        "/Volumes/TheLibrary/Audio/Lossless/Jazz/Jazz/Davis, Miles/[1959] Kind of Blue", SCHEMA,
    ) == "/Volumes/TheLibrary/Audio/Lossless"

################################################################################
### library_scope_depth
################################################################################

def test_library_scope_depth_root_itself():
    assert library_scope_depth("/lib", "/lib") == 0

def test_library_scope_depth_super_genre_folder():
    assert library_scope_depth("/lib/Jazz", "/lib") == 1

def test_library_scope_depth_genre_folder():
    assert library_scope_depth("/lib/Jazz/Bebop", "/lib") == 2

def test_library_scope_depth_artist_folder():
    assert library_scope_depth("/lib/Jazz/Bebop/Davis, Miles", "/lib") == 3

################################################################################
### find_library_root
################################################################################

def test_find_library_root_popular_walks_up_to_the_root():
    assert find_library_root("/Volumes/TheLibrary/Audio/Lossy/Jazz/Bebop", SCHEMA) == \
        "/Volumes/TheLibrary/Audio/Lossy"

def test_find_library_root_classical_is_dir_itself():
    # Classical has no Super-Genre folders, even when a folder name matches one.
    assert find_library_root("/Volumes/TheLibrary/Audio/Lossless-Classical/Jazz", get_schema('classical')) == \
        "/Volumes/TheLibrary/Audio/Lossless-Classical/Jazz"
