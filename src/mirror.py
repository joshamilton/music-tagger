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

MIRROR_FIELDNAMES = [
    'album', 'lossless_path', 'lossy_path', 'reason', 'lossless_tracks', 'lossy_tracks',
    'missing_tracks', 'extra_tracks', 'tag_differences', 'notes',
]
LOSSY_ONLY_FIELDNAMES = ['lossy_path', 'artist', 'track_count']
DONE_FIELDNAMES = ['album', 'lossy_path', 'tracks_converted', 'tracks_skipped', 'extras_copied']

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
    prefix = nfc(os.path.join(lossy_root, album)) + '/'
    cursor = connection.execute(
        "DELETE FROM tracks WHERE substr(path, 1, ?) = ?", (len(prefix), prefix)
    )
    has_cache = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'identity_cache'"
    ).fetchone()
    if has_cache:
        connection.execute("DELETE FROM identity_cache WHERE substr(path, 1, ?) = ?", (len(prefix), prefix))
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
        write_csv(paths[3], DONE_FIELDNAMES, done)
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


def run(args: argparse.Namespace) -> None:
    """
    Entry point for `tagger.py mirror`.

    Args:
        args: Parsed arguments (mode, dir, lossless_root; optionally lossless_catalog,
            lossy_catalog, output_dir, file_list_out, album_list_out, jobs).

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
    logger.info("Wrote: " + ", ".join(paths))
    if args.mode == 'live':
        logger.info(
            f"Replaced {len(outcome.done) if outcome else 0} album(s); {len(remaining)} not finished. "
            f"Run cleanup, standardize, and catalog on the Lossy library next."
        )
        if remaining:
            raise RuntimeError(f"{len(remaining)} album(s) were not finished; they stay in {paths[0]}.")
