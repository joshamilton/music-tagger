################################################################################
### mirror.py
### Copyright (c) 2026, Joshua J Hamilton
### Keeps the Lossy (MP3) library an exact mirror of the Lossless (FLAC)
### library. Lossless is always the correct copy.
###
### An album is a mirror when the Lossy album at the same relative path has the
### same disc folders and the same audio file names (only the extension
### differs), and every paired track has identical values for the eight catalog
### tags. Track length is not compared. Both libraries are read from their
### catalog databases (the catalog command), so no audio file is opened.
###
### An album that is not a mirror is replaced: dry-run lists it; live deletes
### the old Lossy album and converts the album again from its FLAC files
### (lossy_convert.py). A Lossless album with no Lossy album is converted. No
### album is ever added to Lossless, and a Lossy album with no Lossless album is
### only reported.
###
### Modes: dry-run (compare and write the reports), live (compare, replace
### every album that is not a mirror, write the reports of what is left).
###
### --lossy-holds picks what the Lossy library is for. 'all' is the behavior
### above. 'unique' keeps only albums that Lossless does not have: nothing is
### converted, and live deletes every Lossy album that has a Lossless album at
### the same path, with its catalog rows. It then rebuilds the Lossy catalog
### workbook from the database, so the catalog needs no new scan.
################################################################################

################################################################################
### Import packages
################################################################################

import argparse
import csv
import logging
import os
import re
import shutil
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from tqdm import tqdm

import lossy_convert
from catalog import export_workbook, xlsx_path_for_db
from popular import resolve_library_root
from schema import get_schema
from utils import console_logging_through_tqdm, real_path, write_album_list, write_file_list

logger = logging.getLogger(__name__)

################################################################################
### Constants
################################################################################

# The catalog database's name in each library's root, when it is not given.
CATALOG_NAME = 'catalog.db'

# Report names, written to --output-dir.
MIRROR_REPORT = 'mirror.csv'
LOSSY_ONLY_LOSSLESS_ARTIST_REPORT = 'mirror_lossy_only_lossless_artist.csv'
LOSSY_ONLY_UNIQUE_ARTIST_REPORT = 'mirror_lossy_only_unique_artist.csv'
DONE_REPORT = 'mirror_done.csv'
CATALOG_CHECK_REPORT = 'mirror_catalog_check.csv'

MIRROR_FIELDNAMES = [
    'album', 'lossless_path', 'lossy_path', 'reason', 'lossless_tracks', 'lossy_tracks',
    'missing_tracks', 'extra_tracks', 'tag_differences', 'notes',
]
LOSSY_ONLY_FIELDNAMES = ['lossy_path', 'artist', 'track_count']
DONE_FIELDNAMES = ['album', 'lossy_path', 'tracks_converted', 'tracks_skipped', 'extras_copied']
DELETED_FIELDNAMES = ['album', 'lossy_path', 'tracks_deleted']
CATALOG_CHECK_FIELDNAMES = ['path', 'problem']

# What the Lossy library is for (--lossy-holds).
LOSSY_HOLDS_ALL = 'all'
LOSSY_HOLDS_UNIQUE = 'unique'

# Files and folders that Synology and the desktop add. They do not make a folder non-empty.
SYSTEM_NAMES = {'.ds_store', 'thumbs.db', '@eadir'}

# Suffix of the copy of a catalog file that a live unique run makes before it deletes anything.
BACKUP_SUFFIX = '.before-mirror'

# The eight catalog columns that must be identical between a Lossless track and its Lossy copy.
TAG_COLUMNS = [
    'artist', 'album_artist', 'album', 'title', 'date', 'genre', 'track_number', 'disc_number',
]

LOSSLESS_EXTENSION = '.flac'
LOSSY_EXTENSION = '.mp3'

# Reasons an album is not a mirror.
REASON_NO_LOSSY_ALBUM = 'no-lossy-album'
REASON_MISSING_TRACK = 'missing-track'
REASON_EXTRA_TRACK = 'extra-track'
REASON_TAG_DIFFERS = 'tag-differs'
REASON_REDUNDANT = 'redundant'
CATALOG_ON_DISK_ONLY = 'on-disk-not-in-catalog'
CATALOG_ONLY = 'in-catalog-not-on-disk'

DISC_FOLDER_RE = re.compile(r'^Disc \d+$')

# Super-Genre/Genre/Artist/[Grouping/]Album: an album path has at least this many parts.
MIN_ALBUM_PATH_PARTS = 4
ARTIST_PART_INDEX = 2

# Track file name (without extension, with its folders) -> its eight tag values.
TrackTags = dict[str, tuple[str, ...]]

################################################################################
### Data classes
################################################################################

