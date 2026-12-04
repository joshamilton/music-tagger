################################################################################
### standardize_popular.py
### Copyright (c) 2026, Joshua J Hamilton
### Popular-library standardize (standardize --library-type popular):
###   --dry-run  walks the tree once and writes one combined report, every
###              row scoped to one album (path is always the album folder):
###              one row per album reconciling its GENRE tag against
###              config/library-schema.yml's popular.genres, its ARTIST/
###              ALBUMARTIST tags against its Artist folder, and its folder
###              name against the derived "[earliest DATE] ALBUM"; a
###              genre-folder or grouping-folder problem explodes into one
###              row per album underneath the offending folder; an
###              artist-folder row is emitted only for an album whose own
###              identity disagrees with its Artist folder; an
###              album-collision row is emitted per colliding album, naming
###              its specific collision partner(s). Only rows that need a
###              decision are written ('skipped' albums are counted, not
###              written).
###   --file-list applies every 'planned' row from that report. 'album',
###              'artist-folder', and 'album-collision' rows all apply the
###              same way: an artist retag (ARTIST/ALBUMARTIST rewrite, via
###              new_artist or new_album_artist) if either is filled, else a
###              folder move/rename (via new_path) if that's filled.
###              'grouping-folder' rows move the one album out of the
###              disallowed Grouping folder into new_grouping (or new_path
###              directly), same move mechanism, which also removes the now-
###              empty Grouping folder behind it. Every other ALBUM-naming
###              finding (malformed/compound folder, missing/mixed/padded
###              ALBUM, defective DATE) stays flag-only.
###   (bare --dir, no --dry-run/--file-list) applies a live one-pass pass,
###              mirroring classical's live mode: every string tag (ARTIST,
###              ALBUMARTIST, ALBUM, GENRE, TITLE) is trimmed of leading/
###              trailing whitespace unconditionally; GENRE/ARTIST/
###              ALBUMARTIST/ALBUM/TITLE are TitleCased (GENRE only when
###              doing so is what makes it valid -- an already-valid value
###              is never touched); ARTIST/ALBUMARTIST are sorted
###              alphabetically as a semicolon-delimited list (no "Last,
###              First" reordering -- that stays manual, via the bulk-retag
###              CSV); every track file is renamed to "<TRACKNUMBER> -
###              <TITLE>.<ext>" to match its tags; and the naming-only rename to the derived
###              "[earliest DATE] ALBUM" is applied (no genre/grouping/
###              artist problem at all; an album outside the standard
###              layout is renamed too, since its name does not depend on
###              where it sits). Also writes the same four bulk-
###              retag companion CSVs (Genre/Artist/Album/Title) a dry-run
###              writes. Everything else (genre moves, artist-shape retags,
###              Grouping renames, a rename combined with a genre move,
###              anything flagged) still goes through --dry-run then
###              --file-list.
###
### Both copies of the popular library are handled (--library-format
### lossless or lossy): album discovery, the one walk per album, and every
### tag read and write work on the copy's own audio files (FLAC or MP3,
### opened through audio_backend.open_audio). An MP3 whose tag is not
### ID3v2.4, or that still has an ID3v1 tag, is counted in the log by
### --dry-run and rewritten as ID3v2.4 by a live run. With lossy, the
### CUE/LOG rules do nothing: those files are not allowed there, and
### cleanup deletes them.
###
### Convention for this and future --check-style work: one walk per album
### (collect_album_tracks), not one walk per tag a check needs -- add to
### that single walk rather than giving a new check its own pass over the
### same album. Long per-album loops report progress via tqdm plus a
### periodic logger.info milestone (utils.ALBUM_MILESTONE_INTERVAL), the
### same as every other per-album loop in standardize_classical.py.
################################################################################

################################################################################
### Import packages
################################################################################

import argparse
import logging
import os
import re
import shutil
from collections import Counter
from typing import Any, Optional, Sequence

from tqdm import tqdm

from audio_backend import AudioFile, id3_tag_problem, open_audio
from cue_log import apply_cue_log, plan_cue_log
from disc_track import (
    DiscTrackPlan,
    analyze_disc_track,
    apply_disc_folder_renames,
    apply_subfolder_deletions,
    build_disc_track_input,
    rename_track_file,
    stage_disc_number,
    stage_track_number,
)
from popular import PopularPath, decompose_popular_track_path, library_scope_depth, resolve_library_root
import retag
from retag import RetagGroup, RetagKind
from schema import LibraryFormat, LibrarySchema, get_schema, resolve_library_format
from standardize import (
    SHARED_FIELDNAMES,
    read_report_file_list,
    report_path,
    resolve_album_list,
    write_report_csv,
)
from tag_normalize import (
    collapse_multivalue_tags,
    split_and_alphabetize,
    titlecase_or_leave,
    titlecase_value,
    trim_tags,
)
from utils import (
    ALBUM_MILESTONE_INTERVAL,
    EXCLUDED_DIR_NAMES,
    MAX_TRACK_NAME_BYTES,
    build_safe_filename,
    shortened_track_file_name as utils_shortened_track_file_name,
    earliest_year,
    filenames_match,
    filter_excluded_dirs,
    find_album_folders,
    get_all_tag_values,
    get_tag,
    has_untrimmed_whitespace,
    map_albums,
    nfc_values,
    normalize_nfc,
    prune_excluded_dirs,
    real_path,
    rename_case_only,
    rename_within,
    same_fs_object,
    sanitize_path_component,
    scan_album_tree,
    trim_whitespace,
)

logger = logging.getLogger(__name__)

################################################################################
### Type aliases
################################################################################

# One report row: every column is a string.
Row = dict[str, str]

# One track's tags, as collect_album_tracks builds them (string tag values
# plus 'disc_folder', 'file_basename', 'full_path', and optionally 'audio').
TrackTags = dict[str, Any]

# scan_album_tree's (subfolders, cue_log_by_dir), for one album.
AlbumScan = tuple[dict[str, bool], dict[str, tuple[list[str], list[str]]]]

# (earliest DATE, mapped ALBUM) for one album.
AlbumKey = tuple[str, str]

################################################################################
### Constants
################################################################################

DS_STORE = '.DS_Store'

# A well-formed popular album folder name: "[YYYY] Title" or "[YYYYx] Title"
# (a lower-case letter suffix disambiguates same-year releases and is not
# allowed -- see check_album_naming).
POPULAR_ALBUM_RE = re.compile(r'^\[(\d{4})([a-z]?)\]\s+(.+)$')

# Any "[YYYY]" / "[YYYYx]" bracket anywhere in an album folder name. More
# than one means a compound folder that chains two dated releases.
_ALBUM_YEAR_BRACKET_RE = re.compile(r'\[\d{4}[a-z]?\]')

# A DATE tag value that is exactly a four-digit year (see is_four_digit_year).
DATE_YEAR_RE = re.compile(r'^\d{4}$')

POPULAR_EXTRA_FIELDNAMES = [
    'super_genre', 'genre_folder', 'genre_tag', 'artist', 'album_artist', 'grouping',
    'date', 'album', 'discnumber', 'tracknumber',
    'new_super_genre', 'new_genre_folder', 'new_genre_tag', 'new_artist', 'new_album_artist',
    'new_grouping', 'new_date', 'new_album', 'new_discnumber', 'new_tracknumber',
]

POPULAR_FIELDNAMES = SHARED_FIELDNAMES + POPULAR_EXTRA_FIELDNAMES

# Minimum columns that identify a --file-list CSV as the main report (as
# opposed to one of the bulk-retag companion CSVs).
REPORT_REQUIRED_COLS = {'path', 'type', 'status'}


# Every popular tag except DISCNUMBER/TRACKNUMBER -- disc_track.py already
# checks those two for whitespace on its own.
_POPULAR_SCHEMA_TAGS = get_schema('popular').allowed_tags
POPULAR_TRIM_KEYS = [
    key for key in _POPULAR_SCHEMA_TAGS if key.lower() not in ('discnumber', 'tracknumber')
]

POPULAR_RETAG_KINDS = (
    RetagKind(
        key='genre', original_col='original_genre', new_col='new_genre',
        groups=(RetagGroup('genre', ('GENRE',), 'GENRE'),),
    ),
    RetagKind(
        key='artist', original_col='original_artist', new_col='new_artist',
        groups=(
            RetagGroup('artist', ('ARTIST',), 'ARTIST', split_semicolon=True),
            RetagGroup('album_artist', ('ALBUMARTIST', 'ALBUM ARTIST'), 'ALBUMARTIST'),
        ),
    ),
    RetagKind(
        key='album', original_col='original_album', new_col='new_album',
        groups=(RetagGroup('album', ('ALBUM',), 'ALBUM'),),
    ),
    RetagKind(
        key='title', original_col='original_title', new_col='new_title',
        groups=(RetagGroup('title', ('TITLE',), 'TITLE'),),
    ),
)


def _empty_popular_row() -> Row:
    """
    A blank report row with every POPULAR_FIELDNAMES key set to ''.

    Returns:
        The blank row.
    """
    return {key: '' for key in POPULAR_FIELDNAMES}


def map_album_colons(text: str) -> str:
    """
    Map the ASCII colon and path separators for a popular album folder
    name (alias for utils.sanitize_path_component).

    ':' becomes ' -' (space-hyphen), so "Volume 2: The Sessions" derives
    "Volume 2 - The Sessions". '/' and '\\' become '-' so an ALBUM tag
    with a slash still derives a reachable folder name. The full-width
    colon ':' (U+FF1A) and ';' are left untouched: the popular library
    uses ':' only in folder names, not in ALBUM tags, so the derived name
    never needs it -- a folder that still carries ':' simply fails the
    match and is flagged.

    Args:
        text: An ALBUM tag value.

    Returns:
        The value, safe to use in a folder name.
    """
    return sanitize_path_component(text)


# This library is served over Samba/SMB (Synology). A character illegal on
# SMB/Windows, typed into a folder name from a Mac client, is written to
# disk by Samba's vfs_catia character mapping as a Unicode Private-Use-Area
# placeholder instead of the literal character -- e.g. the on-disk 'AC/DC'
# folder is actually 'ACDC' (U+F022 standing in for '/'), and a name
# ending in '.' (like 'H.E.R.') is stored with a trailing U+F029 standing
# in for that '.', since a trailing dot isn't legal on Windows/SMB either.
# A trailing space is stored as U+F028 the same way.
# Maps every catia placeholder back to the real character it stands for.
_CATIA_PLACEHOLDERS = {
    '': '"', # U+F020
    '': '*', # U+F021
    '': '/', # U+F022
    '': '<', # U+F023
    '': '>', # U+F024
    '': ':', # U+F025
    '': '?', # U+F026
    '': '\\', # U+F027
    '': ' ', # U+F028
    '': '.', # U+F029
}


