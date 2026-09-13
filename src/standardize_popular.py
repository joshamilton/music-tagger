################################################################################
### standardize_popular.py
### Copyright (c) 2026, Joshua J Hamilton
### Popular-library standardize (standardize --library-type popular):
###   --dry-run  walks the tree once and writes one combined report --
###              structural genre-folder rows; one row per album
###              reconciling its GENRE tag against config/library-schema.yml's
###              popular.genres, its ARTIST/ALBUMARTIST tags against its
###              Artist folder, and its folder name against the derived
###              "[earliest DATE] ALBUM"; one row per Grouping folder not
###              in popular.groupings; one row per Artist folder whose
###              albums disagree on the artist; and one row per
###              (artist, "[YYYY] Title") that more than one album folder
###              resolves to. Only rows that need a decision are written
###              ('skipped' albums are counted, not written).
###   --file-list applies every 'planned' row from that report: artist
###              retags (ARTIST/ALBUMARTIST rewrites, chosen by filling
###              new_artist or new_albumartist on an album row) first,
###              then album moves/renames (a genre move, a naming-only
###              rename to the derived "[earliest DATE] ALBUM", or both
###              combined into one destination), then Grouping-folder
###              renames/merges. artist-folder and album-collision rows,
###              and every other ALBUM-naming finding (malformed/compound
###              folder, missing/mixed/padded ALBUM, defective DATE), stay
###              flag-only.
###   (bare --dir, no --dry-run/--file-list) applies a live one-pass pass,
###              mirroring classical's live mode: it trims leading/trailing
###              whitespace from ARTIST/ALBUMARTIST/ALBUM tags and Artist
###              folder names where that alone makes the check pass, and
###              applies the naming-only rename to the derived
###              "[earliest DATE] ALBUM" (no genre/grouping/artist problem
###              at all). No CSV, no review step -- the tag edits are a
###              deterministic trim. Every other change (genre moves,
###              artist-shape retags, Grouping renames, a rename combined
###              with a genre move, anything flagged) still goes through
###              --dry-run then --file-list.
###
### Convention for this and future --check-style work: one walk per album
### (collect_album_tracks), not one walk per tag a check needs -- add to
### that single walk rather than giving a new check its own pass over the
### same album. Long per-album loops report progress via tqdm plus a
### periodic logger.info milestone (utils.ALBUM_MILESTONE_INTERVAL), the
### same as every other per-album loop in standardize.py.
################################################################################

################################################################################
### Import packages
################################################################################

import csv
import dataclasses
import logging
import os
import re
from collections import Counter, namedtuple

from mutagen.flac import FLAC
from tqdm import tqdm

from cue_log import apply_cue_log, plan_cue_log
from disc_track import (
    analyze_disc_track,
    apply_disc_folder_renames,
    apply_subfolder_deletions,
    build_disc_track_input,
)
from popular import decompose_popular_track_path, library_scope_depth, resolve_library_root
from schema import get_schema
from standardize import (
    _rename_track_file,
    _stage_disc_number,
    _stage_track_number,
    earliest_year,
    find_album_folders,
    find_album_folders_quiet,
)
from utils import (
    ALBUM_MILESTONE_INTERVAL,
    get_all_tag_values,
    get_tag,
    has_untrimmed_whitespace,
    load_album_list,
    map_albums,
    normalize_nfc,
    rename_case_only,
    same_fs_object,
    sanitize_path_component,
    scan_album_tree,
    strip_whitespace_defect,
    write_album_list,
)

# The per-album directory listing collect_album_tracks builds once (see
# utils.scan_album_tree), so the disc/track and CUE/LOG checks don't each
# re-list the folder.
AlbumScan = namedtuple('AlbumScan', ['subfolders', 'cue_log_by_dir'])

logger = logging.getLogger(__name__)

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

POPULAR_REPORT_FIELDNAMES = [
    'type',
    'path',
    'super_genre',
    'genre_folder',
    'genre_tag',
    'album_tag',
    'date_tag',
    'discnumber_observed',
    'tracknumber_observed',
    'artist',
    'album_artist',
    'grouping',
    'status',
    'flag_reason',
    'new_super_genre',
    'new_genre_folder',
    'new_grouping',
    'new_artist',
    'new_albumartist',
    'new_album',
    'new_path',
]