@dataclass
class AlbumDifference:
    """One album that is not a mirror."""
    album: str
    reasons: list[str] = field(default_factory=list)
    lossless_tracks: int = 0
    lossy_tracks: int = 0
    missing: list[str] = field(default_factory=list)
    extra: list[str] = field(default_factory=list)
    tag_differences: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

################################################################################
### Read the catalogs
################################################################################

def clean_tag(value: object) -> str:
    """
    Make a catalog value comparable: NFC text. An empty value and a missing
    value are the same. Nothing else changes (no trimming, no case folding).

    Args:
        value: A value from the catalog (text or None).

    Returns:
        The NFC text; an empty string for None.
    """
    if value is None:
        return ''
    return unicodedata.normalize('NFC', str(value))


def nfc(text: str) -> str:
    """
    Args:
        text: Any text.

    Returns:
        The text in Unicode normalization form NFC.
    """
    return unicodedata.normalize('NFC', text)


def open_catalog(database: str, writable: bool = False) -> sqlite3.Connection:
    """
    Args:
        database: Path of a catalog.db file.
        writable: True to open it for writing; else it is opened read-only.

    Returns:
        The open connection.
    """
    if writable:
        return sqlite3.connect(database)
    return sqlite3.connect(f"file:{quote(database)}?mode=ro", uri=True)


def load_catalog(database: str, root: str, extension: str) -> TrackTags:
    """
    Read every audio track of one library from its catalog database.

    Args:
        database: Path of the catalog.db file.
        root: The library root folder, as the catalog records it.
        extension: '.flac' or '.mp3'.

    Returns:
        The track's path below root, without the extension, as NFC text ->
        its eight tag values (TAG_COLUMNS order).

    Raises:
        ValueError: If the catalog has rows but none is below root (it was built
            from another folder).
    """
    prefix = nfc(root).rstrip('/') + '/'
    tracks: TrackTags = {}
    outside = 0
    connection = open_catalog(database)
    try:
        query = f"SELECT path, {', '.join(TAG_COLUMNS)} FROM tracks"
        for row in connection.execute(query):
            path = nfc(row[0])
            if not path.startswith(prefix):
                outside += 1
                continue
            if not path.lower().endswith(extension):
                continue
            tracks[path[len(prefix):-len(extension)]] = tuple(clean_tag(value) for value in row[1:])
    finally:
        connection.close()
    if outside and not tracks:
        raise ValueError(
            f"No row of {database} is below {root}. Was the catalog built from another folder?"
        )
    if outside:
        logger.warning(f"{database}: {outside} row(s) are not below {root}; they are left out.")
    logger.info(f"{database}: {len(tracks)} {extension} track(s).")
    return tracks


def album_of(track: str) -> str:
    """
    The album folder of a track: the folder above its disc folder, if it has one.

    Args:
        track: The track's path below the library root, without the extension.

    Returns:
        The album path below the library root.
    """
    folders = track.split('/')[:-1]
    if folders and DISC_FOLDER_RE.match(folders[-1]):
        folders = folders[:-1]
    return '/'.join(folders)


def group_by_album(tracks: TrackTags) -> dict[str, TrackTags]:
    """
    Args:
        tracks: The tracks of one library.

    Returns:
        Album path -> the tracks of that album.
    """
    albums: dict[str, TrackTags] = {}
    for track, tags in tracks.items():
        albums.setdefault(album_of(track), {})[track] = tags
    return albums


def in_scope(album: str, scope: str) -> bool:
    """
    Args:
        album: An album path below the library root.
        scope: The folder below the root that --dir names ('' for the whole library).

    Returns:
        True when the album is the scope folder or below it.
    """
    return not scope or album == scope or album.startswith(scope + '/')


def artist_of(album: str) -> str:
    """
    Args:
        album: An album path below the library root.

    Returns:
        The Artist folder name (Super-Genre/Genre/Artist/...), or '' for a short path.
    """
    parts = album.split('/')
    return parts[ARTIST_PART_INDEX] if len(parts) > ARTIST_PART_INDEX else ''

################################################################################
### Compare
################################################################################

def compare_album(album: str, lossless: TrackTags, lossy: Optional[TrackTags]) -> Optional[AlbumDifference]:
    """
    Compare one Lossless album with the Lossy album at the same path.

    Args:
        album: The album path below the library root.
        lossless: The Lossless tracks of the album.
        lossy: The Lossy tracks of the album, or None when there is no Lossy album.

    Returns:
        The difference, or None when the Lossy album is a mirror.
    """
    difference = AlbumDifference(album=album, lossless_tracks=len(lossless), lossy_tracks=len(lossy or {}))
    if not lossy:
        difference.reasons.append(REASON_NO_LOSSY_ALBUM)
        return difference

    difference.missing = sorted(track for track in lossless if track not in lossy)
    difference.extra = sorted(track for track in lossy if track not in lossless)
    if difference.missing:
        difference.reasons.append(REASON_MISSING_TRACK)
    if difference.extra:
        difference.reasons.append(REASON_EXTRA_TRACK)
    for track in sorted(set(lossless) & set(lossy)):
        changed = [
            name for name, left, right in zip(TAG_COLUMNS, lossless[track], lossy[track]) if left != right
        ]
        if changed:
            difference.tag_differences.append(f"{track.rsplit('/', 1)[-1]}: {', '.join(changed)}")
    if difference.tag_differences:
        difference.reasons.append(REASON_TAG_DIFFERS)
    return difference if difference.reasons else None