def canonical_artist_name(name: str) -> str:
    """
    Fold an Artist folder name and an ARTIST / ALBUMARTIST tag value to one
    form so a folder name can be compared to a tag.

    Two distinct illegal-character workarounds can show up in a folder name
    here, and both are undone before comparing:
      - macOS Finder stores a '/' typed into a folder name as an ASCII ':'
        on the POSIX filesystem (and shows it back as '/'); a folder name
        can never hold a literal '/'. Map ':' -- and '\\', the Windows-safe
        equivalent -- back to '/' so the folder 'AC:DC' matches the tag
        'AC/DC'. A real colon in a popular-library folder name is written
        with the full-width colon ':' (U+FF1A), which is left untouched.
      - Samba's vfs_catia mapping (see _CATIA_PLACEHOLDERS) writes any of
        '"*/<>:?\\|' or a trailing '.' as a Private-Use-Area placeholder
        character instead of the literal character, when a folder name
        carrying one of those is created from a Mac client over SMB. Every
        placeholder is mapped back to its real character here too, so e.g.
        the on-disk 'ACDC' folder matches the tag 'AC/DC'.

    Args:
        name: An Artist folder name or an ARTIST/ALBUMARTIST tag value.

    Returns:
        The name with every workaround character mapped back.
    """
    for placeholder, real_char in _CATIA_PLACEHOLDERS.items():
        name = name.replace(placeholder, real_char)
    return name.replace(':', '/').replace('\\', '/')


def is_compound_album_basename(basename: str) -> bool:
    """
    True when an album folder name carries more than one "[YYYY]" bracket.

    Args:
        basename: An album folder name.

    Returns:
        Whether the name chains two dated releases.
    """
    return len(_ALBUM_YEAR_BRACKET_RE.findall(basename)) > 1


def is_four_digit_year(value: Optional[str]) -> bool:
    """
    True if value, once trimmed, is exactly four digits and nothing else.

    A DATE tag like '1975-03-01' or '19750301' is not a four-digit year
    even though utils.earliest_year could extract one from it -- see
    check_album_naming.

    Args:
        value: A DATE tag value.

    Returns:
        Whether value is a plain four-digit year.
    """
    return bool(value) and bool(DATE_YEAR_RE.fullmatch(value.strip()))


def _path_is_under(path: str, ancestor: str) -> bool:
    """
    True if path is ancestor itself or lies somewhere underneath it.

    Args:
        path: The path to test.
        ancestor: The folder it might sit under.

    Returns:
        Whether path is ancestor or inside it.
    """
    path = os.path.abspath(path)
    ancestor = os.path.abspath(ancestor)
    return path == ancestor or path.startswith(ancestor + os.sep)

################################################################################
### Genre-folder rows (structural, exploded to one row per album)
################################################################################

def _listdir_dirs_nfc(path: str) -> list[str]:
    """
    Sorted, NFC-normalized names of the immediate subdirectories of path.

    Names enumerated off an SMB share come back decomposed (NFD); schema
    keys are NFC. Returns [] if path can't be listed.
    """
    try:
        return sorted(
            normalize_nfc(entry) for entry in filter_excluded_dirs(os.listdir(path))
            if os.path.isdir(os.path.join(path, entry))
        )
    except OSError:
        return []


def _bad_genre_folders_under(
    super_genre_path: str, super_genre: str, schema: LibrarySchema
) -> list[tuple[str, str]]:
    """
    (path, reason) for a Super-Genre's children that aren't an allowed Genre.

    Args:
        super_genre_path: The Super-Genre folder.
        super_genre: Its name.
        schema: The popular schema.

    Returns:
        (path, reason) per disallowed Genre folder.
    """
    allowed = schema.genres.get(super_genre, frozenset())
    results = []
    for genre_folder in _listdir_dirs_nfc(super_genre_path):
        if genre_folder in allowed:
            continue
        results.append((
            os.path.join(super_genre_path, genre_folder),
            f"genre folder '{genre_folder}' is not an allowed genre for '{super_genre}'",
        ))
    return results


def _bad_genre_folders(
    scan_dir: str, root_dir: str, schema: LibrarySchema
) -> list[tuple[str, str]]:
    """
    (path, reason) pairs for every structurally wrong folder visible from
    scan_dir: a top-level folder that isn't one of the ten Super-Genres, or
    a Genre folder that isn't allowed under its (valid) Super-Genre.
    Scoped the same way find_genre_folder_problems always was: full check
    at the library root, narrower one level in, nothing structural to say
    two levels in or deeper.

    Args:
        scan_dir: The directory being checked (--dir).
        root_dir: The library root.
        schema: The popular schema.

    Returns:
        (path, reason) per wrong folder.
    """
    depth = library_scope_depth(scan_dir, root_dir)
    if depth == 0:
        bad = []
        for super_genre in _listdir_dirs_nfc(scan_dir):
            super_genre_path = os.path.join(scan_dir, super_genre)
            if super_genre not in schema.super_genres:
                bad.append((super_genre_path, f"'{super_genre}' is not one of the ten Super-Genre folders"))
                continue
            bad.extend(_bad_genre_folders_under(super_genre_path, super_genre, schema))
        return bad
    if depth == 1:
        super_genre = normalize_nfc(os.path.basename(os.path.abspath(scan_dir)))
        return _bad_genre_folders_under(scan_dir, super_genre, schema)
    return []


def find_genre_folder_problems(
    albums: Sequence[str], scan_dir: str, root_dir: str, schema: LibrarySchema
) -> list[Row]:
    """
    Flag every album whose folder sits under a structurally wrong Super-
    Genre or Genre folder -- one row per album, not one per bad folder,
    since every album underneath is equally affected. There is no
    auto-fix for a folder name that doesn't belong: an album moves out via
    its own regular 'album' row (a genre move), and the bad folder
    disappears on its own, via cleanup_empty_ancestors, once every album
    under it has moved out.

    Args:
        albums: Album folder paths already discovered this run.
        scan_dir: The directory being checked (--dir).
        root_dir: The library root (see resolve_library_root).
        schema: The popular schema (needs super_genres, genres).

    Returns:
        Report row dicts, type 'genre-folder', one per affected album.
    """
    bad_folders = _bad_genre_folders(scan_dir, root_dir, schema)
    if not bad_folders:
        return []
    rows = []
    for album_path in albums:
        for bad_path, reason in bad_folders:
            if _path_is_under(album_path, bad_path):
                rows.append({
                    **_empty_popular_row(),
                    'type': 'genre-folder', 'path': album_path,
                    'status': 'flagged', 'flag_reason': reason,
                })
                break
    return sorted(rows, key=lambda row: row['path'])

################################################################################
### Grouping-folder rows (structural, exploded to one row per album)
################################################################################

def find_disallowed_groupings(albums: Sequence[str], root_dir: str, schema: LibrarySchema) -> list[Row]:
    """
    Flag every album whose Grouping folder (whatever sits between Artist
    and the album) is not in schema.allowed_groupings -- one row per
    album, not one per Grouping folder. An album with no Grouping folder
    at all (sitting directly under Artist) isn't flagged -- that's a
    valid, ungrouped artist.

    There is no automatic target for a disallowed Grouping name -- unlike
    a genre move, whoever reviews the report has to decide and fill in
    new_grouping (or new_path directly) by hand before applying.

    Args:
        albums: Album folder paths (from find_album_folders).
        root_dir: The library root (see resolve_library_root).
        schema: The popular schema (needs allowed_groupings).

    Returns:
        Report row dicts, type 'grouping-folder', one per affected album.
    """
    rows = []
    for album_path in albums:
        # decompose_popular_track_path always strips the path's last segment
        # as a filename, so it needs a path *inside* the album folder, not
        # the album folder itself.
        popular_path = decompose_popular_track_path(os.path.join(album_path, '_'), root_dir)
        if popular_path is None or popular_path.artist is None or not popular_path.grouping:
            continue
        if popular_path.grouping in schema.allowed_groupings:
            continue
        rows.append({
            **_empty_popular_row(),
            'type': 'grouping-folder', 'path': album_path,
            'super_genre': popular_path.super_genre,
            'genre_folder': '/'.join(popular_path.genre_segments),
            'artist': popular_path.artist,
            'grouping': popular_path.grouping,
            'status': 'flagged',
            'flag_reason': f"grouping '{popular_path.grouping}' is not an allowed grouping",
        })
    return sorted(rows, key=lambda row: row['path'])

################################################################################
### Album rows
################################################################################

def collect_album_tracks(
    album_path: str, library_format: LibraryFormat, keep_audio: bool = False
) -> tuple[Optional[str], list[TrackTags], AlbumScan]:
    """
    Walk album_path once, opening every audio file of the library's format
    (FLAC or MP3) directly under it (and under its disc folders).

    keep_audio: a live run passes True so each track record also carries
    the open file ('audio' key: a mutagen FLAC or an MP3Audio) --
    process_album_live then applies its tag edits to that same object
    instead of reopening every file. The dry-run leaves it False.

    Args:
        album_path: Path to the album directory.
        library_format: The copy of the library being standardized.

    Returns:
        (sample_path, track_tags, scan).
            sample_path (str or None): Path of the first audio file found
                (by walk order, sorted by name within each directory);
                None if the album has no audio files of this format.
            scan (tuple): (subfolders, cue_log_by_dir) -- the folder's
                subfolder keep-map and per-dir CUE/LOG listing from the
                same walk, for build_disc_track_input / plan_cue_log.
            track_tags (list): One dict per audio file that could be
                opened, in walk order, each with keys:
                  'genre'        - GENRE value, or '' if missing
                  'artist'       - every ARTIST value, '; '-joined, or ''
                  'album_artist' - every ALBUMARTIST value, '; '-joined, or
                                   '' (read from ALBUMARTIST or ALBUM ARTIST)
                  'date'         - DATE value, or '' if missing
                  'album'        - ALBUM value, or '' if missing
                  'title'        - TITLE value, or '' if missing
                  'discnumber'   - DISCNUMBER value (raw, not trimmed), or ''
                  'tracknumber'  - TRACKNUMBER value (raw, not trimmed), or ''
                  'disc_folder'  - name of the immediate folder the track
                                   sits in, relative to the album folder,
                                   or None when directly in the album folder
                  'file_basename'- the track file's own filename
                  'full_path'    - absolute path to the track file
                  'id3_problem'  - for an MP3 whose tag is not ID3v2.4
                                   or that has an ID3v1 tag, why
                                   (audio_backend.id3_tag_problem); else
                                   None
                A file that fails to open is skipped, not included.
    """
    audio_files, subfolders, cue_log_by_dir = scan_album_tree(album_path, library_format)
    scan = (subfolders, cue_log_by_dir)

    sample_path = None
    track_tags = []
    for dirpath, name in audio_files:
        path = os.path.join(dirpath, name)
        if sample_path is None:
            sample_path = path
        try:
            audio = open_audio(path)
        except Exception:
            continue
        rel = os.path.relpath(dirpath, album_path)
        disc_folder = None if rel == os.curdir else rel.split(os.sep)[0]
        record = {
            'genre': get_tag(audio, 'GENRE') or '',
            'artist': get_all_tag_values(audio, 'ARTIST') or '',
            'album_artist': get_all_tag_values(audio, 'ALBUMARTIST', 'ALBUM ARTIST') or '',
            'date': get_tag(audio, 'DATE') or '',
            'album': get_tag(audio, 'ALBUM') or '',
            'title': get_tag(audio, 'TITLE') or '',
            'discnumber': get_tag(audio, 'DISCNUMBER') or '',
            'tracknumber': get_tag(audio, 'TRACKNUMBER', 'tracknumber') or '',
            'disc_folder': disc_folder,
            'file_basename': name,
            'full_path': path,
            'id3_problem': id3_tag_problem(audio),
        }
        if keep_audio:
            record['audio'] = audio
        track_tags.append(record)
    return sample_path, track_tags, scan