def map_album_colons(text):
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
    """
    return sanitize_path_component(text)


def canonical_artist_name(name):
    """
    Fold an Artist folder name and an ARTIST / ALBUMARTIST tag value to one
    form so a folder name can be compared to a tag.

    macOS Finder stores a '/' typed into a folder name as an ASCII ':' on
    the POSIX filesystem (and shows it back as '/'); a folder name can
    never hold a literal '/'. Map ':' -- and '\\', the Windows-safe
    equivalent -- back to '/' so the folder 'AC:DC' matches the tag
    'AC/DC'. A real colon in a popular-library folder name is written with
    the full-width colon ':' (U+FF1A), which is left untouched.

    Applied to both sides of every Artist-folder-vs-tag comparison
    (check_album_artist, record_artist_folder). This is the opposite
    direction from map_album_colons, which turns a tag's ':' into ' -'
    when deriving an album folder name.
    """
    return name.replace(':', '/').replace('\\', '/')


def is_compound_album_basename(basename):
    """True when an album folder name carries more than one "[YYYY]" bracket."""
    return len(_ALBUM_YEAR_BRACKET_RE.findall(basename)) > 1


def is_four_digit_year(value):
    """
    True if value, once trimmed, is exactly four digits and nothing else.

    Checks value.strip(), not value: whitespace padding is already its own
    defect (utils.has_untrimmed_whitespace); this is only about the
    content once that's set aside, so the two reasons never restate each
    other. A DATE tag like '1975-03-01' or '19750301' is not a four-digit
    year even though standardize.earliest_year could extract one from it
    -- see check_album_naming.
    """
    return bool(value) and bool(DATE_YEAR_RE.fullmatch(value.strip()))

################################################################################
### Genre-folder rows (structural, no tags read)
################################################################################

def find_genre_folder_problems(scan_dir, root_dir, schema):
    """
    Flag folders that do not belong, scoped to wherever scan_dir sits in
    the library:

    - scan_dir is the library root: check every top-level folder against
      the ten Super-Genres, then each Super-Genre's children against its
      allowed Genres (today's full check).
    - scan_dir is itself one Super-Genre folder: check only its own
      children against its allowed Genres (nothing to say about the other
      nine Super-Genres you didn't ask about).
    - scan_dir is a Genre folder or deeper: nothing structural to check at
      that level; no rows.

    Reads no tags. There is no auto-fix for a folder name that doesn't
    belong -- it disappears on its own, via cleanup_empty_ancestors, once
    every album under it has moved out to its correct location.

    Args:
        scan_dir (str): The directory being checked (--dir).
        root_dir (str): The library root (see resolve_library_root).
        schema (LibrarySchema): The popular schema (needs super_genres, genres).

    Returns:
        list: Report row dicts (see POPULAR_REPORT_FIELDNAMES), type 'genre-folder'.
    """
    depth = library_scope_depth(scan_dir, root_dir)
    if depth == 0:
        return _check_all_super_genres(scan_dir, schema)
    if depth == 1:
        super_genre = normalize_nfc(os.path.basename(os.path.abspath(scan_dir)))
        return _check_super_genre_children(scan_dir, super_genre, schema)
    return []


def _listdir_dirs_nfc(path):
    """
    Sorted, NFC-normalized names of the immediate subdirectories of path.

    Names enumerated off an SMB share come back decomposed (NFD); schema
    keys are NFC. Normalizing here keeps the "not an allowed
    Super-Genre/Genre" checks (and the reported paths) in one form.
    Returns [] if path can't be listed.
    """
    try:
        return sorted(
            normalize_nfc(entry) for entry in os.listdir(path)
            if os.path.isdir(os.path.join(path, entry))
        )
    except OSError:
        return []


def _check_all_super_genres(root_dir, schema):
    """Check every top-level folder under root_dir against the ten Super-Genres."""
    rows = []
    for super_genre in _listdir_dirs_nfc(root_dir):
        super_genre_path = os.path.join(root_dir, super_genre)
        if super_genre not in schema.super_genres:
            rows.append(_genre_folder_row(
                super_genre_path, super_genre, '',
                f"'{super_genre}' is not one of the ten Super-Genre folders",
            ))
            continue
        rows.extend(_check_super_genre_children(super_genre_path, super_genre, schema))
    return rows


def _check_super_genre_children(super_genre_path, super_genre, schema):
    """Check one known Super-Genre folder's immediate children against its allowed Genres."""
    rows = []
    allowed = schema.genres.get(super_genre, frozenset())
    for genre_folder in _listdir_dirs_nfc(super_genre_path):
        if genre_folder in allowed:
            continue
        rows.append(_genre_folder_row(
            os.path.join(super_genre_path, genre_folder), super_genre, genre_folder,
            f"genre folder '{genre_folder}' is not an allowed genre for '{super_genre}'",
        ))
    return rows


def _genre_folder_row(path, super_genre, genre_folder, flag_reason):
    return {
        'type': 'genre-folder',
        'path': path,
        'super_genre': super_genre,
        'genre_folder': genre_folder,
        'genre_tag': '',
        'album_tag': '',
        'date_tag': '',
        'artist': '',
        'album_artist': '',
        'grouping': '',
        'status': 'flagged',
        'flag_reason': flag_reason,
        'new_super_genre': '',
        'new_genre_folder': '',
        'new_grouping': '',
        'new_artist': '',
        'new_albumartist': '',
        'new_album': '',
        'new_path': '',
    }

################################################################################
### Album rows
################################################################################

def collect_album_tracks(album_path, keep_audio=False):
    """
    Walk album_path once, opening every FLAC directly under it (and under
    its disc folders).

    keep_audio: a live run passes True so each track record also carries
    the open mutagen FLAC ('audio' key) -- process_album_live then applies
    its tag edits to that same object instead of reopening every file. The
    dry-run leaves it False.

    One walk per album, not one per thing-we-need-from-the-album. Every
    per-album check reads what it needs from the returned per-track
    records rather than walking the folder again. On a slow network share,
    re-walking the same album folder and reopening the same files for each
    additional thing a check needs adds up fast; as more tags are needed,
    add them to the record dict here.

    Args:
        album_path (str): Path to the album directory.

    Returns:
        tuple: (sample_path, track_tags, scan).
            sample_path (str or None): Path of the first FLAC found (by walk
                order, sorted by name within each directory); None if the
                album has no FLAC files. decompose_popular_track_path needs
                a file path, not an album/directory path -- it strips the
                filename itself.
            scan (AlbumScan): the folder's subfolder keep-map and per-dir
                CUE/LOG listing from the same walk, for
                build_disc_track_input / plan_cue_log.
            track_tags (list): One dict per FLAC that could be opened, in
                walk order, each with keys:
                  'genre'        - GENRE value, or '' if missing
                  'artist'       - every ARTIST value, '; '-joined, or ''
                  'album_artist' - every ALBUMARTIST value, '; '-joined, or
                                   '' (read from ALBUMARTIST or ALBUM ARTIST)
                  'date'         - DATE value, or '' if missing
                  'album'        - ALBUM value, or '' if missing
                  'discnumber'   - DISCNUMBER value (raw, not trimmed), or ''
                  'tracknumber'  - TRACKNUMBER value (raw, not trimmed), or ''
                  'disc_folder'  - name of the immediate folder the track
                                   sits in, relative to the album folder,
                                   or None when directly in the album folder
                  'file_basename'- the FLAC's own filename
                  'full_path'    - absolute path to the FLAC
                A file that fails to open is skipped, not included.
    """
    flac_files, subfolders, cue_log_by_dir = scan_album_tree(album_path)
    scan = AlbumScan(subfolders=subfolders, cue_log_by_dir=cue_log_by_dir)

    sample_path = None
    track_tags = []
    for dirpath, name in flac_files:
        path = os.path.join(dirpath, name)
        if sample_path is None:
            sample_path = path
        try:
            audio = FLAC(path)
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
            'discnumber': get_tag(audio, 'DISCNUMBER') or '',
            'tracknumber': get_tag(audio, 'TRACKNUMBER', 'tracknumber') or '',
            'disc_folder': disc_folder,
            'file_basename': name,
            'full_path': path,
        }
        if keep_audio:
            record['audio'] = audio
        track_tags.append(record)
    return sample_path, track_tags, scan


def new_album_path(root_dir, popular_path, new_super_genre, new_genre_folder, basename=None):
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


def check_album_artist(popular_path, track_tags):
    """
    Check one album's ARTIST / ALBUMARTIST tags against its Artist folder.

    The album's artist is the Artist folder name it sits under
    (popular_path.artist). From requirements.md, an album is conformant as
    exactly one of two shapes:

    - single-artist: every track's ARTIST is the folder name and no track
      carries an ALBUMARTIST.
    - compilation: every track carries an ALBUMARTIST equal to the folder
      name (players group an album by one consistent ALBUMARTIST, so it
      goes on every track including those whose ARTIST already matches).

    Anything else is flagged with one reason, worded to say which report
    column to fill (new_artist for a single-artist fix, new_albumartist
    for a compilation fix). The folder name and the tags are compared as
    canonical_artist_name() folds them (an on-disk ':' is macOS Finder's
    '/'), so 'AC:DC' the folder matches 'AC/DC' the tag; folder-name
    formatting ('Last, First') is a separate, later concern.

    Leading/trailing whitespace on the folder name or on an ARTIST /
    ALBUMARTIST value is its own defect (utils.has_untrimmed_whitespace)
    and is reported in addition to the shape check above, even on an album
    that would otherwise be conformant once trimmed -- a stray space is
    never silently tolerated just because it doesn't happen to break the
    identity match.

    Args:
        popular_path (PopularPath): decompose of a track inside the album.
        track_tags (list): per-track dicts from collect_album_tracks
            (needs 'artist' and 'album_artist').

    Returns:
        tuple: (flag_reasons, non_conforming, effective_values).
            flag_reasons (list): the shape reason (0 or 1) plus any
                whitespace reasons (0 or more).
            non_conforming (bool): True if at least one track's identity
                value (ALBUMARTIST if present, else ARTIST) is not the
                folder name -- i.e. the album makes its Artist folder
                non-compliant. A stray-ALBUMARTIST cleanup on an
                otherwise all-by-folder album is flagged but not
                non_conforming.
            effective_values (set): each track's identity value.
    """
    if popular_path.artist is None or not track_tags:
        return [], False, set()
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

    # Conformant as one of the two shapes -> only whitespace reasons remain.
    if all_artist_is_folder and n_with_aa == 0:
        return whitespace_reasons, non_conforming, effective_values
    if n_with_aa == total and aa_values == [folder]:
        return whitespace_reasons, non_conforming, effective_values

    aa_seen = ' | '.join(aa_values) if aa_values else '(none)'
    if all_artist_is_folder:
        reason = (
            f"every track is by '{folder}'; drop the ALBUMARTIST on {n_with_aa} of "
            f"{total} track(s) (seen: {aa_seen}) -- set new_artist='{folder}'"
        )
    elif n_with_aa == total:
        reason = (
            f"compilation billed to '{folder}'; ALBUMARTIST reads {aa_seen} -- set "
            f"new_albumartist='{folder}'"
        )
    else:
        artist_seen = ' | '.join(sorted(a or '(empty)' for a in set(artists)))
        reason = (
            f"tracks don't all resolve to '{folder}' (ARTIST: {artist_seen}; "
            f"ALBUMARTIST on {n_with_aa}/{total}: {aa_seen}) -- set "
            f"new_artist='{folder}' if the album is all by '{folder}', or "
            f"new_albumartist='{folder}' if it's a compilation"
        )
    return whitespace_reasons + [reason], non_conforming, effective_values


def check_album_naming(popular_path, track_tags):
    """
    Check one album folder against the ALBUM naming rules (requirements.md).

    From requirements.md, the album folder is "[DATE] ALBUM", where DATE is
    the earliest DATE tag across the album's tracks (no letter suffix) and
    ALBUM is the single ALBUM tag every track carries, with a colon mapped
    to " -" (see map_album_colons). This function flags:

    - a folder name that is not "[YYYY] Title" at all;
    - a compound folder that chains two dated releases (manual split);
    - a "[YYYYx]" year-letter suffix;
    - tracks that disagree on ALBUM, or lack an ALBUM / DATE tag (this is
      the flag that catches box sets whose discs keep their original
      releases' tags);
    - a folder year that is not the earliest DATE tag;
    - a folder name that does not equal the derived "[earliest] ALBUM".

    Leading/trailing whitespace (utils.has_untrimmed_whitespace) on the
    folder basename or on an ALBUM value is its own reason, reported
    alongside whatever else is wrong. An ALBUM value with untrimmed
    whitespace also blocks deriving album_key/new_album, the same as a
    missing or mixed ALBUM -- its full text goes verbatim into the derived
    name (map_album_colons doesn't trim). A folder basename (rather than
    the tag) with untrimmed whitespace does not block derivation, since
    renaming to the always-clean new_album resolves it without touching a
    tag (see rename_needed below).

    A DATE value must be exactly a four-digit year once trimmed
    (is_four_digit_year); untrimmed whitespace or any other content (a
    full date like '1975-03-01', 'c. 1975', or digits run together like
    '19750301') is a defective DATE tag, reported as its own reason, and
    blocks deriving album_key -- the same treatment a defective ALBUM
    already gets. This matters beyond consistency: standardize.earliest_year's
    plain \\d{4} search would otherwise still extract *something* from a
    value like '19750301' (it finds '1975' and '0301' as separate runs and
    takes the lexicographic min, silently reporting the wrong year), so a
    defective DATE is never trusted for derivation.

    The tags are the source of truth: the derived name comes from the
    tags, and the folder is what gets flagged. Nothing here is auto-fixed
    (flag-only layer).

    Args:
        popular_path (PopularPath): decompose of a track inside the album.
        track_tags (list): per-track dicts from collect_album_tracks
            (needs 'album' and 'date').

    A rename is only "safe" -- worth applying automatically, no tag
    involved -- when album_key was derived at all and the current folder
    doesn't already equal the name derived from it. A year-letter suffix
    and a "folder year is not the earliest DATE tag" reason do not
    disqualify a rename: both are symptoms of the same fixable fact (the
    folder's bracket is wrong), and new_album is always built from the
    earliest DATE, never the folder's own year or letter. Every case that
    genuinely should stay manual (malformed/compound folder, missing or
    mixed or padded ALBUM, defective DATE) already fails to produce an
    album_key, so rename_needed can't be True there regardless.

    Returns:
        tuple: (flag_reasons, album_key, rename_needed).
            flag_reasons (list): reasons the album breaks an ALBUM rule
                (empty if compliant).
            album_key (tuple or None): (earliest_date, mapped_album) for
                the cross-album DATE+ALBUM uniqueness check
                (find_album_name_collisions), or None when it cannot be
                derived (missing, padded, or malformed-format DATE;
                missing, mixed, or padded ALBUM; compound or malformed
                folder name; no artist folder).
            rename_needed (bool): True when album_key was derived and the
                current folder doesn't already equal the name derived
                from it. False whenever album_key is None, or the folder
                already matches.
    """
    if popular_path.artist is None or not track_tags:
        return [], None, False

    basename = popular_path.album_basename or ''
    reasons = []
    if has_untrimmed_whitespace(basename):
        reasons.append("album folder name has leading/trailing whitespace")

    match = POPULAR_ALBUM_RE.match(normalize_nfc(basename))
    if not match:
        reasons.append("album folder name is not '[YYYY] Title'")
        return reasons, None, False

    folder_year, folder_letter, _folder_title = match.groups()

    if is_compound_album_basename(basename):
        reasons.append(
            "compound album folder (names more than one dated release); "
            "split into one folder per release"
        )
        return reasons, None, False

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
        # Don't trust earliest_year's extraction from a defective DATE --
        # it can pick up the wrong 4-digit run (see is_four_digit_year).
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
        return reasons, None, False

    # The folder name is "[YYYY] " + the ALBUM tag run through
    # map_album_colons (which does not trim), so a well-formed ALBUM tag
    # gives a well-formed expected name.
    mapped_album = map_album_colons(album_value)
    expected = f"[{earliest}] {mapped_album}"
    album_key = (earliest, normalize_nfc(mapped_album))
    basename_matches = normalize_nfc(basename) == normalize_nfc(expected)
    if not basename_matches:
        # If the only difference is leading/trailing whitespace on the
        # folder's own name, that's already reported above -- don't also
        # show two near-identical quoted strings for the same defect.
        if normalize_nfc(strip_whitespace_defect(basename)) != normalize_nfc(expected):
            reasons.append(f"folder name does not match the ALBUM tag; expected '{expected}'")

    return reasons, album_key, not basename_matches


def single_album_value(track_tags):
    """
    The album's one ALBUM tag value, or None when it cannot be used as a
    folder/file name: exactly one distinct non-empty value across every
    track, with no leading/trailing whitespace. Mirrors the album_value
    check_album_naming derives internally, and feeds the CUE/LOG rename.
    """
    values = [track.get('album') or '' for track in track_tags]
    if not values or any(not value for value in values):
        return None
    distinct = {value for value in values}
    if len(distinct) != 1:
        return None
    only = next(iter(distinct))
    return None if has_untrimmed_whitespace(only) else only


def check_cue_log(album_path, track_tags, disc_labels, cue_log_by_dir=None):
    """
    CUE/LOG rename reasons for one album's dry-run row (cue_log.plan_cue_log).

    Popular passes flag_unresolved_title=False -- a missing or mixed ALBUM
    tag is already flagged by check_album_naming, so the only CUE/LOG
    reason worth adding here is a folder that holds more than one .cue (or
    more than one .log), which needs a human whatever the tag says.

    Returns:
        list: '<filename>: <reason>' strings (empty when nothing to flag).
    """
    result = plan_cue_log(
        album_path, single_album_value(track_tags), disc_labels,
        flag_unresolved_title=False, cue_log_by_dir=cue_log_by_dir,
    )
    return result.flag_reasons


def classify_album(root_dir, popular_path, genre_values, schema,
                   artist_reasons=None, album_reasons=None, album_artist='',
                   album_tag='', date_tag='', new_album='', rename_needed=False,
                   disc_reasons=None, cue_reasons=None,
                   discnumber_observed='', tracknumber_observed=''):
    """
    Classify one album for the popular report.

    Args:
        root_dir (str): The library root.
        popular_path (PopularPath): decompose_popular_track_path(album_path, root_dir).
        genre_values (list): GENRE tag value (or '') per track in the album.
        schema (LibrarySchema): The popular schema.
        artist_reasons (list): ARTIST/ALBUMARTIST rule violations from
            check_album_artist, merged after the GENRE reasons.
        album_reasons (list): ALBUM folder/tag rule violations from
            check_album_naming, merged after the artist reasons. An album
            with any reason (genre, artist, or album) is 'flagged', which
            suppresses a genre move it would otherwise plan -- the human
            fixes the tags / folder and re-runs. Exception: when
            rename_needed is True, every entry in album_reasons is a
            symptom of the one fixable fact the rename resolves (see
            check_album_naming), so they're left out of flag_reasons and
            the row is planned instead.
        album_artist (str): the '; '-joined distinct identity values the
            album's tracks carry, recorded in the 'album_artist' column.
        album_tag (str): the '; '-joined distinct ALBUM tag values.
        date_tag (str): the '; '-joined distinct DATE tag values.
        new_album (str): the derived "[earliest DATE] ALBUM" folder name,
            or '' when it cannot be derived.
        rename_needed (bool): from check_album_naming -- True when
            new_album was derived and the current folder doesn't already
            match it. Safe to apply automatically: it never involves
            editing a tag. Forces the row to 'planned' (even when the
            Super-Genre/Genre are already correct) with new_path built
            using new_album as the basename.
        disc_reasons (list): DISCNUMBER / TRACKNUMBER rule violations from
            analyze_disc_track, merged after the album reasons. Flag-only:
            any disc reason makes the album 'flagged' and is never treated
            as auto-fixable, even alongside a rename_needed album rename.
        cue_reasons (list): CUE/LOG rename problems from check_cue_log
            (today only "more than one .cue/.log in one folder"), merged
            the same way -- flag-only.
        discnumber_observed (str): the '; '-joined distinct raw DISCNUMBER
            values, recorded in the 'discnumber_observed' column.
        tracknumber_observed (str): the '; '-joined distinct raw
            TRACKNUMBER values, recorded in the 'tracknumber_observed'
            column.

    Returns:
        dict: Report row (see POPULAR_REPORT_FIELDNAMES), type 'album'.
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
        flag_reasons.append("album is not inside an artist folder")

    flag_reasons.extend(artist_reasons or [])
    if not rename_needed:
        flag_reasons.extend(album_reasons or [])
    flag_reasons.extend(disc_reasons or [])
    flag_reasons.extend(cue_reasons or [])

    genre_folder = '/'.join(popular_path.genre_segments)
    observed = {
        'album_tag': album_tag,
        'date_tag': date_tag,
        'discnumber_observed': discnumber_observed,
        'tracknumber_observed': tracknumber_observed,
        'new_album': new_album,
    }

    if flag_reasons:
        return {
            'type': 'album', 'path': popular_path.album_path,
            'super_genre': popular_path.super_genre, 'genre_folder': genre_folder,
            'genre_tag': ' | '.join(distinct), **observed,
            'artist': popular_path.artist or '',
            'album_artist': album_artist,
            'grouping': popular_path.grouping or '',
            'status': 'flagged', 'flag_reason': '; '.join(flag_reasons),
            'new_super_genre': '', 'new_genre_folder': '', 'new_grouping': '',
            'new_artist': '', 'new_albumartist': '', 'new_path': '',
        }

    new_super_genre = schema.genre_to_super_genre[single_genre]
    filed_correctly = (
        popular_path.super_genre == new_super_genre
        and genre_folder == single_genre
    )
    status = 'planned' if (not filed_correctly or rename_needed) else 'skipped'
    rename_basename = new_album if rename_needed else None
    return {
        'type': 'album', 'path': popular_path.album_path,
        'super_genre': popular_path.super_genre, 'genre_folder': genre_folder,
        'genre_tag': single_genre, **observed,
        'artist': popular_path.artist or '',
        'album_artist': album_artist,
        'grouping': popular_path.grouping or '',
        'status': status, 'flag_reason': '',
        'new_super_genre': new_super_genre,
        'new_genre_folder': single_genre,
        'new_grouping': '',
        'new_artist': '',
        'new_albumartist': '',
        'new_path': (
            new_album_path(root_dir, popular_path, new_super_genre, single_genre,
                            basename=rename_basename)
            if status == 'planned' else ''
        ),
    }

################################################################################
### Grouping-folder rows (structural, no tags read)
################################################################################

def find_disallowed_groupings(albums, root_dir, schema):
    """
    Flag every Grouping folder (whatever sits between Artist and the album)
    whose name is not in schema.allowed_groupings. An album with no
    Grouping folder at all (sitting directly under Artist) isn't flagged --
    that's a valid, ungrouped artist. A compliant Grouping folder isn't
    flagged either, so this only reports what needs a decision.

    Reads no tags: Grouping is purely structural, so it only needs the
    album folder paths, not the tracks. Takes the album list the caller
    already collected (one walk per run) rather than walking again.
    Multiple albums under the same offending Grouping folder collapse into
    a single row, since the fix is one folder rename, not one per album.

    There is no automatic target for a disallowed Grouping name -- unlike a
    genre move, whoever reviews the report has to decide and fill in
    new_grouping by hand before applying.

    Args:
        albums (list): Album folder paths (from find_album_folders).
        root_dir (str): The library root (see resolve_library_root).
        schema (LibrarySchema): The popular schema (needs allowed_groupings).

    Returns:
        list: Report row dicts (see POPULAR_REPORT_FIELDNAMES), one per
            unique disallowed Grouping folder found, type 'grouping-folder',
            sorted by path.
    """
    by_folder = {}
    for album_path in albums:
        # decompose_popular_track_path always strips the path's last segment
        # as a filename, so it needs a path *inside* the album folder, not
        # the album folder itself.
        popular_path = decompose_popular_track_path(os.path.join(album_path, '_'), root_dir)
        if popular_path is None or popular_path.artist is None or not popular_path.grouping:
            continue
        if popular_path.grouping in schema.allowed_groupings:
            continue
        grouping_path = os.path.join(
            root_dir, popular_path.super_genre, *popular_path.genre_segments,
            popular_path.artist, *popular_path.grouping.split('/'),
        )
        if grouping_path in by_folder:
            continue
        by_folder[grouping_path] = {
            'type': 'grouping-folder',
            'path': grouping_path,
            'super_genre': popular_path.super_genre,
            'genre_folder': '/'.join(popular_path.genre_segments),
            'genre_tag': '',
            'album_tag': '',
            'date_tag': '',
            'artist': popular_path.artist,
            'album_artist': '',
            'grouping': popular_path.grouping,
            'status': 'flagged',
            'flag_reason': f"grouping '{popular_path.grouping}' is not an allowed grouping",
            'new_super_genre': '',
            'new_genre_folder': '',
            'new_grouping': '',
            'new_artist': '',
            'new_albumartist': '',
            'new_album': '',
            'new_path': '',
        }
    return sorted(by_folder.values(), key=lambda row: row['path'])

################################################################################
### Artist-folder rows
################################################################################

def record_artist_folder(folder_records, root_dir, popular_path, non_conforming, effective_values):
    """
    Fold one album's artist findings into folder_records, keyed by Artist
    folder path. Called once per album from build_popular_report's single
    walk. Albums with no Artist folder are ignored (classify_album already
    flags those).

    'name' is stored as canonical_artist_name() folds it (on-disk ':' ->
    '/') so find_artist_folder_problems compares it to the (equally
    folded) effective_values; the folder_path key stays the real on-disk
    path.
    """
    if popular_path.artist is None:
        return
    folder_path = os.path.join(
        root_dir, popular_path.super_genre,
        *popular_path.genre_segments, popular_path.artist,
    )
    record = folder_records.setdefault(folder_path, {
        'name': canonical_artist_name(popular_path.artist),
        'super_genre': popular_path.super_genre,
        'genre_folder': '/'.join(popular_path.genre_segments),
        'effective_values': set(),
        'offending_albums': [],
    })
    record['effective_values'].update(effective_values)
    if non_conforming:
        record['offending_albums'].append(popular_path.album_basename)


def _artist_folder_row(path, super_genre, genre_folder, name, flag_reason):
    return {
        'type': 'artist-folder',
        'path': path,
        'super_genre': super_genre,
        'genre_folder': genre_folder,
        'genre_tag': '',
        'album_tag': '',
        'date_tag': '',
        'artist': name,
        'album_artist': name,
        'grouping': '',
        'status': 'flagged',
        'flag_reason': flag_reason,
        'new_super_genre': '',
        'new_genre_folder': '',
        'new_grouping': '',
        'new_artist': '',
        'new_albumartist': '',
        'new_album': '',
        'new_path': '',
    }


def find_artist_folder_problems(folder_records):
    """
    Flag every Artist folder whose albums do not all resolve to the
    folder's own name (all albums/tracks in an ARTIST folder must share
    one ARTIST or ALBUMARTIST). The same folder name at more than one path
    is allowed; only per-folder disagreement is flagged.

    Reads no tags of its own -- folder_records is built during
    build_popular_report's single album walk (see record_artist_folder).
    Both the record's 'name' and its 'effective_values' are already
    canonical_artist_name()-folded upstream, so the comparison here is a
    plain '=='.

    Args:
        folder_records (dict): Artist folder path -> {name, super_genre,
            genre_folder, effective_values (set), offending_albums (list
            of album basenames)}.

    Returns:
        list: type 'artist-folder' report rows, one per non-compliant
            Artist folder, sorted by path.
    """
    rows = []
    for folder_path in sorted(folder_records):
        record = folder_records[folder_path]
        name = record['name']
        drift = sorted(value for value in record['effective_values'] if value != name)
        if not record['offending_albums'] and not drift:
            continue
        seen = ' | '.join(
            sorted(value or '(empty)' for value in record['effective_values'])
        )
        offending = sorted(set(record['offending_albums']))
        detail = f"; offending albums: {', '.join(offending)}" if offending else ''
        rows.append(_artist_folder_row(
            folder_path, record['super_genre'], record['genre_folder'], name,
            f"artist folder '{name}': tracks do not all resolve to '{name}' "
            f"(seen: {seen}){detail}",
        ))
    return rows

################################################################################
### Album-collision rows (DATE + ALBUM must be unique per artist)
################################################################################

def record_album_key(key_records, artist_identity, popular_path, album_key):
    """
    Fold one album's derived (DATE, ALBUM) key into key_records, keyed by
    the album's artist identity. Called once per album from
    build_popular_report's single walk.

    The requirement is "the combination of DATE and ALBUM should be unique
    for an ARTIST / ALBUM ARTIST", so the key is the tag-derived identity
    (ALBUMARTIST where the album carries one, otherwise ARTIST -- passed in
    as artist_identity), not any folder. This lets the check span the
    whole tree: two folders for the same artist under different Genre
    trees that both resolve to "[1970] Live-Evil" collide.

    Skips albums with no clean single identity (already flagged by the
    artist layer) or no derivable album_key (check_album_naming returned
    None).

    Args:
        key_records (dict): artist identity -> {album_key -> [entry dict]},
            each entry {basename, album_path, super_genre, genre_folder}.
        artist_identity (str or None): the album's single identity value,
            or None.
        popular_path (PopularPath): decompose of a track inside the album.
        album_key (tuple or None): (earliest_date, mapped_album) from
            check_album_naming.
    """
    if artist_identity is None or album_key is None or popular_path.artist is None:
        return
    by_key = key_records.setdefault(artist_identity, {})
    by_key.setdefault(album_key, []).append({
        'basename': popular_path.album_basename,
        'album_path': popular_path.album_path,
        'super_genre': popular_path.super_genre,
        'genre_folder': '/'.join(popular_path.genre_segments),
    })


def find_album_name_collisions(key_records):
    """
    Flag every (artist identity, derived "[YYYY] Title") that more than one
    album folder resolves to. Reads no tags of its own -- key_records is
    built during build_popular_report's single album walk (see
    record_album_key).

    On a scoped --dir run this only sees albums inside the subtree; the
    complete uniqueness check needs a full-library --dry-run.

    Args:
        key_records (dict): from record_album_key.

    Returns:
        list: type 'album-collision' report rows, one per colliding
            (identity, key), sorted by path. Always 'flagged'; never read
            by --file-list.
    """
    rows = []
    for artist_identity in sorted(key_records):
        for (year, title), entries in key_records[artist_identity].items():
            distinct_paths = sorted({entry['album_path'] for entry in entries})
            if len(distinct_paths) < 2:
                continue
            first = min(entries, key=lambda entry: entry['album_path'])
            basenames = '; '.join(sorted({entry['basename'] for entry in entries}))
            rows.append({
                'type': 'album-collision',
                'path': first['album_path'],
                'super_genre': first['super_genre'],
                'genre_folder': first['genre_folder'],
                'genre_tag': '',
                'album_tag': f"[{year}] {title}",
                'date_tag': '',
                'artist': artist_identity,
                'album_artist': '',
                'grouping': '',
                'status': 'flagged',
                'flag_reason': (
                    f"artist '{artist_identity}': {len(distinct_paths)} album folders "
                    f"resolve to '[{year}] {title}': {basenames}"
                ),
                'new_super_genre': '',
                'new_genre_folder': '',
                'new_grouping': '',
                'new_artist': '',
                'new_albumartist': '',
                'new_album': '',
                'new_path': '',
            })
    return sorted(rows, key=lambda row: row['path'])

################################################################################
### Report
################################################################################

def classify_album_from_tags(album_path, popular_path, track_tags, scan, root_dir, schema):
    """
    Classify one album from an in-memory list of track tag dicts (no FLAC
    is opened here). Returns the same bundle _analyze_one_album_for_report
    returns.

    The dry-run passes the tags as read from disk; a live run passes the
    tags with leading/trailing whitespace already trimmed, so the
    naming-only-rename decision is made against what the album will be
    once its tag edits are saved.
    """
    genre_values = [track['genre'] for track in track_tags]
    artist_reasons, non_conforming, effective_values = check_album_artist(popular_path, track_tags)
    album_artist = '; '.join(sorted(value for value in effective_values if value))

    album_reasons, album_key, rename_needed = check_album_naming(popular_path, track_tags)
    album_tag = '; '.join(sorted({t['album'] for t in track_tags if t['album']}))
    date_tag = '; '.join(sorted({t['date'] for t in track_tags if t['date']}))
    new_album = f"[{album_key[0]}] {album_key[1]}" if album_key else ''

    disc_result = analyze_disc_track(
        build_disc_track_input(album_path, track_tags, subfolders=scan.subfolders)
    )
    cue_reasons = check_cue_log(
        album_path, track_tags, disc_result.disc_labels, cue_log_by_dir=scan.cue_log_by_dir
    )
    discnumber_observed = '; '.join(sorted({t['discnumber'] for t in track_tags if t['discnumber']}))
    tracknumber_observed = '; '.join(sorted({t['tracknumber'] for t in track_tags if t['tracknumber']}))

    row = classify_album(
        root_dir, popular_path, genre_values, schema,
        artist_reasons=artist_reasons, album_reasons=album_reasons,
        album_artist=album_artist, album_tag=album_tag, date_tag=date_tag,
        new_album=new_album, rename_needed=rename_needed,
        disc_reasons=disc_result.flag_reasons, cue_reasons=cue_reasons,
        discnumber_observed=discnumber_observed, tracknumber_observed=tracknumber_observed,
    )
    artist_identity = next(iter(effective_values)) if len(effective_values) == 1 else None
    return {
        'row': row,
        'needs_padding': disc_result.needs_padding,
        'artist_folder': (popular_path, non_conforming, effective_values),
        'album_key': (artist_identity, popular_path, album_key),
    }


def _analyze_one_album_for_report(album_path, root_dir, schema):
    """
    Per-album analysis for the popular --dry-run report. Returns a bundle
    dict, or None when the album has no readable FLAC or cannot be
    decomposed. Never raises -- safe to run on a thread pool.
    """
    sample_path, track_tags, scan = collect_album_tracks(album_path)
    if sample_path is None:
        return None
    popular_path = decompose_popular_track_path(sample_path, root_dir)
    if popular_path is None:
        return None
    return classify_album_from_tags(album_path, popular_path, track_tags, scan, root_dir, schema)


def build_popular_report(scan_dir, root_dir, schema, albums=None, jobs=1):
    """
    Build the full popular dry-run report: structural genre-folder rows,
    one row per album (GENRE + ARTIST/ALBUMARTIST + ALBUM-naming checks),
    one row per disallowed Grouping folder, one row per non-compliant
    Artist folder (whose albums do not all resolve to the folder's own
    name), and one row per (artist, "[YYYY] Title") that more than one
    album folder resolves to. The same Artist folder name may sit at more
    than one path in the tree; that is allowed and not flagged.

    scan_dir is only where the check looks (so pointing --dir at a
    subfolder scopes it to that subtree); every path in the report is
    still resolved relative to root_dir, the true library root, so a
    scoped run reports the same values a root-level run would.

    Album folders are walked once here (unless albums is given, e.g. a
    --scope-file's already-resolved list -- see run_dry_run/run_live);
    that one list feeds the per-album GENRE, ARTIST, and ALBUM-naming
    checks, the structural Grouping check, and the DATE + ALBUM uniqueness
    check. A scoped albums list means the Grouping/Artist-folder/collision
    checks below only see problems among those specific albums, not the
    whole library -- the same trade-off --scope-file documents.

    Args:
        scan_dir (str): The directory being checked (--dir). Only used for
            the genre-folder structural check (cheap: a couple of
            directory listings, not a walk) and to walk for album folders
            when albums is not given.
        root_dir (str): The library root (see resolve_library_root).
        schema (LibrarySchema): The popular schema.
        albums (list or None): Pre-resolved album folder paths to check,
            skipping the walk over scan_dir (e.g. from a --scope-file).
            None (the default) walks scan_dir as before.

    Returns:
        list: Report row dicts, keyed by POPULAR_REPORT_FIELDNAMES.
    """
    rows = find_genre_folder_problems(scan_dir, root_dir, schema)

    if albums is None:
        albums = find_album_folders(scan_dir)
    logger.info(f"Found {len(albums)} album(s); reading their tags...")

    results = map_albums(
        albums, lambda album: _analyze_one_album_for_report(album, root_dir, schema),
        jobs=jobs, desc="Checking albums", milestone_every=ALBUM_MILESTONE_INTERVAL,
        milestone_logger=logger,
    )

    folder_records = {}
    key_records = {}
    padding_count = 0
    for bundle in results:
        if bundle is None:
            continue
        rows.append(bundle['row'])
        if bundle['needs_padding']:
            padding_count += 1
        popular_path, non_conforming, effective_values = bundle['artist_folder']
        record_artist_folder(folder_records, root_dir, popular_path, non_conforming, effective_values)
        artist_identity, key_popular_path, album_key = bundle['album_key']
        record_album_key(key_records, artist_identity, key_popular_path, album_key)

    if padding_count:
        logger.info(
            f"{padding_count} album(s) have unpadded track numbers -- not written to "
            f"the report (a live run pads them; other problems, if any, still are)."
        )

    rows.extend(find_disallowed_groupings(albums, root_dir, schema))
    rows.extend(find_artist_folder_problems(folder_records))
    rows.extend(find_album_name_collisions(key_records))
    return rows


def write_popular_report(rows, output_path):
    """Write the combined popular dry-run report CSV."""
    with open(output_path, 'w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.DictWriter(handle, fieldnames=POPULAR_REPORT_FIELDNAMES, extrasaction='ignore')
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, '') for key in POPULAR_REPORT_FIELDNAMES})

################################################################################
### Apply
################################################################################

def read_popular_file_list(file_list_path):
    """
    Read a popular report CSV back and return the rows eligible for apply
    (status == 'planned' only), with every column intact.

    Unlike standardize.read_rename_list, this keeps the full row rather
    than a bare rename pair: applying a genre move, a Grouping rename, or
    an artist retag needs super_genre/genre_folder/artist/new_grouping/
    new_path/new_artist/new_albumartist, not just path/original_name/new_name.

    Args:
        file_list_path (str): Path to a popular report CSV.

    Returns:
        list: Full-column row dicts for every 'planned' row.
    """
    rows = []
    with open(file_list_path, 'r', encoding='utf-8-sig') as csvfile:
        reader = csv.DictReader(csvfile)
        for row in reader:
            status = (row.get('status') or '').strip()
            if status != 'planned':
                continue
            path = (row.get('path') or '').strip()
            row_type = (row.get('type') or '').strip()
            if not path or not row_type:
                continue
            rows.append({key: (row.get(key) or '').strip() for key in POPULAR_REPORT_FIELDNAMES})
    return rows


def read_scoped_album_paths(file_list_path):
    """
    Read a popular report CSV (any status, any row type) and return the
    unique 'path' values it lists, for --scope-file.

    Every row type's path is a valid scan root: an 'album' row's path is
    an album folder itself; a 'grouping-folder' or 'artist-folder' row's
    path is an ancestor that can hold more than one album folder; an
    'album-collision' row's path is one of the colliding album folders.
    find_album_folders_under_paths resolves each into actual album
    folders, so this just needs to gather the raw list.

    Args:
        file_list_path (str): Path to a popular report CSV.

    Returns:
        list: Unique, non-empty path strings, in the order first seen.
    """
    seen = []
    with open(file_list_path, 'r', encoding='utf-8-sig') as csvfile:
        reader = csv.DictReader(csvfile)
        for row in reader:
            path = (row.get('path') or '').strip()
            if path and path not in seen:
                seen.append(path)
    return seen


def find_album_folders_under_paths(paths):
    """
    Resolve --scope-file's raw path list into actual album folders: walk
    each path with find_album_folders_quiet (which already handles a path
    that is itself an album folder, or an ancestor holding one or more),
    and union the results into one deduplicated, sorted list.

    Progress is reported once, over this list of paths (typically a few
    hundred), not once per path -- find_album_folders's own "Finding
    albums" bar is right for one big walk, but calling it once per scoped
    path would print a separate, near-instant bar for every single one.

    A path that no longer exists (already fixed and renamed away by an
    earlier run) contributes nothing -- a walk over a missing directory
    just finds no folders, not an error, since a --scope-file is expected
    to go stale as the library gets cleaned up.

    Args:
        paths (list): Raw path strings, e.g. from read_scoped_album_paths.

    Returns:
        list: Deduplicated, sorted album folder paths.
    """
    albums = set()
    for index, path in enumerate(tqdm(paths, desc="Finding albums", unit="path"), start=1):
        albums.update(find_album_folders_quiet(path))
        if index % ALBUM_MILESTONE_INTERVAL == 0:
            logger.info(f"Resolved {index} of {len(paths)} scoped path(s) so far...")
    return sorted(albums)


def cleanup_empty_ancestors(start_dir, root_dir):
    """
    Walk upward from start_dir, removing a folder that is empty (a lone
    .DS_Store counts as empty: delete the file, then the directory), until
    hitting a non-empty folder, root_dir itself, or a Super-Genre-level
    folder (library_scope_depth <= 1) -- a Super-Genre folder is never
    removed, even when empty.

    Called after a genre move (from the vacated album's old parent
    directory) and after a Grouping-folder merge (from the now-possibly-
    empty source folder), so a structural flagged folder like an invalid
    genre name disappears on its own once every album under it has moved
    out, with no special-cased "delete this row's folder" logic needed.

    Args:
        start_dir (str): Folder to start checking from.
        root_dir (str): The library root (see resolve_library_root).
    """
    current = os.path.abspath(start_dir)
    root_dir = os.path.abspath(root_dir)
    while True:
        if not os.path.isdir(current) or current == root_dir:
            return
        if library_scope_depth(current, root_dir) <= 1:
            return
        try:
            entries = os.listdir(current)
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
            os.rmdir(current)
        except OSError:
            return
        current = parent


def apply_genre_move(row, root_dir):
    """
    Apply one 'album' planned row: move row['path'] to row['new_path'],
    creating the destination's parent chain, then clean up any folder left
    empty behind it. When new_path only changes the basename (a naming-only
    rename_needed row from check_album_naming/classify_album), this is a
    plain os.rename in place -- no assumption here that Super-Genre/Genre
    changed.

    A destination that already exists is refused unless it is the same
    filesystem object as the source (a case-only difference on a
    case-insensitive share), in which case the move goes through
    utils.rename_case_only instead.

    Args:
        row (dict): A planned type='album' row (needs path, new_path).
        root_dir (str): The library root, passed through to
            cleanup_empty_ancestors as its Super-Genre boundary.

    Returns:
        list: Error messages (empty on full success).
    """
    src = row['path']
    dest = row.get('new_path') or ''
    if not dest:
        return [f"{src}: no new_path to apply"]
    if not os.path.isdir(src):
        return [f"missing source: {src}"]
    if os.path.abspath(src) == os.path.abspath(dest):
        return []

    if os.path.exists(dest):
        if not same_fs_object(src, dest):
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


def apply_grouping_rename(row, root_dir, schema):
    """
    Apply one 'grouping-folder' planned row: rename the Grouping folder at
    row['path'] to new_grouping, or, if that name already exists as a
    sibling, merge its albums into the existing folder.

    The destination's parent (the Artist folder) is reconstructed from the
    row's own super_genre/genre_folder/artist columns
    (root_dir/super_genre/genre_folder/artist), not
    os.path.dirname(row['path']) -- a nested Grouping (e.g. "Live/1960s")
    sits two folder levels below Artist, so dirname(path) would land
    inside "Live" instead of at the Artist folder.

    - Destination doesn't exist: plain rename (also collapses a nested
      source into one flat folder in a single move).
    - Destination is the same filesystem object (a case-only difference on
      a case-insensitive share): utils.rename_case_only.
    - Destination exists as a different real folder: merge -- move every
      child of the source into it one at a time. A child whose name
      already exists at the destination is left in place and reported,
      without aborting the rest. A stray .DS_Store in the source is
      deleted rather than moved. The emptied source is then removed by
      cleanup_empty_ancestors.

    Args:
        row (dict): A planned type='grouping-folder' row (needs path,
            super_genre, genre_folder, artist, and new_grouping and/or
            new_path).
        root_dir (str): The library root.
        schema (LibrarySchema): The popular schema, to reject a
            new_grouping that isn't on the allowed list.

    Returns:
        list: Error messages (empty on full success).
    """
    src = row['path']
    new_grouping = (row.get('new_grouping') or '').strip()
    new_path = (row.get('new_path') or '').strip()

    if new_grouping and new_grouping not in schema.allowed_groupings:
        return [f"{src}: new_grouping '{new_grouping}' is not an allowed grouping"]
    if not new_path:
        if not new_grouping:
            return [f"{src}: no new_grouping or new_path to apply"]
        artist_path = os.path.join(root_dir, row['super_genre'], row['genre_folder'], row['artist'])
        new_path = os.path.join(artist_path, new_grouping)

    if not os.path.isdir(src):
        return [f"missing source: {src}"]
    if os.path.abspath(src) == os.path.abspath(new_path):
        return []

    if not os.path.exists(new_path):
        try:
            os.rename(src, new_path)
        except OSError as e:
            return [f"{src} -> {new_path}: {e}"]
        # A nested source ("Live/1960s") leaves its now-empty intermediate
        # folder ("Live") behind; a flat source's parent is the Artist
        # folder, which still holds new_path so cleanup no-ops there.
        cleanup_empty_ancestors(os.path.dirname(src), root_dir)
        return []

    if same_fs_object(src, new_path):
        return rename_case_only(src, new_path)

    if not os.path.isdir(new_path):
        return [f"destination already exists and is not a folder: {new_path}"]

    errors = []
    for child in sorted(os.listdir(src)):
        child_src = os.path.join(src, child)
        if child == DS_STORE:
            try:
                os.remove(child_src)
            except OSError as e:
                errors.append(f"{child_src}: {e}")
            continue
        child_dest = os.path.join(new_path, child)
        if os.path.exists(child_dest):
            errors.append(f"cannot merge, already exists at destination: {child_dest}")
            continue
        try:
            os.rename(child_src, child_dest)
        except OSError as e:
            errors.append(f"{child_src} -> {child_dest}: {e}")

    cleanup_empty_ancestors(src, root_dir)
    return errors


def apply_artist_retag(row, root_dir):
    """
    Apply one planned 'album' row that carries new_artist or
    new_albumartist: rewrite ARTIST / ALBUMARTIST on every FLAC under
    row['path'] in place (including Disc N folders). Never moves or
    renames anything; a tag edit does not change the audio checksum, so
    catalog rows survive. See plan-standardize-artist-apply.md section 4.3.

    - new_artist set -> single-artist fix: set ARTIST to new_artist on
      every track (a ';'-joined value becomes multiple ARTIST values) and
      remove any ALBUMARTIST / ALBUM ARTIST tag.
    - new_albumartist set -> compilation fix: set ALBUMARTIST to
      new_albumartist on every track; leave ARTIST alone.
    - both set, or neither -> error, nothing written.

    Args:
        row (dict): A planned type='album' row with new_artist or
            new_albumartist (and no new_path).
        root_dir (str): Unused; kept for signature parity with
            apply_genre_move.

    Returns:
        list: Error messages (empty on full success).
    """
    src = row['path']
    new_artist = (row.get('new_artist') or '').strip()
    new_albumartist = (row.get('new_albumartist') or '').strip()

    if new_artist and new_albumartist:
        return [f"{src}: fill only one of new_artist / new_albumartist, not both"]
    if not new_artist and not new_albumartist:
        return [f"{src}: no new_artist or new_albumartist to apply"]
    if not os.path.isdir(src):
        return [f"missing source: {src}"]

    if new_artist:
        artist_values = [normalize_nfc(part.strip()) for part in new_artist.split(';') if part.strip()]
    else:
        album_artist_value = normalize_nfc(new_albumartist)

    flac_paths = sorted(
        os.path.join(dirpath, name)
        for dirpath, _dirnames, filenames in os.walk(src)
        for name in filenames
        if name.lower().endswith('.flac')
    )
    errors = []
    changed = 0
    for index, path in enumerate(tqdm(flac_paths, desc="Retagging artist", unit="file"), start=1):
        try:
            audio = FLAC(path)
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
                f"Retagged {index} of {len(flac_paths)} file(s) under {src} "
                f"({changed} changed, {len(errors)} error(s))..."
            )
    return errors


def _stage_whitespace_trims(audio, clean_identity, clean_album):
    """
    Trim leading/trailing whitespace on an open FLAC's ARTIST/ALBUMARTIST
    (when clean_identity) and/or ALBUM (when clean_album) tag values in
    place. Does not save. Returns True if anything changed.
    """
    if audio.tags is None:
        return False
    labels = []
    if clean_identity:
        labels.extend(['artist', 'albumartist', 'album artist'])
    if clean_album:
        labels.append('album')
    lower_map = {key.lower(): key for key in audio.tags.keys()}
    changed = False
    for label in labels:
        key = lower_map.get(label)
        if not key:
            continue
        values = list(audio.tags[key])
        cleaned = [strip_whitespace_defect(value) for value in values]
        if cleaned != values:
            audio[key] = cleaned
            changed = True
    return changed


def apply_tag_whitespace_cleanup(album_path, clean_identity, clean_album):
    """
    Rewrite ARTIST, ALBUMARTIST, and/or ALBUM tags on every FLAC under
    album_path with any leading/trailing whitespace trimmed
    (_stage_whitespace_trims), one open+save per file that actually needs
    a change.

    Args:
        album_path (str): Album folder to walk (includes Disc N children).
        clean_identity (bool): Whether to clean ARTIST and ALBUMARTIST.
        clean_album (bool): Whether to clean ALBUM.

    Returns:
        list: Error messages (empty on full success).
    """
    if not (clean_identity or clean_album):
        return []

    flac_paths = sorted(
        os.path.join(dirpath, name)
        for dirpath, _dirnames, filenames in os.walk(album_path)
        for name in filenames
        if name.lower().endswith('.flac')
    )
    errors = []
    for path in flac_paths:
        try:
            audio = FLAC(path)
        except Exception as e:
            errors.append(f"{path}: failed to open ({e})")
            continue
        if _stage_whitespace_trims(audio, clean_identity, clean_album):
            try:
                audio.save()
            except Exception as e:
                errors.append(f"{path}: failed to write ({e})")
    return errors


def _decide_whitespace_trims(popular_path, track_tags):
    """
    Whether an album's ARTIST/ALBUMARTIST (together) and/or ALBUM tags
    should have leading/trailing whitespace trimmed on a live run.

    ARTIST/ALBUMARTIST are trimmed only when doing so -- with the Artist
    folder's own name simulated as trimmed too -- leaves the album fully
    conformant to one of check_album_artist's two shapes. ALBUM is trimmed
    whenever any track's ALBUM value has a stray edge space, independent of
    any other problem. See apply_live_whitespace_cleanup's docstring for
    the full reasoning.

    Returns:
        tuple: (clean_identity, clean_album, non_conforming). non_conforming
            is check_album_artist's real (not simulated) result, for the
            Artist-folder-rename decision.
    """
    if popular_path.artist is None:
        return False, any(has_untrimmed_whitespace(t['album']) for t in track_tags), False

    artist_reasons, non_conforming, _effective = check_album_artist(popular_path, track_tags)
    clean_identity = False
    if artist_reasons:
        simulated_path = dataclasses.replace(
            popular_path, artist=strip_whitespace_defect(popular_path.artist)
        )
        simulated_tags = [
            {**track, 'artist': strip_whitespace_defect(track['artist']),
             'album_artist': strip_whitespace_defect(track['album_artist'])}
            for track in track_tags
        ]
        simulated_reasons, _, _ = check_album_artist(simulated_path, simulated_tags)
        clean_identity = not simulated_reasons

    clean_album = any(has_untrimmed_whitespace(track['album']) for track in track_tags)
    return clean_identity, clean_album, non_conforming


def process_album_live(album_path, root_dir, schema):
    """
    Read one album once, then in a single open+save per FLAC apply the
    whitespace trims and the disc/track tag edits together, then the
    folder-level renames (CUE/LOG, subfolder deletions, disc folders).
    This is the first of run_live's two passes -- it replaces the former
    separate "clean whitespace" and "fix disc/track/CUE" passes; the
    naming-only album rename is still decided by a fresh
    build_popular_report re-read afterward. Never raises.

    Returns:
        dict or None: {'errors', 'folder_path', 'non_conforming', 'counts'}
            -- folder_path is the album's Artist folder (for the
            Artist-folder-whitespace rename the caller does), or None when
            the album has no artist folder / no readable FLAC.
    """
    sample_path, track_tags, scan = collect_album_tracks(album_path, keep_audio=True)
    if sample_path is None:
        return None
    popular_path = decompose_popular_track_path(sample_path, root_dir)
    if popular_path is None:
        return None

    clean_identity, clean_album, non_conforming = _decide_whitespace_trims(popular_path, track_tags)

    disc_result = analyze_disc_track(
        build_disc_track_input(album_path, track_tags, subfolders=scan.subfolders)
    )
    plan = disc_result.plan
    # A blocked album's disc folders still get their own safe rename below
    # (padding / trailing-text fixes -- never the ambiguous "combined
    # disc" case), so the CUE name should use each folder's *post-rename*
    # name, not its current one.
    rename_map = dict(plan.disc_folder_renames)
    cue_labels = (
        {name: rename_map.get(name, name) for name in disc_result.disc_labels}
        if plan.blocked else disc_result.disc_labels
    )
    trimmed_title = single_album_value([
        {**t, 'album': strip_whitespace_defect(t['album'])} for t in track_tags
    ]) if clean_album else single_album_value(track_tags)
    cue_result = plan_cue_log(
        album_path, trimmed_title, cue_labels,
        flag_unresolved_title=False, cue_log_by_dir=scan.cue_log_by_dir,
    )

    errors = []
    counts = Counter()

    errors.extend(_apply_album_tag_edits(
        track_tags, plan, tier1_only=plan.blocked,
        clean_identity=clean_identity, clean_album=clean_album,
    ))

    if cue_result.renames:
        errors.extend(apply_cue_log(cue_result.renames))
        counts['cue_renamed'] += len(cue_result.renames)
    counts['cue_flagged'] += len(cue_result.flags)

    # Disc-folder renames (padding, or a subtitle/date-range/annotation
    # stripped) are safe even on a blocked album: plan.disc_folder_renames
    # never includes a folder whose trailing text might itself be another
    # disc number ("Disc 1 - 2") -- that sits in plan.manual_subfolders,
    # untouched either way. Only the non-disc subfolder deletion waits for
    # whatever else is blocking the album.
    if plan.disc_folder_renames:
        errors.extend(apply_disc_folder_renames(album_path, plan))
        counts['discs_renamed'] += len(plan.disc_folder_renames)
        for old_name, dropped in plan.removed_disc_text:
            logger.warning(
                f"{album_path}: renamed disc folder '{old_name}', dropped text '{dropped}'"
            )
    if not plan.blocked and plan.subfolder_deletions:
        errors.extend(apply_subfolder_deletions(album_path, plan))
        counts['subfolders_deleted'] += len(plan.subfolder_deletions)

    if plan.pad_targets or plan.tag_targets or plan.disc_folder_renames \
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


def _apply_album_tag_edits(track_tags, plan, tier1_only, clean_identity, clean_album):
    """
    Apply the whitespace trims and the disc/track pad_targets (always)
    plus tag_targets (unless tier1_only) to each track's already-open FLAC
    (from collect_album_tracks(keep_audio=True)), save once per changed
    file, and rename the track file to its final TRACKNUMBER. One open per
    FLAC for the whole live run (was one to read + one to write per
    whitespace pass + per disc/track pass).
    """
    targets = {}
    for path, padded in plan.pad_targets.items():
        targets.setdefault(path, {})['tracknumber'] = padded
    if not tier1_only:
        for path, values in plan.tag_targets.items():
            targets.setdefault(path, {}).update(values)

    need_ws = clean_identity or clean_album
    errors = []
    for track in track_tags:
        path = track['full_path']
        file_targets = targets.get(path, {})
        if not file_targets and not need_ws:
            continue
        audio = track.get('audio')
        if audio is None:
            try:
                audio = FLAC(path)
            except Exception as e:
                errors.append(f"{path}: failed to open ({e})")
                continue

        changed = _stage_whitespace_trims(audio, clean_identity, clean_album)
        if 'discnumber' in file_targets and _stage_disc_number(audio, file_targets['discnumber']):
            changed = True
        final_tn = file_targets.get('tracknumber')
        if final_tn and _stage_track_number(audio, final_tn):
            changed = True

        if changed:
            try:
                audio.save()
            except Exception as e:
                errors.append(f"{path}: failed to save ({e})")
                continue
        if final_tn:
            rename_error = _rename_track_file(path, final_tn)
            if rename_error:
                errors.append(rename_error)
    return errors


def apply_live_whitespace_cleanup(scan_dir, root_dir, albums=None, jobs=1):
    """
    Live-mode leading/trailing whitespace cleanup: for every album under
    scan_dir, rewrite ARTIST/ALBUMARTIST (together) and/or ALBUM tags to
    their trimmed form when doing so is safe, then rename any Artist folder
    whose only problem, across every album inside it, is leading/trailing
    whitespace on its own name.

    ARTIST/ALBUMARTIST are cleaned only when doing so -- together with the
    Artist folder's own name, if that also needs trimming -- would make
    the album fully conform to one of the two shapes check_album_artist
    requires (single-artist or compilation). The folder's own whitespace
    is simulated as cleaned too (rather than excluded outright) because
    the shape check compares tag to folder by exact string equality: if
    both currently carry the identical defect (the same stray leading or
    trailing space), cleaning only the tag would make it stop matching the
    still-dirty folder and manufacture a new, spurious shape mismatch.
    Whether the folder actually gets renamed to match is decided
    independently below, from every album's real (not simulated)
    non_conforming; the two operations don't depend on each other's
    outcome, but this keeps a shared-defect case from blocking the tag
    half of the fix. Anything else wrong with the identity (a genuine
    shape ambiguity) is left for --file-list, exactly as before: cleaning
    whitespace never happens if it wouldn't leave the row fully
    conformant, since which of the two shapes applies is not this
    function's call to make.

    ALBUM is cleaned whenever any track's ALBUM value has leading/trailing
    whitespace, independent of any other problem the album might have (a
    defective DATE tag, say) -- trimming a title is a simple,
    self-contained fix with no "which shape" ambiguity. If cleaning ALBUM
    means a folder rename is now derivable, that isn't applied here: this
    function only rewrites tags. The caller re-derives the report fresh
    afterward, so a newly-derivable rename is picked up and applied by the
    normal naming-only-rename path in the same run.

    An Artist folder is renamed only when every album inside it already
    resolves to the folder's own name (no artist-identity problem
    anywhere in it) -- the same condition find_artist_folder_problems
    itself checks -- and its own basename has leading/trailing whitespace.
    No tag is read or written for this; it's a plain folder rename via
    apply_genre_move, reusing its existing same-object / already-exists
    handling.

    Args:
        scan_dir (str): Directory to walk (may be scoped, like --dir).
            Ignored when albums is given.
        root_dir (str): The library root.
        albums (list or None): Pre-resolved album folder paths to clean,
            skipping the walk over scan_dir (e.g. from a --scope-file).
            None (the default) walks scan_dir as before.

    Returns:
        list: Error messages (empty on full success).
    """
    if albums is None:
        albums = find_album_folders(scan_dir)

    def clean_one(album_path):
        sample_path, track_tags, _scan = collect_album_tracks(album_path)
        if sample_path is None:
            return [], None, False
        popular_path = decompose_popular_track_path(sample_path, root_dir)
        if popular_path is None or popular_path.artist is None:
            return [], None, False

        clean_identity, clean_album, non_conforming = _decide_whitespace_trims(
            popular_path, track_tags
        )
        folder_path = os.path.join(
            root_dir, popular_path.super_genre, *popular_path.genre_segments, popular_path.artist,
        )

        album_errors = []
        if clean_identity or clean_album:
            album_errors = apply_tag_whitespace_cleanup(album_path, clean_identity, clean_album)
        return album_errors, folder_path, non_conforming

    results = map_albums(
        albums, clean_one, jobs=jobs, desc="Cleaning whitespace",
        milestone_every=ALBUM_MILESTONE_INTERVAL, milestone_logger=logger,
    )

    errors = []
    artist_folder_conforming = {}
    for album_errors, folder_path, non_conforming in results:
        errors.extend(album_errors)
        if folder_path is None:
            continue
        artist_folder_conforming[folder_path] = (
            artist_folder_conforming.get(folder_path, True) and not non_conforming
        )

    for folder_path, conforming in artist_folder_conforming.items():
        if not conforming:
            continue
        basename = os.path.basename(folder_path)
        if not has_untrimmed_whitespace(basename):
            continue
        new_path = os.path.join(os.path.dirname(folder_path), strip_whitespace_defect(basename))
        errors.extend(apply_genre_move({'path': folder_path, 'new_path': new_path}, root_dir))

    return errors


def apply_popular_rows(rows, root_dir, schema):
    """
    Apply planned popular rows in this order: artist retags (in-place tag
    writes), then album moves/renames (folder moves -- a genre move, a
    naming-only rename, or both combined into one destination), then
    Grouping-folder renames/merges.

    A planned 'album' row is an artist retag when it carries new_artist /
    new_albumartist, or a move/rename when it carries new_path. A row with
    both is an error (re-run --dry-run and apply them in separate rounds).
    Album moves/renames run before Grouping renames so that if a Grouping-folder
    row's Artist folder also moved as part of a genre fix in this same
    batch, the rename fails cleanly with "missing source" instead of
    landing somewhere wrong.

    'artist-folder' and 'album-collision' rows are never applyable: those
    checks never emit a 'planned' status, so a hand-edited one falls into
    the "unknown type" error path below -- there is no automatic fix for
    either.

    Args:
        rows (list): Planned rows from read_popular_file_list.
        root_dir (str): The library root.
        schema (LibrarySchema): The popular schema.

    Returns:
        list: Error messages (empty on full success).
    """
    errors = []
    grouping_rows = [r for r in rows if r['type'] == 'grouping-folder']

    retag_rows, move_rows = [], []
    for row in (r for r in rows if r['type'] == 'album'):
        has_move = bool((row.get('new_path') or '').strip())
        has_retag = bool(
            (row.get('new_artist') or '').strip() or (row.get('new_albumartist') or '').strip()
        )
        if has_move and has_retag:
            errors.append(
                f"{row['path']}: a row cannot be both an album move/rename and an "
                f"artist retag; re-run --dry-run and apply them in separate rounds"
            )
        elif has_retag:
            retag_rows.append(row)
        elif has_move:
            move_rows.append(row)
        else:
            errors.append(f"{row['path']}: planned album row with nothing to apply")

    for index, row in enumerate(tqdm(retag_rows, desc="Applying artist retags", unit="album"), start=1):
        errors.extend(apply_artist_retag(row, root_dir))
        if index % ALBUM_MILESTONE_INTERVAL == 0:
            logger.info(f"Applied {index} of {len(retag_rows)} artist retag(s) so far ({len(errors)} error(s))...")

    for index, row in enumerate(tqdm(move_rows, desc="Applying album moves/renames", unit="album"), start=1):
        errors.extend(apply_genre_move(row, root_dir))
        if index % ALBUM_MILESTONE_INTERVAL == 0:
            logger.info(f"Applied {index} of {len(move_rows)} album move(s)/rename(s) so far ({len(errors)} error(s))...")

    for index, row in enumerate(tqdm(grouping_rows, desc="Applying grouping renames", unit="folder"), start=1):
        errors.extend(apply_grouping_rename(row, root_dir, schema))
        if index % ALBUM_MILESTONE_INTERVAL == 0:
            logger.info(f"Applied {index} of {len(grouping_rows)} grouping rename(s) so far ({len(errors)} error(s))...")

    unknown = [r for r in rows if r['type'] not in ('album', 'grouping-folder')]
    for row in unknown:
        errors.append(f"unknown type {row['type']!r}: {row['path']}")

    return errors

################################################################################
### Run
################################################################################

def _resolve_popular_albums(args, scan_dir):
    """
    The album folder list for a popular run: from --scope-file, then
    --album-list, else discovered under scan_dir. Writes --album-list-out
    when set.
    """
    scope_file = getattr(args, 'scope_file', None)
    if scope_file:
        scoped_paths = read_scoped_album_paths(scope_file)
        albums = find_album_folders_under_paths(scoped_paths)
        logger.info(
            f"--scope-file {scope_file}: {len(scoped_paths)} path(s) resolved to "
            f"{len(albums)} album(s); skipping the full walk of {scan_dir}."
        )
    elif getattr(args, 'album_list', None):
        albums = load_album_list(args.album_list)
        logger.info(
            f"--album-list {args.album_list}: {len(albums)} album folder(s); skipping discovery."
        )
    else:
        albums = find_album_folders(scan_dir)

    out = getattr(args, 'album_list_out', None)
    if out:
        write_album_list(out, albums)
        logger.info(f"Wrote {len(albums)} album folder path(s) to {out}.")
    return albums


def run_dry_run(args):
    """
    Entry point for `standardize --library-type popular --dry-run`.

    Writes the combined report (structural genre-folder rows, per-album
    GENRE + ARTIST/ALBUMARTIST + ALBUM-naming rows, disallowed-Grouping-
    folder rows, non-compliant Artist-folder rows, and album-collision
    rows) to --output-file. Albums that are already filed correctly
    ('skipped') are counted in the summary but left out of the report, so
    the file holds only rows that need a decision.

    --scope-file, if given, replaces the walk over --dir with the album
    folders found under the unique paths listed in that CSV (typically a
    previous --dry-run report you're re-checking after fixing some of it)
    -- see read_scoped_album_paths / find_album_folders_under_paths. On a
    large library where only a small, shrinking fraction of albums still
    need attention, walking and re-opening every FLAC in the whole tree
    each time is most of the cost; this skips straight to the albums that
    matter. The genre-folder structural check still covers all of --dir
    (it's a couple of directory listings, not a walk, so it isn't the
    slow part) -- only the album-level checks are scoped. Because Grouping/
    Artist-folder/collision problems are only visible among the albums
    actually walked this run, a scoped run can't surface a new one
    somewhere else in the library; run an occasional unscoped --dry-run
    for that.

    Args:
        args (argparse.Namespace): Parsed arguments (dir, dry_run,
            output_file, file_list, scope_file).

    Raises:
        ValueError: If --dry-run/--dir/--output-file are missing,
            --file-list is also given, or --scope-file doesn't exist.
    """
    if getattr(args, 'file_list', None):
        raise ValueError("Do not combine --dry-run with --file-list; dry-run writes the report.")
    if not args.dry_run:
        raise ValueError("standardize --library-type popular requires --dry-run or --file-list.")
    if not args.dir:
        raise ValueError("--dir is required for --dry-run.")
    if not args.output_file:
        raise ValueError("--output-file is required when using --dry-run.")

    scope_file = getattr(args, 'scope_file', None)
    if scope_file and not os.path.isfile(scope_file):
        raise ValueError(f"--scope-file not found: {scope_file}")

    schema = get_schema('popular')
    root_dir = resolve_library_root(args.dir, schema)
    if os.path.abspath(args.dir) != root_dir:
        logger.info(f"--dir is inside the library; treating '{root_dir}' as the library root.")

    jobs = getattr(args, 'jobs', 1) or 1
    albums = _resolve_popular_albums(args, args.dir)

    logger.info(f"Checking {args.dir}...")
    rows = build_popular_report(args.dir, root_dir, schema, albums=albums, jobs=jobs)

    report_rows = [r for r in rows if r.get('status') != 'skipped']
    write_popular_report(report_rows, args.output_file)

    album_rows = [r for r in rows if r['type'] == 'album']
    skipped = sum(1 for r in album_rows if r['status'] == 'skipped')
    planned = sum(1 for r in album_rows if r['status'] == 'planned')
    flagged = sum(1 for r in rows if r['status'] == 'flagged')
    collisions = sum(1 for r in rows if r['type'] == 'album-collision')
    logger.info(
        f"Check complete: {len(report_rows)} row(s) written to {args.output_file} "
        f"({planned} album(s) planned to move/rename, {flagged} flagged row(s) across all "
        f"row types, of which {collisions} DATE + ALBUM collision(s); "
        f"{skipped} album(s) already filed correctly, not written)."
    )


def run_apply(args):
    """
    Entry point for `standardize --library-type popular --file-list`.

    Reads the report CSV's 'planned' rows and applies them: artist retags
    (ARTIST/ALBUMARTIST rewrites) first, then album moves/renames (genre
    move, naming-only rename, or both combined), then Grouping-folder
    renames/merges.

    Args:
        args (argparse.Namespace): Parsed arguments (dir, dry_run,
            output_file, file_list).

    Raises:
        ValueError: If --file-list/--dir are missing, or --dry-run is also
            given.
        RuntimeError: If any planned row failed to apply.
    """
    if getattr(args, 'dry_run', False):
        raise ValueError("Do not combine --dry-run with --file-list; dry-run writes the report.")
    if not args.file_list:
        raise ValueError("--file-list is required.")
    if not args.dir:
        raise ValueError("--dir is required so the library root can be resolved.")

    schema = get_schema('popular')
    root_dir = resolve_library_root(args.dir, schema)
    if os.path.abspath(args.dir) != root_dir:
        logger.info(f"--dir is inside the library; treating '{root_dir}' as the library root.")

    rows = read_popular_file_list(args.file_list)
    if not rows:
        logger.info("No planned rows to apply.")
        return

    errors = apply_popular_rows(rows, root_dir, schema)
    if errors:
        for message in errors:
            logger.error(f"Error: {message}")
        raise RuntimeError(f"{len(errors)} popular apply error(s) occurred.")
    logger.info(f"Applied {len(rows)} planned change(s).")


def run_live(args):
    """
    Entry point for `standardize --library-type popular --dir X` with
    neither --dry-run nor --file-list: a one-pass live rename, mirroring
    classical's apply_plan_live.

    Two passes over the album list:

    1. process_album_live, one per album (on `--jobs` threads): read every
       FLAC once, then in a single open+save per file trim a stray
       leading/trailing space from ARTIST/ALBUMARTIST/ALBUM (when that
       alone makes the check conformant) and apply the disc/track tag
       edits -- pad TRACKNUMBER always; when the album is not blocked by a
       manual problem, set DISCNUMBER to match its folder or strip a stray
       single-disc DISCNUMBER, renumber a disc whose numbering ran on from
       the previous disc. Then the folder-level renames: CUE/LOG files to
       "<Album>.cue" / "<Album> - Disc N.cue", disc folders to canonical
       "Disc N" (trailing subtitle dropped and logged), and deletion of a
       non-disc subfolder that holds no FLAC/CUE/LOG/PDF. A folder with
       more than one .cue (or .log) is left for a human. After the pool,
       an Artist folder whose only problem across all its albums is
       leading/trailing whitespace on its own name is renamed.
    2. build_popular_report re-reads the (now-clean) tree and decides the
       naming-only album rename: an album whose folder just needs to
       become its derived "[earliest DATE] ALBUM" name, with no genre,
       grouping, artist, disc/track, or CUE problem at all -- 'planned',
       no flag_reason, and a new_path whose parent equals the current
       one. Re-reading after pass 1 is what lets an ALBUM tag cleaned
       moments ago make a rename newly derivable in the same run.

    Everything else a --dry-run would report (genre moves, artist-shape
    retags, Grouping-folder renames, anything flagged, or a rename
    combined with a genre move) is left untouched; run --dry-run and
    --file-list for those.

    A destination claimed by more than one album row -- two distinct
    folders whose ALBUM/DATE tags derive the identical "[earliest DATE]
    ALBUM" for the same artist, or the same source folder appearing more
    than once in the walk -- is never applied automatically: find_album_
    name_collisions reports this in --dry-run as an 'album-collision' row,
    but that never feeds back into the colliding rows' own status, so
    --file-list's "reviewed by a human first" assumption is exactly what
    makes it safe to leave that row alone there. A live run has no review
    step, so it must check for a contested destination itself rather than
    relying on find_album_name_collisions having already caught it, and
    skip every row that shares one -- logging which source folders are
    involved so they can be resolved by hand.

    A manual-review CSV is written to --output-file (required): the rows a
    --dry-run over the just-cleaned tree would still write -- blocked disc/
    track albums, genre moves, Grouping/Artist-folder/collision rows, and any
    contested rename skipped above -- minus the naming-only renames this run
    applied. Same format as --dry-run, so it can be edited and fed back
    through --file-list.

    --scope-file / --album-list, if given, replace the walk over --dir --
    see run_dry_run's docstring. The one gap: if pass 1 renames an Artist
    folder that a scoped album sits under, that album's now-stale path is
    skipped for the rest of *this* run rather than found under its new
    location -- benign and self-correcting.

    Args:
        args (argparse.Namespace): Parsed arguments (needs dir and
            output_file; optional scope_file, album_list, jobs).

    Raises:
        ValueError: If --dir or --output-file is missing, or --scope-file
            doesn't exist.
        RuntimeError: If any live change failed to apply.
    """
    if not args.dir:
        raise ValueError("--dir is required.")
    if not args.output_file:
        raise ValueError("--output-file is required for a live run.")

    scope_file = getattr(args, 'scope_file', None)
    if scope_file and not os.path.isfile(scope_file):
        raise ValueError(f"--scope-file not found: {scope_file}")

    schema = get_schema('popular')
    root_dir = resolve_library_root(args.dir, schema)
    if os.path.abspath(args.dir) != root_dir:
        logger.info(f"--dir is inside the library; treating '{root_dir}' as the library root.")

    jobs = getattr(args, 'jobs', 1) or 1
    # One walk of the tree (or --scope-file / --album-list). A pass-1 fix
    # renames disc subfolders and track files but never the album folder
    # itself, so this list stays valid into pass 2.
    albums = _resolve_popular_albums(args, args.dir)

    logger.info(f"Trimming tags, fixing disc/track/CUE under {args.dir}...")
    results = map_albums(
        albums, lambda a: process_album_live(a, root_dir, schema), jobs=jobs,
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
            os.path.dirname(folder_path), strip_whitespace_defect(os.path.basename(folder_path))
        )
        errors.extend(apply_genre_move({'path': folder_path, 'new_path': new_path}, root_dir))

    logger.info(
        f"Pass 1: {counts['albums']} album(s) touched -- {counts['tracks_padded']} track "
        f"number(s) padded, {counts['discs_renamed']} disc folder(s) renamed, "
        f"{counts['subfolders_deleted']} non-disc subfolder(s) deleted, "
        f"{counts['tag_edits']} DISCNUMBER/renumber edit(s), {counts['cue_renamed']} CUE/LOG "
        f"file(s) renamed ({counts['cue_flagged']} left for review), "
        f"{counts['blocked']} album(s) left partly fixed (blocked)."
    )

    # Pass 2: re-read the now-clean tree -- a newly-clean ALBUM tag can
    # make a naming-only rename derivable that wasn't a moment ago.
    logger.info(f"Checking {args.dir}...")
    rows = build_popular_report(args.dir, root_dir, schema, albums=albums, jobs=jobs)

    live_rows = [
        r for r in rows
        if r['type'] == 'album' and r['status'] == 'planned' and not r['flag_reason']
        and r['new_path'] and os.path.dirname(r['new_path']) == os.path.dirname(r['path'])
    ]

    # A destination claimed by more than one 'album' row anywhere in this
    # run (not just among live_rows -- a genre move or a combined
    # move+rename could coincidentally target the same folder too) is
    # contested and must not be applied blindly.
    target_counts = Counter(r['new_path'] for r in rows if r['type'] == 'album' and r['new_path'])

    safe_rows, skipped = [], []
    for row in live_rows:
        dest = row['new_path']
        # os.path.exists alone would misclassify a legitimate case-only
        # rename on a case-insensitive share (src and dest both "exist" as
        # the same object there) -- same_fs_object is what apply_genre_move
        # itself uses to tell that apart from a genuine collision.
        already_exists = os.path.exists(dest) and not same_fs_object(row['path'], dest)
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

    # Manual-review report: every row a --dry-run over the just-cleaned tree
    # would still write (blocked disc/track albums, genre moves, Grouping/
    # Artist/collision rows, and the contested renames just skipped), minus
    # the naming-only renames this run applied. Same format as --dry-run, so
    # it feeds straight back into --file-list. Written before the error
    # check, so a partially failed run still leaves the file.
    applied = {id(r) for r in safe_rows}
    review_rows = [
        r for r in rows
        if r.get('status') != 'skipped' and id(r) not in applied
    ]
    review_rows.sort(key=lambda r: (r['type'], r['path']))
    write_popular_report(review_rows, args.output_file)
    logger.info(
        f"{len(review_rows)} item(s) need manual review -> "
        f"{os.path.abspath(args.output_file)}"
    )

    if errors:
        for message in errors:
            logger.error(f"Error: {message}")
        raise RuntimeError(f"{len(errors)} popular live-rename error(s) occurred.")
    logger.info(f"Live standardize complete: {len(safe_rows)} album(s) renamed.")