def find_differences(
    lossless_albums: dict[str, TrackTags], lossy_albums: dict[str, TrackTags], scope: str,
) -> list[AlbumDifference]:
    """
    Args:
        lossless_albums: Album path -> Lossless tracks.
        lossy_albums: Album path -> Lossy tracks.
        scope: The folder below the library root to compare ('' for all).

    Returns:
        One difference for each Lossless album in scope that is not mirrored, sorted by album.
    """
    differences = []
    for album in sorted(lossless_albums):
        if in_scope(album, scope):
            difference = compare_album(album, lossless_albums[album], lossy_albums.get(album))
            if difference:
                differences.append(difference)
    return differences


def find_lossy_only(
    lossless_albums: dict[str, TrackTags], lossy_albums: dict[str, TrackTags], scope: str,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """
    Sort the Lossy albums that have no Lossless album at the same path by artist.

    Args:
        lossless_albums: Album path -> Lossless tracks (the whole library, for the artists).
        lossy_albums: Album path -> Lossy tracks.
        scope: The folder below the library root to report ('' for all).

    Returns:
        (rows for an artist that Lossless has, rows for an artist that it does not have).
    """
    lossless_artists = {artist_of(album) for album in lossless_albums}
    known, unique = [], []
    for album in sorted(lossy_albums):
        if album in lossless_albums or not in_scope(album, scope):
            continue
        artist = artist_of(album)
        row = {'lossy_path': album, 'artist': artist, 'track_count': len(lossy_albums[album])}
        (known if artist in lossless_artists else unique).append(row)
    return known, unique

################################################################################
### Replace an album
################################################################################

def count_audio_files(folder: str, extension: str) -> int:
    """
    Args:
        folder: A folder.
        extension: The audio extension, with the dot.

    Returns:
        The number of files under folder (all levels) that end with extension.
    """
    return sum(
        1 for _, _, names in os.walk(folder) for name in names if name.lower().endswith(extension)
    )


def check_before_delete(
    album: str, lossless_root: str, lossy_root: str, catalog_rows: int,
) -> tuple[list[str], Optional[str], Optional[str]]:
    """
    Check that an album can be replaced, by reading its folders only.

    Args:
        album: The album path below the library roots.
        lossless_root: The Lossless library folder.
        lossy_root: The Lossy library folder.
        catalog_rows: The Lossy catalog's number of tracks in the album.

    Returns:
        (reasons the album is refused, empty when it can be replaced; the Lossless
        album folder as the disk spells it; the Lossy album folder as the disk
        spells it, or None when there is none).
    """
    problems = []
    if len(album.split('/')) < MIN_ALBUM_PATH_PARTS:
        problems.append(f"the path has fewer than {MIN_ALBUM_PATH_PARTS} parts: {album}")
        return problems, None, None
    lossless_album = real_path(os.path.join(lossless_root, album))
    if lossless_album is None or count_audio_files(lossless_album, LOSSLESS_EXTENSION) == 0:
        problems.append("the Lossless album holds no FLAC file")
    lossy_album = real_path(os.path.join(lossy_root, album))
    if lossy_album is not None and catalog_rows:
        on_disk = count_audio_files(lossy_album, LOSSY_EXTENSION)
        if on_disk != catalog_rows:
            problems.append(
                f"the Lossy catalog has {catalog_rows} track(s) but the folder holds {on_disk}; "
                f"the catalog is out of date"
            )
    return problems, lossless_album, lossy_album


def delete_catalog_rows(connection: sqlite3.Connection, lossy_root: str, album: str) -> int:
    """
    Delete the rows of an album from the Lossy catalog (the tracks and the stored MP3 identities).

    Args:
        connection: Open, writable connection to the Lossy catalog.
        lossy_root: The Lossy library folder.
        album: The album path below the root.

    Returns:
        The number of track rows deleted.
    """
    # The folder's rows are the paths from 'folder/' up to (not including) 'folder0' ('0' is the
    # character after '/'). A range lets SQLite use the index on path; a substr() test reads every row.
    prefix = nfc(os.path.join(lossy_root, album)) + '/'
    upper = prefix[:-1] + '0'
    cursor = connection.execute("DELETE FROM tracks WHERE path >= ? AND path < ?", (prefix, upper))
    has_cache = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'identity_cache'"
    ).fetchone()
    if has_cache:
        connection.execute("DELETE FROM identity_cache WHERE path >= ? AND path < ?", (prefix, upper))
    connection.commit()
    return cursor.rowcount