def new_album_path(
    root_dir: str,
    popular_path: PopularPath,
    new_super_genre: str,
    new_genre_folder: str,
    basename: Optional[str] = None,
) -> str:
    """
    Target path for a planned move: same artist and grouping, correct
    Super-Genre/Genre.

    basename overrides popular_path.album_basename when the album is also
    being renamed to its derived ALBUM name (see check_album_naming's
    rename_needed); every other caller leaves it None and keeps today's
    basename-preserving behavior.
    """
    parts = [root_dir, new_super_genre, new_genre_folder, popular_path.artist]
    if popular_path.grouping:
        parts.append(popular_path.grouping)
    parts.append(basename if basename is not None else popular_path.album_basename)
    return os.path.join(*parts)


def check_album_artist(
    popular_path: PopularPath, track_tags: Sequence[TrackTags]
) -> tuple[list[str], bool, set[str], str, str]:
    """
    Check one album's ARTIST / ALBUMARTIST tags against its Artist folder.

    The album's artist is the Artist folder name it sits under
    (popular_path.artist). An album is conformant as exactly one of two
    shapes:

    - single-artist: every track's ARTIST is the folder name and no track
      carries an ALBUMARTIST.
    - compilation: every track carries an ALBUMARTIST equal to the folder
      name.

    Anything else is flagged with one reason, worded to say which report
    column to fill (new_artist for a single-artist fix, new_album_artist
    for a compilation fix) -- and, when the shape check can tell which one
    applies, that same suggestion is returned pre-filled so a row can carry
    it without the reviewer retyping it.

    Leading/trailing whitespace on the folder name or on an ARTIST /
    ALBUMARTIST value is its own defect and is reported in addition to the
    shape check above, even on an album that would otherwise be conformant
    once trimmed.

    Args:
        popular_path: decompose of a track inside the album.
        track_tags: per-track dicts from collect_album_tracks
            (needs 'artist' and 'album_artist').

    Returns:
        (flag_reasons, non_conforming, effective_values,
            suggested_artist, suggested_album_artist).
            non_conforming (bool): True if at least one track's identity
                value (ALBUMARTIST if present, else ARTIST) is not the
                folder name.
            suggested_artist / suggested_album_artist (str): the folder
                name, pre-filled into whichever column the shape check can
                tell resolves the album; '' for both when the mismatch is
                genuinely ambiguous (mixed tracks).
    """
    if popular_path.artist is None or not track_tags:
        return [], False, set(), '', ''
    folder = canonical_artist_name(popular_path.artist)

    total = len(track_tags)
    artists = [canonical_artist_name(track['artist']) for track in track_tags]
    album_artists = [canonical_artist_name(track['album_artist']) for track in track_tags]
    effective_values = {aa or a for a, aa in zip(artists, album_artists)}

    whitespace_reasons = []
    if has_untrimmed_whitespace(folder):
        whitespace_reasons.append("artist folder name has leading/trailing whitespace")
    for label, values in (('ARTIST', artists), ('ALBUMARTIST', album_artists)):
        bad = sum(1 for value in values if has_untrimmed_whitespace(value))
        if bad:
            whitespace_reasons.append(
                f"{label} has leading/trailing whitespace on {bad} of {total} track(s)"
            )

    n_with_aa = sum(1 for aa in album_artists if aa)
    aa_values = sorted({aa for aa in album_artists if aa})
    all_artist_is_folder = all(a == folder for a in artists)
    non_conforming = bool(effective_values - {folder})

    if all_artist_is_folder and n_with_aa == 0:
        return whitespace_reasons, non_conforming, effective_values, '', ''
    if n_with_aa == total and aa_values == [folder]:
        return whitespace_reasons, non_conforming, effective_values, '', ''

    aa_seen = ' | '.join(aa_values) if aa_values else '(none)'
    if all_artist_is_folder:
        reason = (
            f"every track is by '{folder}'; drop the ALBUMARTIST on {n_with_aa} of "
            f"{total} track(s) (seen: {aa_seen}) -- set new_artist='{folder}'"
        )
        suggested_artist, suggested_album_artist = folder, ''
    elif n_with_aa == total:
        reason = (
            f"compilation billed to '{folder}'; ALBUMARTIST reads {aa_seen} -- set "
            f"new_album_artist='{folder}'"
        )
        suggested_artist, suggested_album_artist = '', folder
    else:
        artist_seen = ' | '.join(sorted(a or '(empty)' for a in set(artists)))
        reason = (
            f"tracks don't all resolve to '{folder}' (ARTIST: {artist_seen}; "
            f"ALBUMARTIST on {n_with_aa}/{total}: {aa_seen}) -- set "
            f"new_artist='{folder}' if the album is all by '{folder}', or "
            f"new_album_artist='{folder}' if it's a compilation"
        )
        suggested_artist, suggested_album_artist = '', ''
    return whitespace_reasons + [reason], non_conforming, effective_values, suggested_artist, suggested_album_artist


def check_album_naming(
    popular_path: PopularPath, track_tags: Sequence[TrackTags]
) -> tuple[list[str], Optional[AlbumKey], bool, Optional[str]]:
    """
    Check one album folder against the ALBUM naming rules.

    The album folder is "[DATE] ALBUM", where DATE is the earliest DATE
    tag across the album's tracks (no letter suffix) and ALBUM is the
    single ALBUM tag every track carries, with a colon mapped to " -" (see
    map_album_colons). This function flags:

    - a folder name that is not "[YYYY] Title" at all;
    - a compound folder that chains two dated releases (manual split);
    - a "[YYYYx]" year-letter suffix;
    - tracks that disagree on ALBUM, or lack an ALBUM / DATE tag;
    - a folder year that is not the earliest DATE tag;
    - a folder name that does not equal the derived "[earliest] ALBUM".

    Leading/trailing whitespace on the folder basename or on an ALBUM
    value is its own reason. A DATE value must be exactly a four-digit
    year once trimmed (is_four_digit_year).

    The rules need only the folder's own name and the tags, so they apply
    wherever the album sits, including an album outside the standard
    Super-Genre/Genre/Artist layout (for example in a Processing folder).

    Nothing here is auto-fixed (flag-only layer); the folder is what gets
    flagged, the tags are the source of truth.

    Args:
        popular_path: decompose of a track inside the album.
        track_tags: per-track dicts from collect_album_tracks
            (needs 'album' and 'date').

    Returns:
        (flag_reasons, album_key, rename_needed, album_value).
            album_key (tuple or None): (earliest_date, mapped_album) for
                the cross-album DATE+ALBUM uniqueness check, or None when
                it cannot be derived.
            rename_needed (bool): True when album_key was derived and the
                current folder doesn't already equal the name derived
                from it.
            album_value (str or None): the single resolved ALBUM tag
                value (unmapped), or None when it cannot be resolved --
                the raw material for a TitleCase preview.
    """
    if not track_tags:
        return [], None, False, None

    basename = popular_path.album_basename or ''
    reasons = []
    if has_untrimmed_whitespace(basename):
        reasons.append("album folder name has leading/trailing whitespace")

    match = POPULAR_ALBUM_RE.match(normalize_nfc(basename))
    if not match:
        reasons.append("album folder name is not '[YYYY] Title'")
        return reasons, None, False, None

    folder_year, folder_letter, _folder_title = match.groups()

    if is_compound_album_basename(basename):
        reasons.append(
            "compound album folder (names more than one dated release); "
            "split into one folder per release"
        )
        return reasons, None, False, None

    if folder_letter:
        reasons.append(
            f"year has a letter suffix ('[{folder_year}{folder_letter}]'); "
            f"use '[{folder_year}]'"
        )

    total = len(track_tags)
    album_values = [track['album'] for track in track_tags]
    date_values = [track['date'] for track in track_tags]

    missing_album = sum(1 for value in album_values if not value)
    distinct_album = sorted({value for value in album_values if value})
    album_whitespace = sum(1 for value in album_values if has_untrimmed_whitespace(value))
    if missing_album:
        reasons.append(f"missing ALBUM tag on {missing_album} of {total} tracks")
    if len(distinct_album) > 1:
        reasons.append(f"mixed ALBUM across tracks: {' | '.join(distinct_album)}")
    if album_whitespace:
        reasons.append(f"ALBUM has leading/trailing whitespace on {album_whitespace} of {total} tracks")

    album_value = (
        distinct_album[0]
        if (len(distinct_album) == 1 and not missing_album and not album_whitespace)
        else None
    )

    date_whitespace = sum(1 for value in date_values if has_untrimmed_whitespace(value))
    date_malformed = sum(1 for value in date_values if value and not is_four_digit_year(value))
    if date_whitespace:
        reasons.append(f"DATE has leading/trailing whitespace on {date_whitespace} of {total} tracks")
    if date_malformed:
        reasons.append(f"DATE is not a four-digit year on {date_malformed} of {total} tracks")

    if date_whitespace or date_malformed:
        earliest = None
    else:
        earliest = earliest_year(date_values)
        if earliest is None:
            reasons.append("no DATE tag on any track")
        elif earliest != folder_year:
            reasons.append(
                f"folder year {folder_year} is not the earliest DATE tag ({earliest})"
            )

    if album_value is None or earliest is None:
        return reasons, None, False, album_value

    mapped_album = map_album_colons(album_value)
    expected = f"[{earliest}] {mapped_album}"
    album_key = (earliest, normalize_nfc(mapped_album))
    basename_matches = normalize_nfc(basename) == normalize_nfc(expected)
    if not basename_matches:
        # If the only difference is leading/trailing whitespace on the
        # folder's own name, that's already reported above -- don't also
        # show two near-identical quoted strings for the same defect.
        if normalize_nfc(basename.strip()) != normalize_nfc(expected):
            reasons.append(f"folder name does not match the ALBUM tag; expected '{expected}'")

    return reasons, album_key, not basename_matches, album_value


def single_album_value(track_tags: Sequence[TrackTags]) -> Optional[str]:
    """
    The album's one ALBUM tag value, or None when it cannot be used as a
    folder/file name: exactly one distinct non-empty value across every
    track, with no leading/trailing whitespace.
    """
    values = [track.get('album') or '' for track in track_tags]
    if not values or any(not value for value in values):
        return None
    distinct = {value for value in values}
    if len(distinct) != 1:
        return None
    only = next(iter(distinct))
    return None if has_untrimmed_whitespace(only) else only


def check_cue_log(
    album_path: str,
    track_tags: Sequence[TrackTags],
    disc_labels: dict[str, str],
    cue_log_by_dir: Optional[dict[str, tuple[list[str], list[str]]]] = None,
) -> list[str]:
    """
    CUE/LOG rename reasons for one album's dry-run row (cue_log.plan_cue_log).

    Popular passes flag_unresolved_title=False -- a missing or mixed ALBUM
    tag is already flagged by check_album_naming, so the only CUE/LOG
    reason worth adding here is a folder that holds more than one .cue (or
    more than one .log), which needs a human whatever the tag says.

    Returns:
        '<filename>: <reason>' strings (empty when nothing to flag).
    """
    result = plan_cue_log(
        album_path, single_album_value(track_tags), disc_labels,
        flag_unresolved_title=False, cue_log_by_dir=cue_log_by_dir,
    )
    return result.flag_reasons


def classify_album(
    root_dir: str,
    popular_path: PopularPath,
    genre_values: Sequence[str],
    schema: LibrarySchema,
    artist_reasons: Optional[list[str]] = None,
    suggested_artist: str = '',
    suggested_album_artist: str = '',
    album_reasons: Optional[list[str]] = None,
    album_artist: str = '',
    album_tag: str = '',
    date_tag: str = '',
    album_value: Optional[str] = None,
    earliest: str = '',
    rename_needed: bool = False,
    disc_reasons: Optional[list[str]] = None,
    cue_reasons: Optional[list[str]] = None,
    discnumber_observed: str = '',
    tracknumber_observed: str = '',
) -> Row:
    """
    Classify one album for the popular report.

    Args:
        root_dir: The library root.
        popular_path: decompose_popular_track_path(album_path, root_dir).
        genre_values: GENRE tag value (or '') per track in the album.
        schema: The popular schema.
        artist_reasons: ARTIST/ALBUMARTIST rule violations from
            check_album_artist, merged after the GENRE reasons.
        suggested_artist / suggested_album_artist (str): from
            check_album_artist -- pre-filled into new_artist/
            new_album_artist whenever the shape check can tell which one
            resolves the album, regardless of overall row status, so a
            reviewer has it whether or not something else about the album
            is also flagged.
        album_reasons: ALBUM folder/tag rule violations from
            check_album_naming, merged after the artist reasons. Left out
            of flag_reasons when rename_needed is True (every entry is a
            symptom of the one fixable fact the rename resolves).
        album_artist: the '; '-joined distinct identity values the
            album's tracks carry, recorded in the 'album_artist' column.
        album_tag: the '; '-joined distinct ALBUM tag values.
        date_tag: the '; '-joined distinct DATE tag values.
        album_value: the single resolved ALBUM tag value
            (from check_album_naming), for the new_album TitleCase preview.
        earliest: the derived earliest DATE, for the new_date preview.
        rename_needed: from check_album_naming -- forces the row to
            'planned' (even when Super-Genre/Genre are already correct)
            with new_path built from the derived album name. For an album
            outside an artist folder whose only flag is that, the row stays
            'flagged' but still carries new_path (the rename in place).
        disc_reasons: DISCNUMBER / TRACKNUMBER rule violations from
            analyze_disc_track, merged after the album reasons. Flag-only.
        cue_reasons: CUE/LOG rename problems from check_cue_log.
            Flag-only.
        discnumber_observed / tracknumber_observed (str): '; '-joined
            distinct raw values, recorded for reference.

    Returns:
        Report row (POPULAR_FIELDNAMES), type 'album'.
    """
    flag_reasons = []
    missing = sum(1 for value in genre_values if not value)
    if missing:
        flag_reasons.append(f"missing GENRE tag on {missing} of {len(genre_values)} tracks")

    distinct = sorted({value for value in genre_values if value})
    if len(distinct) > 1:
        flag_reasons.append(f"mixed GENRE across tracks: {' | '.join(distinct)}")

    single_genre = distinct[0] if len(distinct) == 1 else None
    if single_genre is not None and single_genre not in schema.allowed_genres:
        flag_reasons.append(f"GENRE tag '{single_genre}' is not an allowed genre")

    if popular_path.artist is None:
        flag_reasons.append(NOT_IN_ARTIST_FOLDER_REASON)

    flag_reasons.extend(artist_reasons or [])
    if not rename_needed:
        flag_reasons.extend(album_reasons or [])
    flag_reasons.extend(disc_reasons or [])
    flag_reasons.extend(cue_reasons or [])

    genre_folder = '/'.join(popular_path.genre_segments)
    new_genre_tag = titlecase_or_leave(single_genre, schema.allowed_genres) if single_genre else ''
    new_album_preview = titlecase_value(album_value) if album_value else ''

    row = {
        **_empty_popular_row(),
        'type': 'album', 'path': popular_path.album_path,
        'super_genre': popular_path.super_genre, 'genre_folder': genre_folder,
        'genre_tag': ' | '.join(distinct) if len(distinct) > 1 else (single_genre or ''),
        'album': album_tag, 'date': date_tag,
        'discnumber': discnumber_observed, 'tracknumber': tracknumber_observed,
        'artist': popular_path.artist or '', 'album_artist': album_artist,
        'grouping': popular_path.grouping or '',
        'new_genre_tag': new_genre_tag, 'new_date': earliest or '',
        'new_album': new_album_preview,
        'new_artist': suggested_artist, 'new_album_artist': suggested_album_artist,
    }

    rename_basename = f"[{earliest}] {map_album_colons(album_value)}" if rename_needed else None
    if flag_reasons:
        row['status'] = 'flagged'
        row['flag_reason'] = '; '.join(flag_reasons)
        # An album outside the standard layout cannot be filed, but its own
        # folder can still be renamed in place to match its tags. The row
        # stays flagged (a live run applies this rename; a reviewer can
        # approve it by setting the status to planned).
        if rename_basename is not None and flag_reasons == [NOT_IN_ARTIST_FOLDER_REASON]:
            row['new_path'] = os.path.join(os.path.dirname(popular_path.album_path), rename_basename)
        return row

    new_super_genre = schema.genre_to_super_genre[single_genre]
    filed_correctly = (
        popular_path.super_genre == new_super_genre
        and genre_folder == single_genre
    )
    status = 'planned' if (not filed_correctly or rename_needed) else 'skipped'
    row['status'] = status
    row['new_super_genre'] = new_super_genre
    row['new_genre_folder'] = single_genre
    row['new_path'] = (
        new_album_path(root_dir, popular_path, new_super_genre, single_genre, basename=rename_basename)
        if status == 'planned' else ''
    )
    return row

################################################################################
### Artist-folder rows (one per album whose own identity disagrees)
################################################################################

def artist_folder_row(
    popular_path: PopularPath,
    root_dir: str,
    suggested_artist: str,
    suggested_album_artist: str,
    flag_reason: str,
) -> Row:
    """
    One type='artist-folder' row for an album whose identity disagrees
    with its Artist folder. Carries the same suggested new_artist/
    new_album_artist check_album_artist already worked out, so it applies
    exactly like a regular 'album' row.

    Args:
        popular_path: decompose of a track inside the album.
        root_dir: The library root.
        suggested_artist: Pre-filled new_artist.
        suggested_album_artist: Pre-filled new_album_artist.
        flag_reason: Why the row is flagged.

    Returns:
        The report row.
    """
    return {
        **_empty_popular_row(),
        'type': 'artist-folder', 'path': popular_path.album_path,
        'super_genre': popular_path.super_genre,
        'genre_folder': '/'.join(popular_path.genre_segments),
        'artist': popular_path.artist or '',
        'grouping': popular_path.grouping or '',
        'status': 'flagged', 'flag_reason': flag_reason,
        'new_artist': suggested_artist, 'new_album_artist': suggested_album_artist,
    }

################################################################################
### Album-collision rows (DATE + ALBUM must be unique per artist)
################################################################################

def record_album_key(
    key_records: dict[str, dict[AlbumKey, list[dict[str, str]]]],
    artist_identity: Optional[str],
    popular_path: PopularPath,
    album_key: Optional[AlbumKey],
) -> None:
    """
    Fold one album's derived (DATE, ALBUM) key into key_records, keyed by
    the album's artist identity. Called once per album from
    build_popular_report's single walk.

    Skips albums with no clean single identity or no derivable album_key.

    Args:
        key_records: artist identity -> {album_key -> [entry dict]}.
        artist_identity: the album's single identity value.
        popular_path: decompose of a track inside the album.
        album_key: (earliest_date, mapped_album).
    """
    if artist_identity is None or album_key is None or popular_path.artist is None:
        return
    by_key = key_records.setdefault(artist_identity, {})
    by_key.setdefault(album_key, []).append({
        'album_path': popular_path.album_path,
        'super_genre': popular_path.super_genre,
        'genre_folder': '/'.join(popular_path.genre_segments),
    })


def find_album_name_collisions(
    key_records: dict[str, dict[AlbumKey, list[dict[str, str]]]],
) -> list[Row]:
    """
    Flag every (artist identity, derived "[YYYY] Title") that more than one
    album folder resolves to -- one row per colliding album, each naming
    the specific other album(s) it collides with, so it can be resolved by
    filling in new_path (or new_artist/new_album_artist, if the identity
    itself was the actual problem) on its own row, the same as any other
    album row.

    Args:
        key_records: from record_album_key.

    Returns:
        type 'album-collision' report rows, one per colliding album,
            sorted by path.
    """
    rows = []
    for artist_identity in sorted(key_records):
        for (year, title), entries in key_records[artist_identity].items():
            distinct_paths = sorted({entry['album_path'] for entry in entries})
            if len(distinct_paths) < 2:
                continue
            by_path = {entry['album_path']: entry for entry in entries}
            for path in distinct_paths:
                entry = by_path[path]
                others = [p for p in distinct_paths if p != path]
                rows.append({
                    **_empty_popular_row(),
                    'type': 'album-collision', 'path': path,
                    'super_genre': entry['super_genre'], 'genre_folder': entry['genre_folder'],
                    'album': f"[{year}] {title}", 'artist': artist_identity,
                    'status': 'flagged',
                    'flag_reason': (
                        f"artist '{artist_identity}': also resolves to '[{year}] {title}' at "
                        f"{'; '.join(others)}"
                    ),
                })
    return sorted(rows, key=lambda row: row['path'])

################################################################################
### Report
################################################################################