def unexpected_mp3_files(lossy_album: str, expected: set[str]) -> list[str]:
    """
    Args:
        lossy_album: The Lossy album folder.
        expected: The MP3 paths the conversion made or found.

    Returns:
        The MP3 files in the folder that are not in expected (for example, left by a stopped run).
    """
    found = [
        os.path.join(directory, name)
        for directory, _, names in os.walk(lossy_album)
        for name in names if name.lower().endswith(LOSSY_EXTENSION)
    ]
    known = {nfc(path) for path in expected}
    return sorted(path for path in found if nfc(path) not in known)


@dataclass
class LiveOutcome:
    """What a live run did."""
    done: list[dict[str, object]] = field(default_factory=list)
    remaining: list[AlbumDifference] = field(default_factory=list)
    new_files: list[str] = field(default_factory=list)
    new_albums: list[str] = field(default_factory=list)


def replace_albums(
    differences: list[AlbumDifference],
    lossy_albums: dict[str, TrackTags],
    lossless_root: str,
    lossy_root: str,
    lossy_database: str,
    jobs: int,
    outcome: LiveOutcome,
) -> None:
    """
    Replace each album: delete the old Lossy album and convert it from its FLAC files.
    An album that is refused or does not finish is left in outcome.remaining, with notes.

    Args:
        differences: The albums that are not mirrors.
        lossy_albums: Album path -> Lossy tracks, as the catalog has them.
        lossless_root: The Lossless library folder.
        lossy_root: The Lossy library folder.
        lossy_database: Path of the Lossy catalog.db.
        jobs: Tracks converted at the same time.
        outcome: Filled in as each album finishes.
    """
    connection = open_catalog(lossy_database, writable=True)
    try:
        with console_logging_through_tqdm():
            for index, difference in enumerate(
                tqdm(differences, desc="Mirroring albums", unit="album"), start=1
            ):
                album = difference.album
                logger.debug(f"[{index}/{len(differences)}] {album} ({', '.join(difference.reasons)})")
                rows = len(lossy_albums.get(album, {}))
                problems, lossless_album, lossy_album = check_before_delete(album, lossless_root, lossy_root, rows)
                if problems:
                    difference.notes.extend(problems)
                    outcome.remaining.append(difference)
                    logger.error(f"Refused {album}: {'; '.join(problems)}")
                    continue

                # Only an album that the catalog knows is deleted. A folder the catalog does not know
                # is what a stopped run leaves; the converter finishes it.
                if rows and lossy_album:
                    shutil.rmtree(lossy_album)
                    delete_catalog_rows(connection, lossy_root, album)
                    logger.debug(f"Deleted the old Lossy album {album} ({rows} track(s)).")

                result = lossy_convert.convert_album(
                    Path(lossless_album), Path(lossless_root), Path(lossy_root), jobs=jobs,
                )
                leftovers = unexpected_mp3_files(result.lossy_path, set(result.mp3_paths)) if result.lossy_path else []
                for path in leftovers:
                    result.notes.append(f"unexpected MP3 file in the Lossy album: {path}")
                outcome.new_files.extend(result.mp3_paths)
                if result.mp3_paths:
                    outcome.new_albums.append(result.lossy_path)
                if result.complete and not leftovers:
                    outcome.done.append({
                        'album': album, 'lossy_path': result.lossy_path,
                        'tracks_converted': result.tracks_converted,
                        'tracks_skipped': result.tracks_skipped, 'extras_copied': result.extras_copied,
                    })
                else:
                    difference.notes.extend(result.notes or ['the conversion did not finish'])
                    outcome.remaining.append(difference)
                    logger.error(f"Not finished {album}: {'; '.join(difference.notes)}")
    finally:
        connection.close()

################################################################################
### Unique mode: delete the albums that Lossless has
################################################################################

def find_redundant(
    lossless_albums: dict[str, TrackTags], lossy_albums: dict[str, TrackTags], scope: str,
) -> list[AlbumDifference]:
    """
    Find the Lossy albums that have a Lossless album at the same path. Whether their
    tracks, tags, or extra files match the Lossless album does not matter.

    Args:
        lossless_albums: Album path -> Lossless tracks.
        lossy_albums: Album path -> Lossy tracks.
        scope: The folder below the library root to look in ('' for all).

    Returns:
        One entry per redundant Lossy album in scope, sorted by album.
    """
    return [
        AlbumDifference(
            album=album, reasons=[REASON_REDUNDANT],
            lossless_tracks=len(lossless_albums[album]), lossy_tracks=len(lossy_albums[album]),
        )
        for album in sorted(lossy_albums)
        if in_scope(album, scope) and album in lossless_albums
    ]