def classify_album_from_tags(
    album_path: str,
    popular_path: PopularPath,
    track_tags: list[TrackTags],
    scan: AlbumScan,
    root_dir: str,
    schema: LibrarySchema,
) -> dict[str, Any]:
    """
    Classify one album from an in-memory list of track tag dicts (no audio
    file is opened here). Returns the same bundle _analyze_one_album_for_report
    returns.

    The dry-run passes the tags as read from disk; a live run passes the
    tags after its own tag edits are staged, so every decision here (the
    naming-only rename, the artist-folder row) is made against what the
    album will be once those edits are saved.

    Args:
        album_path: The album folder.
        popular_path: decompose of a track inside the album.
        track_tags: One tag dict per track.
        scan: The album's (subfolders, cue_log_by_dir) from scan_album_tree.
        root_dir: The library root.
        schema: The popular schema.

    Returns:
        A bundle with keys 'row', 'extra_rows', 'needs_padding',
        'track_tags', and 'album_key'.
    """
    subfolders, cue_log_by_dir = scan
    genre_values = [track['genre'] for track in track_tags]
    artist_reasons, non_conforming, effective_values, suggested_artist, suggested_album_artist = \
        check_album_artist(popular_path, track_tags)
    album_artist = '; '.join(sorted(value for value in effective_values if value))

    album_reasons, album_key, rename_needed, album_value = check_album_naming(popular_path, track_tags)
    album_tag = '; '.join(sorted({t['album'] for t in track_tags if t['album']}))
    date_tag = '; '.join(sorted({t['date'] for t in track_tags if t['date']}))
    earliest = album_key[0] if album_key else ''

    disc_result = analyze_disc_track(
        build_disc_track_input(album_path, track_tags, subfolders=subfolders)
    )
    cue_reasons = check_cue_log(
        album_path, track_tags, disc_result.disc_labels, cue_log_by_dir=cue_log_by_dir
    )
    discnumber_observed = '; '.join(sorted({t['discnumber'] for t in track_tags if t['discnumber']}))
    tracknumber_observed = '; '.join(sorted({t['tracknumber'] for t in track_tags if t['tracknumber']}))

    row = classify_album(
        root_dir, popular_path, genre_values, schema,
        artist_reasons=artist_reasons, suggested_artist=suggested_artist,
        suggested_album_artist=suggested_album_artist,
        album_reasons=album_reasons,
        album_artist=album_artist, album_tag=album_tag, date_tag=date_tag,
        album_value=album_value, earliest=earliest, rename_needed=rename_needed,
        disc_reasons=disc_result.flag_reasons, cue_reasons=cue_reasons,
        discnumber_observed=discnumber_observed, tracknumber_observed=tracknumber_observed,
    )

    extra_rows = []
    if non_conforming:
        folder = canonical_artist_name(popular_path.artist) if popular_path.artist else ''
        seen = ' | '.join(sorted(value or '(empty)' for value in effective_values))
        extra_rows.append(artist_folder_row(
            popular_path, root_dir, suggested_artist, suggested_album_artist,
            f"artist folder '{folder}': this album does not resolve to '{folder}' (seen: {seen})",
        ))

    artist_identity = next(iter(effective_values)) if len(effective_values) == 1 else None
    return {
        'row': row,
        'extra_rows': extra_rows,
        'needs_padding': disc_result.needs_padding,
        'track_tags': track_tags,
        'album_key': (artist_identity, popular_path, album_key),
    }


def _analyze_one_album_for_report(
    album_path: str, root_dir: str, schema: LibrarySchema, library_format: LibraryFormat
) -> Optional[dict[str, Any]]:
    """
    Per-album analysis for the popular --dry-run report. Returns a bundle
    dict, or None when the album has no readable audio file or cannot be
    decomposed. Never raises -- safe to run on a thread pool.

    Args:
        album_path: The album folder.
        root_dir: The library root.
        schema: The popular schema.
        library_format: The copy of the library being standardized.

    Returns:
        The bundle classify_album_from_tags returns, or None.
    """
    sample_path, track_tags, scan = collect_album_tracks(album_path, library_format)
    if sample_path is None:
        return None
    popular_path = decompose_popular_track_path(sample_path, root_dir)
    if popular_path is None:
        return None
    return classify_album_from_tags(album_path, popular_path, track_tags, scan, root_dir, schema)


def build_popular_report(
    scan_dir: str,
    root_dir: str,
    schema: LibrarySchema,
    library_format: LibraryFormat,
    albums: Optional[list[str]] = None,
    jobs: int = 1,
) -> tuple[list[Row], dict[str, set[str]]]:
    """
    Build the full popular dry-run report: one row per album (GENRE +
    ARTIST/ALBUMARTIST + ALBUM-naming checks), a genre-folder row per
    album under a structurally wrong Super-Genre/Genre folder, a
    grouping-folder row per album under a disallowed Grouping folder, an
    artist-folder row per album whose own identity disagrees with its
    Artist folder, and an album-collision row per album that collides with
    another on (artist identity, "[YYYY] Title").

    scan_dir is only where the check looks (so pointing --dir at a
    subfolder scopes it to that subtree); every path in the report is
    still resolved relative to root_dir, the true library root.

    Albums whose only problem a live run fixes on its own are counted in
    the log, not written: unpadded track numbers, track files whose name
    does not match the TITLE tag, and MP3s whose tag is not
    ID3v2.4 or that have an ID3v1 tag.

    Args:
        scan_dir: The directory being checked (--dir).
        root_dir: The library root (see resolve_library_root).
        schema: The popular schema.
        library_format: The copy of the library being standardized.
        albums: Pre-resolved album folder paths to check, skipping the
            walk over scan_dir (e.g. from a --scope-file).
        jobs: Worker threads.

    Returns:
        (rows, uniques) -- report row dicts, and the bulk-retag
        distinct-value sets (see retag.empty_unique_sets).
    """
    if albums is None:
        albums = find_album_folders(scan_dir, library_format.audio_extension)
    logger.info(f"Found {len(albums)} album(s); reading their tags...")

    results = map_albums(
        albums, lambda album: _analyze_one_album_for_report(album, root_dir, schema, library_format),
        jobs=jobs, desc="Checking albums", milestone_every=ALBUM_MILESTONE_INTERVAL,
        milestone_logger=logger,
    )

    rows = []
    key_records = {}
    uniques = retag.empty_unique_sets(POPULAR_RETAG_KINDS)
    padding_count = 0
    misnamed_album_count = 0
    misnamed_track_count = 0
    id3_album_count = 0
    id3_track_count = 0
    cut_name_count = 0
    for bundle in results:
        if bundle is None:
            continue
        rows.append(bundle['row'])
        rows.extend(bundle['extra_rows'])
        if bundle['needs_padding']:
            padding_count += 1
        misnamed_tracks = sum(
            1 for track in bundle['track_tags']
            if track['title'] and not track_file_name_matches_title(track['file_basename'], track['title'])
        )
        if misnamed_tracks:
            misnamed_album_count += 1
            misnamed_track_count += misnamed_tracks
        id3_tracks = sum(1 for track in bundle['track_tags'] if track.get('id3_problem'))
        if id3_tracks:
            id3_album_count += 1
            id3_track_count += id3_tracks
        for track in bundle['track_tags']:
            retag.add_track_to_uniques(track, uniques, POPULAR_RETAG_KINDS)
            if track['title'] and shortened_track_file_name(track['file_basename'], track['title']):
                cut_name_count += 1
        artist_identity, key_popular_path, album_key = bundle['album_key']
        record_album_key(key_records, artist_identity, key_popular_path, album_key)

    if padding_count:
        logger.info(
            f"{padding_count} album(s) have unpadded track numbers -- not written to "
            f"the report (a live run pads them; other problems, if any, still are)."
        )
    if misnamed_album_count:
        logger.info(
            f"{misnamed_album_count} album(s) have {misnamed_track_count} track file(s) whose "
            f"name does not match the TITLE tag -- not written to the report (a live run "
            f"renames them)."
        )
    if cut_name_count:
        logger.info(
            f"{cut_name_count} track file name(s) have a title too long for a file name -- "
            f"not written to the report (a live run cuts them)."
        )
    if id3_album_count:
        logger.info(
            f"{id3_album_count} album(s) have {id3_track_count} MP3(s) whose tag is not "
            f"ID3v2.4, or that have an ID3v1 tag -- not written to the report (a live "
            f"run rewrites them as ID3v2.4)."
        )

    rows.extend(find_genre_folder_problems(albums, scan_dir, root_dir, schema))
    rows.extend(find_disallowed_groupings(albums, root_dir, schema))
    rows.extend(find_album_name_collisions(key_records))
    return rows, uniques


################################################################################
### Apply
################################################################################


def cleanup_empty_ancestors(start_dir: str, root_dir: str) -> None:
    """
    Walk upward from start_dir, removing a folder that is empty (a lone
    .DS_Store counts as empty: delete the file, then the directory; Synology's
    @eaDir folders are deleted along with it), until
    hitting a non-empty folder, root_dir itself, or a Super-Genre-level
    folder (library_scope_depth <= 1) -- a Super-Genre folder is never
    removed, even when empty.

    Called after every album move (genre move, naming-only rename, or a
    move out of a disallowed Grouping folder), so a structural flagged
    folder disappears on its own once every album under it has moved out --
    including a Grouping folder, once the last album that was in it has
    moved elsewhere.

    Args:
        start_dir: Folder to start checking from.
        root_dir: The library root (see resolve_library_root).
    """
    current = os.path.abspath(start_dir)
    root_dir = os.path.abspath(root_dir)
    while True:
        if not os.path.isdir(current) or current == root_dir:
            return
        if library_scope_depth(current, root_dir) <= 1:
            return
        try:
            entries = filter_excluded_dirs(os.listdir(current))
        except OSError:
            return
        if [e for e in entries if e != DS_STORE]:
            return
        if DS_STORE in entries:
            try:
                os.remove(os.path.join(current, DS_STORE))
            except OSError:
                return
        parent = os.path.dirname(current)
        try:
            for name in os.listdir(current):
                if name in EXCLUDED_DIR_NAMES:
                    shutil.rmtree(os.path.join(current, name))
            os.rmdir(current)
        except OSError:
            return
        current = parent


def apply_genre_move(row: dict[str, str], root_dir: str) -> list[str]:
    """
    Apply one planned row carrying new_path: move row['path'] to
    row['new_path'], creating the destination's parent chain, then clean
    up any folder left empty behind it (see cleanup_empty_ancestors) --
    including a disallowed Grouping folder, once its last album has moved
    out.

    A destination that already exists is refused unless it is the same
    filesystem object as the source (a case-only difference on a
    case-insensitive share), in which case the move goes through
    utils.rename_case_only instead.

    Args:
        row: A planned row (needs path, new_path).
        root_dir: The library root, passed through to
            cleanup_empty_ancestors as its Super-Genre boundary.

    Returns:
        Error messages (empty on full success).
    """
    # real_path: a path from a report CSV, or built from tag text, is NFC; the
    # mount may list the entry as NFD (macOS over SMB). Resolve both ends
    # before testing them, so a source is found and a collision is seen.
    src = real_path(row['path']) or row['path']
    dest = row.get('new_path') or ''
    if not dest:
        return [f"{src}: no new_path to apply"]
    if not os.path.isdir(src):
        return [f"missing source: {src}"]
    if os.path.abspath(src) == os.path.abspath(dest):
        return []

    existing_dest = real_path(dest)
    if existing_dest is not None:
        if not same_fs_object(src, existing_dest):
            return [f"destination already exists: {dest}"]
        errors = rename_case_only(src, dest)
    else:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        try:
            os.rename(src, dest)
        except OSError as e:
            return [f"{src} -> {dest}: {e}"]
        errors = []

    if not errors:
        cleanup_empty_ancestors(os.path.dirname(src), root_dir)
    return errors


def apply_grouping_rename(row: dict[str, str], root_dir: str, schema: LibrarySchema) -> list[str]:
    """
    Apply one planned 'grouping-folder' row: move this one album (row['path'])
    out from under its disallowed Grouping folder into new_grouping (or
    new_path directly, if that's filled instead). Every album under the
    same disallowed folder gets its own row and its own move -- once the
    last one has moved out, apply_genre_move's cleanup_empty_ancestors call
    removes the now-empty Grouping folder on its own.

    Args:
        row: A planned type='grouping-folder' row (needs path,
            super_genre, genre_folder, artist, and new_grouping and/or
            new_path).
        root_dir: The library root.
        schema: The popular schema, to reject a
            new_grouping that isn't on the allowed list.

    Returns:
        Error messages (empty on full success).
    """
    new_grouping = (row.get('new_grouping') or '').strip()
    new_path = (row.get('new_path') or '').strip()
    if not new_path:
        if not new_grouping:
            return [f"{row['path']}: no new_grouping or new_path to apply"]
        if new_grouping not in schema.allowed_groupings:
            return [f"{row['path']}: new_grouping '{new_grouping}' is not an allowed grouping"]
        artist_path = os.path.join(root_dir, row['super_genre'], row['genre_folder'], row['artist'])
        new_path = os.path.join(artist_path, new_grouping, os.path.basename(row['path']))
    return apply_genre_move({'path': row['path'], 'new_path': new_path}, root_dir)


def apply_artist_retag(row: dict[str, str], root_dir: str, library_format: LibraryFormat) -> list[str]:
    """
    Apply one planned row that carries new_artist or new_album_artist:
    rewrite ARTIST / ALBUMARTIST on every audio file of the library's
    format (FLAC or MP3) under row['path'] in place
    (including Disc N folders). Never moves or renames anything; a tag
    edit does not change the audio checksum, so catalog rows survive.

    - new_artist set -> single-artist fix: set ARTIST to new_artist on
      every track (a ';'-joined value becomes multiple ARTIST values) and
      remove any ALBUMARTIST / ALBUM ARTIST tag.
    - new_album_artist set -> compilation fix: set ALBUMARTIST to
      new_album_artist on every track; leave ARTIST alone.
    - both set, or neither -> error, nothing written.

    Args:
        row: A planned row with new_artist or new_album_artist
            (and no new_path).
        root_dir: Unused; kept for signature parity with
            apply_genre_move.
        library_format: The copy of the library being standardized.

    Returns:
        Error messages (empty on full success).
    """
    src = real_path(row['path']) or row['path']
    new_artist = (row.get('new_artist') or '').strip()
    new_album_artist = (row.get('new_album_artist') or '').strip()

    if new_artist and new_album_artist:
        return [f"{src}: fill only one of new_artist / new_album_artist, not both"]
    if not new_artist and not new_album_artist:
        return [f"{src}: no new_artist or new_album_artist to apply"]
    if not os.path.isdir(src):
        return [f"missing source: {src}"]

    if new_artist:
        artist_values = [normalize_nfc(trim_whitespace(part)) for part in new_artist.split(';') if part.strip()]
    else:
        album_artist_value = normalize_nfc(new_album_artist)

    audio_paths = []
    for dirpath, dirnames, filenames in os.walk(src):
        prune_excluded_dirs(dirnames)
        for name in filenames:
            if name.lower().endswith(library_format.audio_extension):
                audio_paths.append(os.path.join(dirpath, name))
    audio_paths.sort()
    errors = []
    changed = 0
    for index, path in enumerate(tqdm(audio_paths, desc="Retagging artist", unit="file"), start=1):
        try:
            audio = open_audio(path)
        except Exception as e:
            errors.append(f"{path}: failed to open ({e})")
            continue
        if audio.tags is None:
            audio.add_tags()
        lower_map = {key.lower(): key for key in audio.tags.keys()}
        artist_key = lower_map.get('artist')
        current_artist = list(audio.tags[artist_key]) if artist_key else []
        aa_keys = [lower_map[name] for name in ('albumartist', 'album artist') if name in lower_map]

        if new_artist:
            artist_ok = current_artist == artist_values
            aa_ok = not aa_keys
        else:
            artist_ok = True  # ARTIST left alone
            aa_ok = len(aa_keys) == 1 and list(audio.tags[aa_keys[0]]) == [album_artist_value]
        if artist_ok and aa_ok:
            continue

        try:
            if new_artist:
                if artist_key:
                    del audio[artist_key]
                audio['ARTIST'] = artist_values
                for key in aa_keys:
                    del audio[key]
            else:
                for key in aa_keys:
                    del audio[key]
                audio['ALBUMARTIST'] = [album_artist_value]
            audio.save()
            changed += 1
        except Exception as e:
            errors.append(f"{path}: failed to write ({e})")
        if index % ALBUM_MILESTONE_INTERVAL == 0:
            logger.info(
                f"Retagged {index} of {len(audio_paths)} file(s) under {src} "
                f"({changed} changed, {len(errors)} error(s))..."
            )
    return errors


# The flag reason for an album that sits outside the Super-Genre/Genre/Artist
# layout. classify_album and run_live both test for it by exact text.
NOT_IN_ARTIST_FOLDER_REASON = "album is not inside an artist folder"

# A track file name that leads with its number: "07 - Title.flac".
_NUMBERED_FILE_RE = re.compile(r'^(\d+) - ')


def track_file_name_matches_title(file_name: str, title: str) -> bool:
    """
    Check a track file's name against its TITLE tag, ignoring the number.

    The name must be "<digits> - <title>.<ext>", where <title> is the
    TITLE tag as a live run will leave it (trimmed and TitleCased), made
    safe for a file name (utils.build_safe_filename). The number is left
    out of the comparison: padding it is a separate fix that a live run
    also makes.

    Args:
        file_name: The track file's own name (no folder).
        title: The TITLE tag value, as read.

    Returns:
        True if the name matches. False if it does not, or if it does not
        start with a number.
    """
    match = _NUMBERED_FILE_RE.match(file_name)
    if not match:
        return False
    expected = build_safe_filename(
        match.group(1), titlecase_value(title.strip()), os.path.splitext(file_name)[1],
    )
    return filenames_match(file_name, expected)


def shortened_track_file_name(file_name: str, title: str) -> Optional[str]:
    """
    Find the new name for a track file whose title is too long for a file name.

    The popular live run builds the name from the TitleCased TITLE tag (see
    utils.shortened_track_file_name, which does the cut).

    Args:
        file_name: The track file's own name (no folder).
        title: The TITLE tag value, as read.

    Returns:
        The shortened name the live run will give the file, or None when the
        title fits, the name is already correct, or the name has no leading number.
    """
    return utils_shortened_track_file_name(file_name, titlecase_value(title.strip()))


def rename_track_to_tags(path: str, number: str, title: str) -> Optional[str]:
    """
    Rename a track file to "<number> - <title>.<ext>", built from its
    (already padded) TRACKNUMBER and its TITLE tag. The extension stays as
    it is. The title is made safe for a file name by utils.build_safe_filename
    (illegal characters become '_', and a name too long for the file system
    is shortened; the tag itself is never changed).

    Args:
        path: Current path to the track file.
        number: Zero-padded track number to use as the prefix.
        title: The track's TITLE tag value.

    Returns:
        An error message, or None on success / nothing to do.
    """
    directory, name = os.path.split(path)
    extension = os.path.splitext(name)[1]
    new_name = build_safe_filename(number, title, extension)
    if (new_name != build_safe_filename(number, title, extension, max_bytes=10 ** 9)
            and not filenames_match(name, new_name)):
        logger.info(f"Cut a track file name to {MAX_TRACK_NAME_BYTES} bytes: {path} -> {new_name}")
    errors = rename_within(directory, name, new_name, is_file=True)
    return '; '.join(errors) if errors else None


def _stage_titlecase(audio: AudioFile, schema: LibrarySchema) -> bool:
    """
    Stage TitleCase on an open FLAC's or MP3's GENRE/ARTIST/ALBUMARTIST/ALBUM/TITLE
    tags, in place, without saving:
      - GENRE uses titlecase_or_leave against schema.allowed_genres (an
        already-valid value is never touched).
      - ARTIST/ALBUMARTIST are treated as a semicolon-delimited list:
        TitleCased per name (except a name in schema.titlecase_exceptions
        ['artist'], left untouched -- see config/library-schema.yml) and
        sorted alphabetically (no "Last, First" reordering -- that stays
        manual, via the bulk-retag CSV), then written back as one joined
        string -- a tag with more than one raw value collapses to a single
        comment here even if collapse_multivalue_tags hasn't already run.
      - ALBUM/TITLE are TitleCased as a single string.

    Returns:
        True if any tag value was changed.
    """
    if audio.tags is None:
        return False
    changed = False
    lower_map = {key.lower(): key for key in audio.tags.keys()}

    genre_key = lower_map.get('genre')
    if genre_key:
        values = list(audio.tags[genre_key])
        new_values = [titlecase_or_leave(v, schema.allowed_genres) for v in values]
        if new_values != values:
            audio[genre_key] = new_values
            changed = True

    for label in ('album', 'title'):
        key = lower_map.get(label)
        if not key:
            continue
        values = list(audio.tags[key])
        new_values = [titlecase_value(v) for v in values]
        if new_values != values:
            audio[key] = new_values
            changed = True

    artist_exceptions = schema.titlecase_exceptions.get('artist', frozenset())
    for label in ('artist', 'albumartist', 'album artist'):
        key = lower_map.get(label)
        if not key:
            continue
        values = list(audio.tags[key])
        joined = '; '.join(values)
        sorted_joined = split_and_alphabetize(joined, exceptions=artist_exceptions)
        if sorted_joined != joined:
            audio[key] = sorted_joined
            changed = True

    return changed


def process_album_live(
    album_path: str, root_dir: str, schema: LibrarySchema, library_format: LibraryFormat
) -> Optional[dict[str, Any]]:
    """
    Read one album once, then in a single open+save per audio file apply
    the whitespace trim (every string tag), TitleCase, ARTIST/ALBUMARTIST
    sorting, the disc/track tag edits, and, for an MP3, the rewrite of a
    tag that is not ID3v2.4 together, then the folder-level
    renames (CUE/LOG, subfolder deletions, disc folders). The naming-only
    album rename is still decided by a fresh build_popular_report re-read
    afterward. Never raises.

    Args:
        album_path: The album folder.
        root_dir: The library root.
        schema: The popular schema.
        library_format: The copy of the library being standardized.

    Returns:
        {'errors', 'folder_path', 'non_conforming', 'counts'}
            -- folder_path is the album's Artist folder (for the
            Artist-folder-whitespace rename the caller does), or None when
            the album has no artist folder / no readable audio file.
    """
    sample_path, track_tags, scan = collect_album_tracks(album_path, library_format, keep_audio=True)
    if sample_path is None:
        return None
    popular_path = decompose_popular_track_path(sample_path, root_dir)
    if popular_path is None:
        return None
    subfolders, cue_log_by_dir = scan

    disc_result = analyze_disc_track(
        build_disc_track_input(album_path, track_tags, subfolders=subfolders)
    )
    plan = disc_result.plan

    errors = []
    counts = Counter()
    errors.extend(_apply_album_tag_edits(track_tags, plan, tier1_only=plan.blocked, schema=schema))
    counts['id3_rewritten'] += sum(1 for track in track_tags if track.get('id3_problem'))

    # Refresh the in-memory tags from the (now possibly edited) open audio
    # handles, so every decision below reflects what will actually be on
    # disk once this pass saves, not what was there before it started.
    for track in track_tags:
        audio = track.get('audio')
        if audio is None:
            continue
        track['artist'] = get_all_tag_values(audio, 'ARTIST') or ''
        track['album_artist'] = get_all_tag_values(audio, 'ALBUMARTIST', 'ALBUM ARTIST') or ''
        track['album'] = get_tag(audio, 'ALBUM') or ''
        track['genre'] = get_tag(audio, 'GENRE') or ''

    _artist_reasons, non_conforming, _effective, _sa, _saa = check_album_artist(popular_path, track_tags)

    # A blocked album's disc folders still get their own safe rename below
    # (padding / trailing-text fixes -- never the ambiguous "combined
    # disc" case), so the CUE name should use each folder's *post-rename*
    # name, not its current one.
    rename_map = dict(plan.disc_folder_renames)
    cue_labels = (
        {name: rename_map.get(name, name) for name in disc_result.disc_labels}
        if plan.blocked else disc_result.disc_labels
    )
    cue_result = plan_cue_log(
        album_path, single_album_value(track_tags), cue_labels,
        flag_unresolved_title=False, cue_log_by_dir=cue_log_by_dir,
    )

    if cue_result.renames:
        errors.extend(apply_cue_log(cue_result.renames))
        counts['cue_renamed'] += len(cue_result.renames)
    counts['cue_flagged'] += len(cue_result.flags)

    # Delete first: a disc folder with no audio must not occupy a name that
    # the renumbering renames need.
    if not plan.blocked and plan.subfolder_deletions:
        errors.extend(apply_subfolder_deletions(album_path, plan))
        counts['subfolders_deleted'] += len(plan.subfolder_deletions)
    disc_renames = plan.folder_renames_to_apply()
    if disc_renames:
        errors.extend(apply_disc_folder_renames(album_path, plan))
        counts['discs_renamed'] += len(disc_renames)
        for old_name, dropped in plan.removed_disc_text:
            logger.warning(
                f"{album_path}: renamed disc folder '{old_name}', dropped text '{dropped}'"
            )

    if plan.pad_targets or plan.tag_targets or disc_renames \
            or plan.subfolder_deletions or cue_result.renames:
        counts['albums'] += 1
        counts['tracks_padded'] += len(plan.pad_targets)
        if plan.blocked:
            counts['blocked'] += 1
        else:
            counts['tag_edits'] += len(plan.tag_targets)

    folder_path = None
    if popular_path.artist is not None:
        folder_path = os.path.join(
            root_dir, popular_path.super_genre, *popular_path.genre_segments, popular_path.artist,
        )
    return {
        'errors': errors, 'folder_path': folder_path,
        'non_conforming': non_conforming, 'counts': counts,
    }