def check_before_delete_unique(
    album: str, lossless_root: str, lossy_root: str,
) -> tuple[list[str], Optional[str]]:
    """
    Check that a redundant Lossy album can be deleted, by reading folders only. The Lossless
    album must be on the disk, because it is the copy that stays.

    Args:
        album: The album path below the library roots.
        lossless_root: The Lossless library folder.
        lossy_root: The Lossy library folder.

    Returns:
        (reasons the album is refused, empty when it can be deleted; the Lossy album
        folder as the disk spells it, or None when there is none).
    """
    if len(album.split('/')) < MIN_ALBUM_PATH_PARTS:
        return [f"the path has fewer than {MIN_ALBUM_PATH_PARTS} parts: {album}"], None
    problems = []
    lossless_album = real_path(os.path.join(lossless_root, album))
    if lossless_album is None or count_audio_files(lossless_album, LOSSLESS_EXTENSION) == 0:
        problems.append("the Lossless album holds no FLAC file")
    return problems, real_path(os.path.join(lossy_root, album))


def remove_empty_parents(lossy_root: str, album: str) -> list[str]:
    """
    Remove the folders above a deleted album, from the nearest up to and including its
    Super-Genre folder, for as long as each holds nothing but system entries (.DS_Store,
    Thumbs.db, @eaDir). The library root is never removed.

    Args:
        lossy_root: The Lossy library folder.
        album: The album path below the root.

    Returns:
        The folders removed.
    """
    removed = []
    parts = album.split('/')[:-1]
    while parts:
        folder = real_path(os.path.join(lossy_root, *parts))
        if folder is not None:
            if not os.path.isdir(folder):
                break
            entries = os.listdir(folder)
            if any(entry.lower() not in SYSTEM_NAMES for entry in entries):
                break
            shutil.rmtree(folder)
            removed.append(folder)
        parts.pop()
    return removed


def delete_redundant_albums(
    differences: list[AlbumDifference],
    lossless_root: str,
    lossy_root: str,
    lossy_database: str,
    outcome: LiveOutcome,
) -> None:
    """
    Delete each redundant Lossy album, then its catalog rows, then the folders it leaves empty.
    The rows go last, so a stopped run leaves rows that the next run deletes (a folder that is
    already gone is not an error). An album that is refused or cannot be deleted is left in
    outcome.remaining, with notes.

    Args:
        differences: The redundant Lossy albums (find_redundant).
        lossless_root: The Lossless library folder.
        lossy_root: The Lossy library folder.
        lossy_database: Path of the Lossy catalog.db.
        outcome: Filled in as each album is deleted.
    """
    connection = open_catalog(lossy_database, writable=True)
    try:
        with console_logging_through_tqdm():
            for index, difference in enumerate(
                tqdm(differences, desc="Deleting redundant Lossy albums", unit="album"), start=1
            ):
                album = difference.album
                logger.debug(f"[{index}/{len(differences)}] {album}")
                problems, lossy_album = check_before_delete_unique(album, lossless_root, lossy_root)
                if not problems and lossy_album:
                    try:
                        shutil.rmtree(lossy_album)
                    except OSError as error:
                        problems.append(f"the Lossy album could not be deleted: {error}")
                if problems:
                    difference.notes.extend(problems)
                    outcome.remaining.append(difference)
                    logger.error(f"Refused {album}: {'; '.join(problems)}")
                    continue
                delete_catalog_rows(connection, lossy_root, album)
                for folder in remove_empty_parents(lossy_root, album):
                    logger.debug(f"Removed the empty folder {folder}")
                logger.debug(f"Deleted the Lossy album {album} ({difference.lossy_tracks} track(s)).")
                outcome.done.append({
                    'album': album, 'lossy_path': os.path.join(lossy_root, album),
                    'tracks_deleted': difference.lossy_tracks,
                })
    finally:
        connection.close()


def back_up_catalog(database: str) -> list[str]:
    """
    Copy the catalog database and its workbook to '<name>.before-mirror' in the same
    folder, replacing earlier copies. A workbook that does not exist is skipped.

    Args:
        database: Path of the Lossy catalog.db.

    Returns:
        The copies made.
    """
    copies = []
    for path in (database, xlsx_path_for_db(database)):
        if os.path.isfile(path):
            copy = path + BACKUP_SUFFIX
            shutil.copy2(path, copy)
            copies.append(copy)
    return copies


def refresh_lossy_catalog(database: str) -> None:
    """
    After albums were deleted: shrink the database file and build the workbook again from the
    database. The workbook's summary tabs list distinct values, so they change too.

    Args:
        database: Path of the Lossy catalog.db.
    """
    schema = get_schema('popular')
    connection = open_catalog(database, writable=True)
    try:
        connection.execute("VACUUM")
        export_workbook(connection, schema, xlsx_path_for_db(database))
    finally:
        connection.close()