def _apply_album_tag_edits(
    track_tags: Sequence[TrackTags],
    plan: DiscTrackPlan,
    tier1_only: bool,
    schema: LibrarySchema,
) -> list[str]:
    """
    Apply, to each track's already-open FLAC or MP3 (from
    collect_album_tracks(keep_audio=True)): the multi-value collapse
    (every string tag holding more than one raw value, via
    tag_normalize.collapse_multivalue_tags), the whitespace trim (every
    string tag, via tag_normalize.trim_tags), TitleCase and ARTIST/
    ALBUMARTIST sorting (_stage_titlecase), and the disc/track
    pad_targets (always) plus tag_targets (unless tier1_only). Saves once
    per changed file, and renames the track file to
    "<TRACKNUMBER> - <TITLE>.<ext>" (rename_track_to_tags). An MP3 whose tag is not ID3v2.4, or that has an ID3v1 tag
    (the record's 'id3_problem'), is saved even with no tag edit, which
    rewrites it as ID3v2.4 and removes the ID3v1 tag (MP3Audio.save). One
    open per file for the whole live run.

    Args:
        track_tags: Track records from collect_album_tracks.
        plan: The album's disc/track plan.
        tier1_only: True to apply only the Tier 1 (padding) targets.
        schema: The popular schema.

    Returns:
        Error messages (empty on full success).
    """
    targets = {}
    for path, padded in plan.pad_targets.items():
        targets.setdefault(path, {})['tracknumber'] = padded
    if not tier1_only:
        for path, values in plan.tag_targets.items():
            targets.setdefault(path, {}).update(values)

    errors = []
    for track in track_tags:
        path = track['full_path']
        file_targets = targets.get(path, {})
        audio = track.get('audio')
        if audio is None:
            try:
                audio = open_audio(path)
            except Exception as e:
                errors.append(f"{path}: failed to open ({e})")
                continue

        changed = collapse_multivalue_tags(audio, POPULAR_TRIM_KEYS)
        if track.get('id3_problem'):
            changed = True
        if trim_tags(audio, POPULAR_TRIM_KEYS):
            changed = True
        if _stage_titlecase(audio, schema):
            changed = True
        if 'discnumber' in file_targets and stage_disc_number(audio, file_targets['discnumber']):
            changed = True
        final_tn = file_targets.get('tracknumber')
        if final_tn and stage_track_number(audio, final_tn):
            changed = True

        if changed:
            try:
                audio.save()
            except Exception as e:
                errors.append(f"{path}: failed to save ({e})")
                continue
        # Name the file after its tags: "<TRACKNUMBER> - <TITLE>.<ext>". The
        # number is the final padded one, else the tag as it now stands
        # (when it is a bare number). Without a usable number and title,
        # only the number prefix of an already-numbered name is fixed.
        number = final_tn or (get_tag(audio, 'TRACKNUMBER', 'tracknumber') or '').strip()
        title = get_tag(audio, 'TITLE')
        if number.isdigit() and title:
            rename_error = rename_track_to_tags(path, number, title.strip())
        elif final_tn:
            rename_error = rename_track_file(path, final_tn)
        else:
            rename_error = None
        if rename_error:
            errors.append(rename_error)
    return errors


def apply_popular_rows(
    rows: list[dict[str, str]], root_dir: str, schema: LibrarySchema, library_format: LibraryFormat
) -> list[str]:
    """
    Apply planned popular rows in this order: artist retags (in-place tag
    writes), then album moves/renames (folder moves -- a genre move, a
    naming-only rename, an artist-folder or album-collision fix, or a move
    out of a disallowed Grouping folder), then Grouping-folder rows that
    still needed new_grouping resolved into a new_path.

    'album', 'artist-folder', and 'album-collision' rows all apply the
    same way: new_artist/new_album_artist -> a tag retag; new_path -> a
    folder move. A row with both is an error (re-run --dry-run and apply
    them in separate rounds). 'grouping-folder' rows always move (via
    new_grouping or new_path).

    Args:
        rows: Planned rows from read_report_file_list.
        root_dir: The library root.
        schema: The popular schema.
        library_format: The copy of the library being standardized (for
            the artist retags).

    Returns:
        Error messages (empty on full success).
    """
    errors = []
    movable_types = {'album', 'artist-folder', 'album-collision'}
    grouping_rows = [r for r in rows if r['type'] == 'grouping-folder']

    retag_rows, move_rows = [], []
    for row in (r for r in rows if r['type'] in movable_types):
        has_move = bool((row.get('new_path') or '').strip())
        has_retag = bool(
            (row.get('new_artist') or '').strip() or (row.get('new_album_artist') or '').strip()
        )
        if has_move and has_retag:
            errors.append(
                f"{row['path']}: a row cannot be both a move/rename and an "
                f"artist retag; re-run --dry-run and apply them in separate rounds"
            )
        elif has_retag:
            retag_rows.append(row)
        elif has_move:
            move_rows.append(row)
        else:
            errors.append(f"{row['path']}: planned row with nothing to apply")

    for index, row in enumerate(tqdm(retag_rows, desc="Applying artist retags", unit="album"), start=1):
        errors.extend(apply_artist_retag(row, root_dir, library_format))
        if index % ALBUM_MILESTONE_INTERVAL == 0:
            logger.info(f"Applied {index} of {len(retag_rows)} artist retag(s) so far ({len(errors)} error(s))...")

    for index, row in enumerate(tqdm(move_rows, desc="Applying album moves/renames", unit="album"), start=1):
        errors.extend(apply_genre_move(row, root_dir))
        if index % ALBUM_MILESTONE_INTERVAL == 0:
            logger.info(f"Applied {index} of {len(move_rows)} album move(s)/rename(s) so far ({len(errors)} error(s))...")

    for index, row in enumerate(tqdm(grouping_rows, desc="Applying grouping moves", unit="album"), start=1):
        errors.extend(apply_grouping_rename(row, root_dir, schema))
        if index % ALBUM_MILESTONE_INTERVAL == 0:
            logger.info(f"Applied {index} of {len(grouping_rows)} grouping move(s) so far ({len(errors)} error(s))...")

    unknown = [r for r in rows if r['type'] not in movable_types | {'grouping-folder'}]
    for row in unknown:
        errors.append(f"unknown type {row['type']!r}: {row['path']}")

    return errors

################################################################################
### Run
################################################################################


def run_dry_run(args: argparse.Namespace) -> None:
    """
    Entry point for `standardize --library-type popular --dry-run`.

    Writes the combined report (standardize.csv) plus the four bulk-retag
    companion CSVs (standardize_genres.csv, _artists, _albums, _titles) to
    --output-dir (default: the library root). A track file name that a live
    run will cut because its title is too long is counted in the log, not
    written to the report. Albums that are already filed correctly
    ('skipped') are counted in the summary but left out of the report.

    Args:
        args: Parsed arguments (dir, library_format; optionally
            output_dir, scope_file, album_list, album_list_out, jobs).

    Raises:
        ValueError: If --dir or --library-format is missing, or
            --scope-file doesn't exist.
    """
    if not args.dir:
        raise ValueError("--dir is required for --mode dry-run.")

    scope_file = getattr(args, 'scope_file', None)
    if scope_file and not os.path.isfile(scope_file):
        raise ValueError(f"--scope-file not found: {scope_file}")

    schema = get_schema('popular')
    library_format = resolve_library_format('popular', getattr(args, 'library_format', None))
    root_dir = resolve_library_root(args.dir, schema)
    if os.path.abspath(args.dir) != root_dir:
        logger.info(f"--dir is inside the library; treating '{root_dir}' as the library root.")
    output_file = report_path(args, schema)

    jobs = getattr(args, 'jobs', 1) or 1
    albums = resolve_album_list(args, library_format.audio_extension)

    logger.info(f"Checking {args.dir} ({library_format.name})...")
    rows, uniques = build_popular_report(
        args.dir, root_dir, schema, library_format, albums=albums, jobs=jobs,
    )

    report_rows = [r for r in rows if r.get('status') != 'skipped']
    write_report_csv(report_rows, POPULAR_FIELDNAMES, output_file)
    retag.write_unique_tag_lists(uniques, output_file, POPULAR_RETAG_KINDS)

    album_rows = [r for r in rows if r['type'] == 'album']
    skipped = sum(1 for r in album_rows if r['status'] == 'skipped')
    planned = sum(1 for r in album_rows if r['status'] == 'planned')
    flagged = sum(1 for r in rows if r['status'] == 'flagged')
    collisions = sum(1 for r in rows if r['type'] == 'album-collision')
    logger.info(
        f"Check complete: {len(report_rows)} row(s) written to {output_file} "
        f"({planned} album(s) planned to move/rename, {flagged} flagged row(s) across all "
        f"row types, of which {collisions} DATE + ALBUM collision(s); "
        f"{skipped} album(s) already filed correctly, not written)."
    )