def check_catalog_against_disk(lossy_root: str, database: str) -> list[dict[str, object]]:
    """
    Compare the MP3 files on the disk with the tracks of the Lossy catalog, by name only. No
    file is opened.

    Args:
        lossy_root: The Lossy library folder.
        database: Path of the Lossy catalog.db.

    Returns:
        One row per difference: the path, and the problem.
    """
    on_disk = set()
    for directory, folders, names in os.walk(lossy_root):
        folders[:] = [folder for folder in folders if folder.lower() not in SYSTEM_NAMES]
        for name in names:
            if name.lower().endswith(LOSSY_EXTENSION):
                path = nfc(os.path.join(directory, name))
                on_disk.add(path[len(nfc(lossy_root).rstrip('/')) + 1:-len(LOSSY_EXTENSION)])
    in_catalog = set(load_catalog(database, lossy_root, LOSSY_EXTENSION))
    rows = [
        {'path': os.path.join(lossy_root, track) + LOSSY_EXTENSION, 'problem': CATALOG_ON_DISK_ONLY}
        for track in sorted(on_disk - in_catalog)
    ] + [
        {'path': os.path.join(lossy_root, track) + LOSSY_EXTENSION, 'problem': CATALOG_ONLY}
        for track in sorted(in_catalog - on_disk)
    ]
    logger.info(f"Catalog check: {len(on_disk)} MP3 file(s) on disk, {len(in_catalog)} in the catalog, "
                f"{len(rows)} difference(s).")
    return rows

################################################################################
### Reports
################################################################################

def write_csv(path: str, fieldnames: list[str], rows: list[dict[str, object]]) -> None:
    """
    Write a report as UTF-8 with a byte order mark, so Excel reads accented names.

    Args:
        path: The CSV file.
        fieldnames: The columns.
        rows: One dict per row.
    """
    with open(path, 'w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def mirror_row(difference: AlbumDifference, lossless_root: str, lossy_root: str) -> dict[str, object]:
    """
    Args:
        difference: An album that is not a mirror.
        lossless_root: The Lossless library folder.
        lossy_root: The Lossy library folder.

    Returns:
        The row of mirror.csv.
    """
    def names(tracks: list[str]) -> str:
        return ' | '.join(track.rsplit('/', 1)[-1] for track in tracks)

    return {
        'album': difference.album,
        'lossless_path': os.path.join(lossless_root, difference.album),
        'lossy_path': os.path.join(lossy_root, difference.album),
        'reason': ' | '.join(difference.reasons),
        'lossless_tracks': difference.lossless_tracks,
        'lossy_tracks': difference.lossy_tracks,
        'missing_tracks': names(difference.missing),
        'extra_tracks': names(difference.extra),
        'tag_differences': ' | '.join(difference.tag_differences),
        'notes': ' | '.join(difference.notes),
    }


def write_reports(
    output_dir: str,
    differences: list[AlbumDifference],
    known_artist: list[dict[str, object]],
    unique_artist: list[dict[str, object]],
    done: Optional[list[dict[str, object]]],
    lossless_root: str,
    lossy_root: str,
    done_fieldnames: Optional[list[str]] = None,
) -> list[str]:
    """
    Write the reports of a run.

    Args:
        output_dir: The folder for the reports.
        differences: The albums that are not mirrors (after a live run, those that were not finished).
        known_artist: Lossy-only albums by an artist that Lossless has.
        unique_artist: Lossy-only albums by an artist that Lossless does not have.
        done: The albums a live run finished, or None after a dry run.
        lossless_root: The Lossless library folder.
        lossy_root: The Lossy library folder.
        done_fieldnames: The columns of mirror_done.csv (default: DONE_FIELDNAMES).

    Returns:
        The paths written.
    """
    paths = [
        os.path.join(output_dir, MIRROR_REPORT),
        os.path.join(output_dir, LOSSY_ONLY_LOSSLESS_ARTIST_REPORT),
        os.path.join(output_dir, LOSSY_ONLY_UNIQUE_ARTIST_REPORT),
    ]
    write_csv(paths[0], MIRROR_FIELDNAMES, [mirror_row(item, lossless_root, lossy_root) for item in differences])
    write_csv(paths[1], LOSSY_ONLY_FIELDNAMES, known_artist)
    write_csv(paths[2], LOSSY_ONLY_FIELDNAMES, unique_artist)
    if done is not None:
        paths.append(os.path.join(output_dir, DONE_REPORT))
        write_csv(paths[3], done_fieldnames or DONE_FIELDNAMES, done)
    return paths


def write_lists(args: argparse.Namespace, outcome: LiveOutcome) -> None:
    """
    Write --file-list-out and --album-list-out. A path with a newline in it cannot be
    written, because each list holds one path per line; it is logged and left out.

    Args:
        args: Parsed arguments (file_list_out, album_list_out).
        outcome: What the live run did.
    """
    def writable(paths: list[str], what: str) -> list[str]:
        kept = [path for path in paths if '\n' not in path and '\r' not in path]
        for path in paths:
            if path not in kept:
                logger.warning(f"A {what} path has a line break and is left out of the list: {path!r}")
        return kept

    file_list_out = getattr(args, 'file_list_out', None)
    if file_list_out:
        files = writable(outcome.new_files, 'file')
        write_file_list(file_list_out, files)
        logger.info(f"Wrote {len(files)} file path(s) to {file_list_out}.")
    album_list_out = getattr(args, 'album_list_out', None)
    if album_list_out:
        albums = writable(outcome.new_albums, 'album')
        write_album_list(album_list_out, albums)
        logger.info(f"Wrote {len(albums)} album folder path(s) to {album_list_out}.")

################################################################################
### Run
################################################################################

def lossy_library_root(args: argparse.Namespace) -> str:
    """
    Args:
        args: Parsed arguments (dir).

    Returns:
        The Lossy library root, found from --dir (which may be a Super-Genre folder).
    """
    return resolve_library_root(os.path.abspath(args.dir), get_schema('popular'))


def lossless_catalog_path(args: argparse.Namespace) -> str:
    """
    Args:
        args: Parsed arguments (lossless_root, lossless_catalog).

    Returns:
        --lossless-catalog, or catalog.db in --lossless-root.
    """
    return getattr(args, 'lossless_catalog', None) or os.path.join(args.lossless_root, CATALOG_NAME)


def lossy_catalog_path(args: argparse.Namespace) -> str:
    """
    Args:
        args: Parsed arguments (dir, lossy_catalog).

    Returns:
        --lossy-catalog, or catalog.db in the Lossy library root.
    """
    return getattr(args, 'lossy_catalog', None) or os.path.join(lossy_library_root(args), CATALOG_NAME)


def summarize(differences: list[AlbumDifference], known: int, unique: int) -> list[str]:
    """
    Args:
        differences: The albums that are not mirrors.
        known: Lossy-only albums by an artist that Lossless has.
        unique: Lossy-only albums by an artist that Lossless does not have.

    Returns:
        Log lines that count the result.
    """
    reasons: dict[str, int] = {}
    for difference in differences:
        for reason in difference.reasons:
            reasons[reason] = reasons.get(reason, 0) + 1
    counts = ', '.join(f"{count} {reason}" for reason, count in sorted(reasons.items())) or 'none'
    return [
        f"{len(differences)} Lossless album(s) are not mirrored ({counts}).",
        f"{known + unique} Lossy-only album(s): {known} by an artist that Lossless has, "
        f"{unique} by an artist that it does not have.",
    ]


def summarize_redundant(redundant: list[AlbumDifference], known: int, unique: int) -> list[str]:
    """
    Args:
        redundant: The Lossy albums that have a Lossless album at the same path.
        known: Lossy-only albums by an artist that Lossless has.
        unique: Lossy-only albums by an artist that Lossless does not have.

    Returns:
        Log lines that count the result.
    """
    tracks = sum(difference.lossy_tracks for difference in redundant)
    return [
        f"{len(redundant)} Lossy album(s) ({tracks} track(s)) have a Lossless album at the same path.",
        f"{known + unique} Lossy-only album(s): {known} by an artist that Lossless has, "
        f"{unique} by an artist that it does not have.",
    ]


def run_unique(
    args: argparse.Namespace,
    lossless_albums: dict[str, TrackTags],
    lossy_albums: dict[str, TrackTags],
    scope: str,
    lossless_root: str,
    lossy_root: str,
    lossy_database: str,
    output_dir: str,
) -> None:
    """
    The --lossy-holds unique run: list, and with --mode live delete, every Lossy album that has
    a Lossless album at the same path. Then update the Lossy catalog and its workbook.

    Args:
        args: Parsed arguments (mode).
        lossless_albums: Album path -> Lossless tracks.
        lossy_albums: Album path -> Lossy tracks, as the catalog has them.
        scope: The folder below the Lossy root to work on ('' for all).
        lossless_root: The Lossless library folder.
        lossy_root: The Lossy library folder.
        lossy_database: Path of the Lossy catalog.db.
        output_dir: The folder for the reports.

    Raises:
        RuntimeError: If a live run could not delete every album, or could not update the workbook.
    """
    redundant = find_redundant(lossless_albums, lossy_albums, scope)
    known, unique = find_lossy_only(lossless_albums, lossy_albums, scope)
    for line in summarize_redundant(redundant, len(known), len(unique)):
        logger.info(line)

    outcome: Optional[LiveOutcome] = None
    remaining = redundant
    catalog_error: Optional[str] = None
    if args.mode == 'live':
        outcome = LiveOutcome()
        if redundant:
            for copy in back_up_catalog(lossy_database):
                logger.info(f"Copied the catalog file to {copy}.")
            delete_redundant_albums(redundant, lossless_root, lossy_root, lossy_database, outcome)
            if outcome.done:
                try:
                    refresh_lossy_catalog(lossy_database)
                    logger.info(f"Updated {lossy_database} and {xlsx_path_for_db(lossy_database)}.")
                except Exception as error:
                    catalog_error = f"The Lossy catalog was not fully updated: {error}"
                    logger.error(catalog_error)
            remaining = outcome.remaining

    check_rows = None
    if getattr(args, 'check_catalog', False):
        check_rows = check_catalog_against_disk(lossy_root, lossy_database)

    paths = write_reports(
        output_dir, remaining, known, unique, outcome.done if outcome else None,
        lossless_root, lossy_root, done_fieldnames=DELETED_FIELDNAMES,
    )
    if check_rows is not None:
        paths.append(os.path.join(output_dir, CATALOG_CHECK_REPORT))
        write_csv(paths[-1], CATALOG_CHECK_FIELDNAMES, check_rows)
    logger.info("Wrote: " + ", ".join(paths))
    if args.mode == 'live':
        logger.info(f"Deleted {len(outcome.done) if outcome else 0} album(s); {len(remaining)} not deleted.")
        if catalog_error:
            raise RuntimeError(catalog_error)
        if remaining:
            raise RuntimeError(f"{len(remaining)} album(s) were not deleted; they stay in {paths[0]}.")


def run(args: argparse.Namespace) -> None:
    """
    Entry point for `tagger.py mirror`.

    Args:
        args: Parsed arguments (lossy_holds, mode, dir, lossless_root; optionally lossless_catalog,
            lossy_catalog, output_dir, file_list_out, album_list_out, jobs, check_catalog).

    Raises:
        RuntimeError: If a live run could not finish every album.
    """
    scan_dir = os.path.abspath(args.dir)
    lossless_root = os.path.abspath(args.lossless_root)
    lossy_root = lossy_library_root(args)
    output_dir = getattr(args, 'output_dir', None) or lossy_root
    jobs = getattr(args, 'jobs', 3) or 1
    relative = os.path.relpath(scan_dir, lossy_root)
    scope = '' if relative == os.curdir else nfc(relative.replace(os.sep, '/'))
    if scope:
        logger.info(f"--dir is inside the Lossy library; comparing only '{scope}' (root: '{lossy_root}').")

    lossy_database = lossy_catalog_path(args)
    lossless_albums = group_by_album(load_catalog(lossless_catalog_path(args), lossless_root, LOSSLESS_EXTENSION))
    lossy_albums = group_by_album(load_catalog(lossy_database, lossy_root, LOSSY_EXTENSION))

    if args.lossy_holds == LOSSY_HOLDS_UNIQUE:
        run_unique(args, lossless_albums, lossy_albums, scope, lossless_root, lossy_root, lossy_database, output_dir)
        return

    differences = find_differences(lossless_albums, lossy_albums, scope)
    known, unique = find_lossy_only(lossless_albums, lossy_albums, scope)
    for line in summarize(differences, len(known), len(unique)):
        logger.info(line)

    outcome: Optional[LiveOutcome] = None
    remaining = differences
    if args.mode == 'live' and differences:
        problem = lossy_convert.check_encoder()
        if problem:
            raise RuntimeError(problem)
        outcome = LiveOutcome()
        try:
            replace_albums(differences, lossy_albums, lossless_root, lossy_root, lossy_database, jobs, outcome)
        finally:
            write_lists(args, outcome)
        remaining = outcome.remaining
    elif args.mode == 'live':
        outcome = LiveOutcome()
        write_lists(args, outcome)

    done = outcome.done if outcome else None
    paths = write_reports(output_dir, remaining, known, unique, done, lossless_root, lossy_root)
    if getattr(args, 'check_catalog', False):
        paths.append(os.path.join(output_dir, CATALOG_CHECK_REPORT))
        write_csv(paths[-1], CATALOG_CHECK_FIELDNAMES, check_catalog_against_disk(lossy_root, lossy_database))
    logger.info("Wrote: " + ", ".join(paths))
    if args.mode == 'live':
        logger.info(
            f"Replaced {len(outcome.done) if outcome else 0} album(s); {len(remaining)} not finished. "
            f"Run cleanup, standardize, and catalog on the Lossy library next."
        )
        if remaining:
            raise RuntimeError(f"{len(remaining)} album(s) were not finished; they stay in {paths[0]}.")