def run_apply(args: argparse.Namespace) -> None:
    """
    Entry point for `standardize --library-type popular --file-list`.

    A --file-list is either the main report (apply every 'planned' row --
    artist retags first, then album moves/renames, then Grouping moves) or
    one of the bulk-retag companion CSVs (remap a tag's value across every
    audio file under --dir, then re-run the live pipeline on every touched
    album, and write what still needs review to standardize.csv in
    --output-dir).

    Args:
        args: Parsed arguments (dir, file_list, library_format; optionally
            output_dir, jobs).

    Raises:
        ValueError: If --file-list, --dir, or --library-format is missing.
        RuntimeError: If any planned row failed to apply.
    """
    if not args.file_list:
        raise ValueError("--file-list is required.")
    if not args.dir:
        raise ValueError("--dir is required so the library root can be resolved.")

    schema = get_schema('popular')
    library_format = resolve_library_format('popular', getattr(args, 'library_format', None))
    root_dir = resolve_library_root(args.dir, schema)
    if os.path.abspath(args.dir) != root_dir:
        logger.info(f"--dir is inside the library; treating '{root_dir}' as the library root.")

    kind = retag.detect_file_list_kind(args.file_list, POPULAR_RETAG_KINDS, REPORT_REQUIRED_COLS)
    jobs = getattr(args, 'jobs', 1) or 1

    if kind == 'rename':
        rows = read_report_file_list(args.file_list, POPULAR_FIELDNAMES)
        if not rows:
            logger.info("No planned rows to apply.")
            return
        errors = apply_popular_rows(rows, root_dir, schema, library_format)
        if errors:
            for message in errors:
                logger.error(f"Error: {message}")
            raise RuntimeError(f"{len(errors)} popular apply error(s) occurred.")
        logger.info(f"Applied {len(rows)} planned change(s).")
        return

    output_file = report_path(args, schema)
    mappings = retag.load_retag_mappings(args.file_list, POPULAR_RETAG_KINDS)
    if not mappings:
        logger.info("No retag mappings to apply (empty or unchanged new_* values).")
        return
    errors, touched_albums = retag.apply_retag_mappings(
        args.dir, mappings, POPULAR_RETAG_KINDS, library_format.audio_extension,
    )

    results = map_albums(
        sorted(touched_albums), lambda a: process_album_live(a, root_dir, schema, library_format),
        jobs=jobs,
        desc="Re-standardizing retagged albums", milestone_every=ALBUM_MILESTONE_INTERVAL,
        milestone_logger=logger,
    )
    for bundle in results:
        if bundle is not None:
            errors.extend(bundle['errors'])

    rows, uniques = build_popular_report(
        args.dir, root_dir, schema, library_format, albums=sorted(touched_albums), jobs=jobs,
    )
    review_rows = [r for r in rows if r.get('status') != 'skipped']
    write_report_csv(review_rows, POPULAR_FIELDNAMES, output_file)
    retag.write_unique_tag_lists(uniques, output_file, POPULAR_RETAG_KINDS)
    logger.info(
        f"{len(review_rows)} item(s) need manual review -> {os.path.abspath(output_file)}"
    )

    if errors:
        for message in errors:
            logger.error(f"Error: {message}")
        raise RuntimeError(f"{len(errors)} popular retag error(s) occurred.")


def run_live(args: argparse.Namespace) -> None:
    """
    Entry point for `standardize --library-type popular --dir X` with
    neither --dry-run nor --file-list: a one-pass live rename, mirroring
    classical's apply_plan_live.

    Two passes over the album list:

    1. process_album_live, one per album (on `--jobs` threads): read every
       audio file once, then in a single open+save per file trim every
       string tag, TitleCase GENRE/ARTIST/ALBUMARTIST/ALBUM/TITLE (GENRE
       only when doing so is what makes it valid), sort ARTIST/ALBUMARTIST
       alphabetically, apply the disc/track tag edits, rename the track
       file to "<TRACKNUMBER> - <TITLE>.<ext>", and rewrite an MP3
       tag that is not ID3v2.4 (or has an ID3v1 tag) as ID3v2.4. Then the
       folder-level renames: CUE/LOG files, disc folders, and deletion of
       an empty non-disc subfolder. After the pool, an Artist folder whose
       only problem across all its albums is leading/trailing whitespace
       on its own name is renamed.
    2. build_popular_report re-reads the (now-clean) tree and decides the
       naming-only album rename: an album whose folder just needs to
       become its derived "[earliest DATE] ALBUM" name, with no genre,
       grouping, artist, disc/track, or CUE problem at all. An album
       outside the Super-Genre/Genre/Artist layout (for example in a
       Processing folder) is renamed the same way when "not inside an
       artist folder" is its only problem: the name depends on the tags,
       not on where the album sits.

    Everything else a --dry-run would report (genre moves, artist-shape
    retags, Grouping-folder moves, anything flagged, or a rename combined
    with a genre move) is left untouched; run --dry-run and --file-list
    for those. Also writes the four bulk-retag companion CSVs, same as a
    dry-run.

    A destination claimed by more than one album row is never applied
    automatically -- find_album_name_collisions reports this in --dry-run,
    but a live run has no review step, so it checks for a contested
    destination itself and skips every row that shares one.

    The leftover report is standardize.csv, with its bulk-retag companion
    CSVs, in --output-dir (default: the library root).

    Args:
        args: Parsed arguments (needs dir and library_format; optional
            output_dir, scope_file, album_list, album_list_out, jobs).

    Raises:
        ValueError: If --dir or --library-format is missing, or
            --scope-file doesn't exist.
        RuntimeError: If any live change failed to apply.
    """
    if not args.dir:
        raise ValueError("--dir is required.")

    scope_file = getattr(args, 'scope_file', None)
    if scope_file and not os.path.isfile(scope_file):
        raise ValueError(f"--scope-file not found: {scope_file}")

    schema = get_schema('popular')
    library_format = resolve_library_format('popular', getattr(args, 'library_format', None))
    root_dir = resolve_library_root(args.dir, schema)
    if os.path.abspath(args.dir) != root_dir:
        logger.info(f"--dir is inside the library; treating '{root_dir}' as the library root.")
    output_file = report_path(args, schema)

    jobs = getattr(args, 'jobs', 1) or 1
    albums = resolve_album_list(args, library_format.audio_extension)

    logger.info(
        f"Trimming/TitleCasing tags, fixing disc/track/CUE under {args.dir} "
        f"({library_format.name})..."
    )
    results = map_albums(
        albums, lambda a: process_album_live(a, root_dir, schema, library_format), jobs=jobs,
        desc="Standardizing albums", milestone_every=ALBUM_MILESTONE_INTERVAL,
        milestone_logger=logger,
    )
    errors = []
    counts = Counter()
    artist_folder_conforming = {}
    for bundle in results:
        if bundle is None:
            continue
        errors.extend(bundle['errors'])
        counts.update(bundle['counts'])
        folder_path = bundle['folder_path']
        if folder_path is not None:
            artist_folder_conforming[folder_path] = (
                artist_folder_conforming.get(folder_path, True) and not bundle['non_conforming']
            )

    for folder_path, conforming in artist_folder_conforming.items():
        if not conforming or not has_untrimmed_whitespace(os.path.basename(folder_path)):
            continue
        new_path = os.path.join(
            os.path.dirname(folder_path), os.path.basename(folder_path).strip()
        )
        errors.extend(apply_genre_move({'path': folder_path, 'new_path': new_path}, root_dir))

    logger.info(
        f"Pass 1: {counts['albums']} album(s) touched -- {counts['tracks_padded']} track "
        f"number(s) padded, {counts['discs_renamed']} disc folder(s) renamed, "
        f"{counts['subfolders_deleted']} non-disc subfolder(s) deleted, "
        f"{counts['tag_edits']} DISCNUMBER/renumber edit(s), {counts['cue_renamed']} CUE/LOG "
        f"file(s) renamed ({counts['cue_flagged']} left for review), "
        f"{counts['blocked']} album(s) left partly fixed (blocked), "
        f"{counts['id3_rewritten']} MP3 tag(s) rewritten as ID3v2.4."
    )

    # Pass 2: re-read the now-clean tree -- a newly-clean/TitleCased ALBUM
    # tag can make a naming-only rename derivable that wasn't a moment ago.
    logger.info(f"Checking {args.dir}...")
    rows, uniques = build_popular_report(
        args.dir, root_dir, schema, library_format, albums=albums, jobs=jobs,
    )

    live_rows = [
        r for r in rows
        if r['type'] == 'album' and r['new_path']
        and os.path.dirname(r['new_path']) == os.path.dirname(r['path'])
        and (
            (r['status'] == 'planned' and not r['flag_reason'])
            # Outside the standard layout: the album's own folder is still renamed.
            or (r['status'] == 'flagged' and r['flag_reason'] == NOT_IN_ARTIST_FOLDER_REASON)
        )
    ]

    target_counts = Counter(r['new_path'] for r in rows if r['type'] == 'album' and r['new_path'])

    safe_rows, skipped = [], []
    for row in live_rows:
        dest = row['new_path']
        existing_dest = real_path(dest)
        already_exists = existing_dest is not None and not same_fs_object(
            real_path(row['path']) or row['path'], existing_dest
        )
        if target_counts[dest] > 1 or already_exists:
            skipped.append(row)
        else:
            safe_rows.append(row)

    if skipped:
        by_dest = {}
        for row in skipped:
            by_dest.setdefault(row['new_path'], []).append(row['path'])
        for dest, sources in sorted(by_dest.items()):
            logger.warning(
                f"Skipping live rename to '{dest}': contested by "
                f"{len(sources)} source folder(s): {'; '.join(sorted(set(sources)))}"
            )
        logger.info(
            f"{len(skipped)} album(s) skipped (contested destination); "
            "resolve by hand, then re-run --dry-run."
        )

    for index, row in enumerate(tqdm(safe_rows, desc="Renaming albums", unit="album"), start=1):
        errors.extend(apply_genre_move(row, root_dir))
        if index % ALBUM_MILESTONE_INTERVAL == 0:
            logger.info(
                f"Renamed {index} of {len(safe_rows)} album(s) so far ({len(errors)} error(s))..."
            )

    # A renamed album outside the standard layout still needs filing, so its
    # rows stay in the report: every row for it points at the new folder
    # name, and the album row no longer carries the rename it just made.
    renamed_paths = {r['path']: r['new_path'] for r in safe_rows if r['status'] == 'flagged'}
    for row in rows:
        if row['path'] in renamed_paths:
            row['path'] = renamed_paths[row['path']]
    for row in safe_rows:
        if row['status'] == 'flagged':
            row['new_path'] = ''

    applied = {id(r) for r in safe_rows if r['status'] == 'planned'}
    review_rows = [
        r for r in rows
        if r.get('status') != 'skipped' and id(r) not in applied
    ]
    review_rows.sort(key=lambda r: (r['type'], r['path']))
    write_report_csv(review_rows, POPULAR_FIELDNAMES, output_file)
    retag.write_unique_tag_lists(uniques, output_file, POPULAR_RETAG_KINDS)
    logger.info(
        f"{len(review_rows)} item(s) need manual review -> "
        f"{os.path.abspath(output_file)}"
    )

    if errors:
        for message in errors:
            logger.error(f"Error: {message}")
        raise RuntimeError(f"{len(errors)} popular live-rename error(s) occurred.")
