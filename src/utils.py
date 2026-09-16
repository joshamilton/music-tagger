################################################################################
### utils.py
### Copyright (c) 2024, Joshua J Hamilton
################################################################################

################################################################################
### Import packages
################################################################################

import argparse
import os
import logging
import re
import sys
import subprocess
import tempfile
import threading
import unicodedata
import uuid
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
import pandas as pd
import mutagen
import mutagen.flac
from mutagen.flac import FLAC
from tqdm import tqdm
import csv


################################################################################
### Define functions
################################################################################

logger = logging.getLogger(__name__)

# Progress-logging cadence: emit a milestone line every Nth track / album in
# long loops. Shared by every command that walks the library.
TRACK_MILESTONE_INTERVAL = 1000
ALBUM_MILESTONE_INTERVAL = 100

# Synology DSM auto-creates this in every folder it indexes; it holds
# NAS-internal thumbnails/metadata/EA sidecars, never library content.
EXCLUDED_DIR_NAMES = frozenset({'@eaDir'})

YEAR_PATTERN = re.compile(r'\d{4}')

def earliest_year(year_values):
    """
    Return the earliest 4-digit year string from a list of year tag
    values. Shared by classical (Year Recorded) and popular (DATE).
    """
    years = []
    for value in year_values:
        if not value:
            continue
        years.extend(YEAR_PATTERN.findall(value))
    if not years:
        return None
    return min(years)

def prune_excluded_dirs(dirnames):
    """Drop Synology system dirs from a topdown os.walk dirnames list, in place."""
    dirnames[:] = [d for d in dirnames if d not in EXCLUDED_DIR_NAMES]

def filter_excluded_dirs(names):
    """Drop Synology system dir names from an os.listdir() result."""
    return [n for n in names if n not in EXCLUDED_DIR_NAMES]

def get_repo_root():
    """
    Get the absolute path to the repository root (the parent of src/).

    Returns:
        str: Absolute path to the repository root.
    """
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def setup_logging(log_level='INFO', log_file=None):
    """
    Configure logging for the tagger CLI. Must be called exactly once, from
    tagger.py's main(), after argparse has parsed --log-level/--log-file. The
    caller is responsible for creating log_file's parent directory first.

    Every module then does logger = logging.getLogger(__name__) and logs
    through that; this function is the only place logging gets configured.

    A console handler is always attached, showing plain messages at
    log_level (matching what the tool has always printed to the shell). A
    file handler is attached whenever log_file is given, always capturing
    everything from DEBUG up with a timestamped, detailed format -- so the
    log file has the full record regardless of the requested log_level.

    Args:
        log_level (str): One of DEBUG, INFO, WARNING, ERROR, CRITICAL.
            Controls the console handler only.
        log_file (str or None): Path to the log file, or None to log to the
            console only.

    Returns:
        None
    """
    handlers = []

    console_handler = logging.StreamHandler(sys.stderr)
    console_handler.setLevel(getattr(logging, log_level.upper()))
    console_handler.setFormatter(logging.Formatter('%(message)s'))
    handlers.append(console_handler)

    if log_file is not None:
        file_handler = logging.FileHandler(log_file)
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(logging.Formatter(
            '%(asctime)s - %(name)s - %(levelname)s - %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S',
        ))
        handlers.append(file_handler)

    logging.basicConfig(level=logging.DEBUG, handlers=handlers, force=True)

def find_flac_files(search_dir):
    """
    Recursively find FLAC files under a directory, showing progress as they're found.

    Args:
        search_dir (str): Directory to search for FLAC files.

    Returns:
        list: Sorted paths of files ending in '.flac' (case-insensitive).
    """
    flac_files = []
    with tqdm(desc="Finding FLAC files", unit="file") as pbar:
        for dirpath, dirnames, filenames in os.walk(search_dir):
            prune_excluded_dirs(dirnames)
            for file in filenames:
                if file.lower().endswith('.flac'):
                    flac_files.append(os.path.join(dirpath, file))
                    pbar.update(1)
                    if len(flac_files) % TRACK_MILESTONE_INTERVAL == 0:
                        logger.info(f"Found {len(flac_files)} FLAC files so far...")
    return sorted(flac_files)

def walk_with_progress(search_dir, desc, unit="folder"):
    """
    Wrap os.walk with a live tqdm counter, so a long directory walk shows
    visible progress instead of running silently.

    Yields the same (dirpath, dirnames, filenames) tuples as os.walk,
    including the same dirnames list instance os.walk uses internally, so
    callers can still prune traversal by mutating it in place
    (dirnames[:] = ...). Synology's @eaDir is pruned here, before yielding,
    since no caller ever wants to see it.

    Args:
        search_dir (str): Directory to walk.
        desc (str): Progress bar label.
        unit (str): Progress bar unit label.

    Yields:
        tuple: (dirpath, dirnames, filenames), exactly as os.walk yields.
    """
    with tqdm(desc=desc, unit=unit) as pbar:
        for dirpath, dirnames, filenames in os.walk(search_dir):
            prune_excluded_dirs(dirnames)
            pbar.update(1)
            yield dirpath, dirnames, filenames

def run_in_pool(items, fn, *, jobs=1, desc="Processing", unit="item", milestone_every=None,
                milestone_logger=None):
    """
    Run fn(item) over every item, with a tqdm progress bar and an optional
    periodic milestone log line, returning the results in completion order.

    Shared by every command whose per-item work is network round trips with
    an idle CPU (standardize's per-album work, cleanup's per-file scan/fix)
    -- running the items on a thread pool overlaps the latency. Each item
    must be an independent unit of work with no cross-item contention. fn
    MUST NOT raise: it returns whatever the caller needs to reduce
    afterward (typically an object carrying its own error list, or a tuple
    that includes the item itself so results remain self-describing once
    threading reorders them).

    Args:
        items (list): units of work.
        fn (callable): fn(item) -> result.
        jobs (int): worker threads; <= 1 runs serially in the calling
            thread (keeps tracebacks and --pdb usable).
        desc (str): progress bar / milestone label.
        unit (str): progress bar unit label.
        milestone_every (int or None): log a milestone every N completions.
        milestone_logger (logging.Logger or None): where to log milestones.

    Returns:
        list: fn's results (completion order when threaded).
    """
    total = len(items)

    def _milestone(done):
        if milestone_every and milestone_logger and done % milestone_every == 0:
            milestone_logger.info(f"{desc}: {done} of {total} done...")

    if jobs is None or jobs <= 1:
        results = []
        for index, item in enumerate(tqdm(items, desc=desc, unit=unit), start=1):
            results.append(fn(item))
            _milestone(index)
        return results

    results = []
    lock = threading.Lock()
    done = 0
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = [pool.submit(fn, item) for item in items]
        for future in tqdm(as_completed(futures), total=total, desc=desc, unit=unit):
            results.append(future.result())
            with lock:
                done += 1
                current = done
            _milestone(current)
    return results

def map_albums(albums, fn, *, jobs=1, desc="Processing albums", milestone_every=None,
               milestone_logger=None):
    """
    run_in_pool specialized for album folders (unit="album"). See
    run_in_pool for the full contract; standardize.py is the caller.
    """
    return run_in_pool(albums, fn, jobs=jobs, desc=desc, unit="album",
                        milestone_every=milestone_every, milestone_logger=milestone_logger)

def load_album_list(path):
    """
    Read album folder paths (one per line) from a text file written by an
    earlier run's --album-list-out. Keeps only paths that still exist as
    directories; returns them sorted and deduplicated. [] if the file
    cannot be read.
    """
    try:
        with open(path, encoding='utf-8') as handle:
            lines = [line.strip() for line in handle]
    except OSError:
        return []
    return sorted({line for line in lines if line and os.path.isdir(line)})

def write_album_list(path, albums):
    """Write album folder paths, one per line, sorted, to path."""
    with open(path, 'w', encoding='utf-8') as handle:
        for album in sorted(albums):
            handle.write(f"{album}\n")

def load_file_list(path):
    """
    Read file paths (one per line) from a text file written by an earlier
    run's --file-list-out. Keeps only paths that still exist as files;
    returns them sorted and deduplicated. [] if the file cannot be read.
    """
    try:
        with open(path, encoding='utf-8') as handle:
            lines = [line.strip() for line in handle]
    except OSError:
        return []
    return sorted({line for line in lines if line and os.path.isfile(line)})

def write_file_list(path, paths):
    """Write file paths, one per line, sorted, to path."""
    with open(path, 'w', encoding='utf-8') as handle:
        for file_path in sorted(paths):
            handle.write(f"{file_path}\n")

def filenames_match(name_a, name_b):
    """
    Compare two filenames as Unicode text, treating names that differ only by
    normalization form (e.g. NFD vs NFC accented characters) as equal.

    Some network shares always store accented filenames in decomposed (NFD)
    form no matter what encoding a rename request uses, so a rename that
    would only change normalization form can never actually take effect.
    Callers should skip renaming when this returns True.

    Args:
        name_a (str): First filename to compare.
        name_b (str): Second filename to compare.

    Returns:
        bool: True if the names are equal once both are normalized to NFC.
    """
    return unicodedata.normalize('NFC', name_a) == unicodedata.normalize('NFC', name_b)

def normalize_nfc(value):
    """Normalize a string to NFC Unicode form; non-strings pass through unchanged."""
    if isinstance(value, str):
        return unicodedata.normalize('NFC', value)
    return value

def sanitize_path_component(text):
    """
    Make a tag value safe to use as one path component (a folder or file
    name): ASCII colon -> ' -', forward and back slash -> '-'.

    The single shared copy of the mapping classical's folder names, the
    popular album folder name, and CUE/LOG filenames all use. The
    full-width colon '：' (U+FF1A) is deliberately left alone -- a name
    still carrying it fails the match and is flagged, in every mode.
    """
    return text.replace('/', '-').replace('\\', '-').replace(':', ' -')

################################################################################
### Tag reads
################################################################################

def get_tag(audio, *keys):
    """
    Return the first non-empty tag value for any of the given keys
    (case-insensitive).

    Returned exactly as stored (after NFC normalization only), including
    any leading or trailing whitespace -- that's a data defect, not
    something to silently clean up on read; see has_untrimmed_whitespace.
    A value that is entirely whitespace is treated as absent.
    """
    if audio.tags is None:
        return None
    lower_map = {k.lower(): k for k in audio.tags.keys()}
    for key in keys:
        actual = lower_map.get(key.lower())
        if actual is None:
            continue
        values = audio.tags.get(actual)
        if not values:
            continue
        raw = str(values[0])
        if raw.strip():
            return normalize_nfc(raw)
    return None


def has_untrimmed_whitespace(value):
    """
    True if value is a non-empty string with any leading or trailing
    whitespace.

    A stray space at the start or end of an ARTIST / ALBUMARTIST / ALBUM
    value or a folder name is a data defect the tool surfaces; there are
    no exceptions. See strip_whitespace_defect for the correction.
    """
    if not value:
        return False
    return value != value.strip()


def strip_whitespace_defect(value):
    """
    Return value with any leading or trailing whitespace removed -- the
    write-side counterpart to has_untrimmed_whitespace, and what live mode
    writes back to a tag or uses to build a corrected folder name.
    """
    if not value:
        return value
    return value.strip()


def get_all_tag_values(audio, *keys):
    """
    Return every value of the first present tag among keys, joined with '; '.

    Each value is NFC-normalized but otherwise returned exactly as stored,
    including any leading or trailing whitespace -- see get_tag. A value
    that is entirely whitespace is dropped, same as an empty one. Returns
    None if none of the keys are present with a non-empty value. Use this
    for tags that legitimately hold more than one value (e.g. ARTIST);
    get_tag returns only the first value.
    """
    if audio.tags is None:
        return None
    lower_map = {k.lower(): k for k in audio.tags.keys()}
    for key in keys:
        actual = lower_map.get(key.lower())
        if actual is None:
            continue
        values = [
            normalize_nfc(str(value))
            for value in (audio.tags.get(actual) or [])
            if str(value).strip()
        ]
        if values:
            return '; '.join(values)
    return None

################################################################################
### Album layout and disc/track number helpers
################################################################################

DISC_LIKE_PATTERN = re.compile(r'^(?:CD|Disc|Disk)\s*(\d+)\b.*', re.IGNORECASE)

def parse_disc_number(folder_name):
    """
    Extract the disc number from a disc-like folder name.

    Args:
        folder_name (str): Immediate child folder name.

    Returns:
        int or None: Disc number if the name matches DISC_LIKE_PATTERN, else None.
    """
    match = DISC_LIKE_PATTERN.match(folder_name)
    if match:
        return int(match.group(1))
    return None

def album_folder_for_file(file_path):
    """
    Album folder that holds a track file: its parent directory, or the
    grandparent when the parent is a "Disc N" folder.

    Args:
        file_path (str): Path to a track file.

    Returns:
        str: Path to the album folder.
    """
    parent = os.path.dirname(file_path)
    if parse_disc_number(os.path.basename(parent)) is not None:
        return os.path.dirname(parent)
    return parent

################################################################################
### Album discovery -- shared by standardize.py (classical) and
### standardize_popular.py, plus the --scope-file resolver below
################################################################################

AUDIO_EXTENSIONS = {'.flac', '.ape', '.wv', '.wav', '.iso', '.m4a'}

def has_audio_files(directory):
    """Return True if directory directly contains at least one audio file."""
    try:
        for entry in filter_excluded_dirs(os.listdir(directory)):
            if os.path.splitext(entry)[1].lower() in AUDIO_EXTENSIONS:
                return True
    except OSError:
        return False
    return False


def has_flac_files(directory):
    """Return True if directory directly contains at least one .flac file."""
    try:
        for entry in filter_excluded_dirs(os.listdir(directory)):
            if entry.lower().endswith('.flac'):
                return True
    except OSError:
        return False
    return False


def find_disc_children(album_path):
    """
    Return list of (folder_name, disc_number) for disc-like children with audio.

    Args:
        album_path (str): Path to an album directory.

    Returns:
        list: Sorted by disc_number, then folder_name.
    """
    children = []
    try:
        entries = filter_excluded_dirs(os.listdir(album_path))
    except OSError:
        return children

    for entry in entries:
        child_path = os.path.join(album_path, entry)
        if not os.path.isdir(child_path):
            continue
        disc_number = parse_disc_number(entry)
        if disc_number is None:
            continue
        if not has_audio_files(child_path):
            continue
        children.append((entry, disc_number))

    children.sort(key=lambda x: (x[1], x[0]))
    return children


def is_album_folder(directory, filenames=None, dirnames=None):
    """
    Album if it has FLACs directly or disc children with audio; never a
    disc folder.

    filenames / dirnames: when the caller already has the directory's own
    listing (from os.walk), pass it -- the direct-FLAC test then costs no
    I/O, and find_disc_children (which does listdirs) is only reached when
    there are no direct FLACs and a subfolder name looks disc-like.
    Passing neither keeps the old always-listdir behavior.
    """
    name = os.path.basename(directory.rstrip(os.sep))
    if parse_disc_number(name) is not None:
        return False

    if filenames is None:
        return has_flac_files(directory) or bool(find_disc_children(directory))

    if any(f.lower().endswith('.flac') for f in filenames):
        return True
    if dirnames and any(parse_disc_number(d) is not None for d in dirnames):
        return bool(find_disc_children(directory))
    return False


def find_album_folders(root_dir):
    """
    Walk root_dir and return album folder paths (with or without disc children).

    Deduplicated: a directory walk should never yield the same path twice,
    but a network share can (a bind mount, an alias, a listing glitch), and
    every downstream consumer -- the dry-run report, a live rename --
    assumes one row per unique album folder. A dirpath repeated in the walk
    would otherwise become a duplicate row and, in a live rename, a second
    attempt on an already-moved source ("missing source").
    """
    albums = []
    for dirpath, dirnames, filenames in walk_with_progress(
        root_dir, desc="Finding albums", unit="folder"
    ):
        if is_album_folder(dirpath, filenames, dirnames):
            albums.append(dirpath)
            if len(albums) % ALBUM_MILESTONE_INTERVAL == 0:
                logger.info(f"Found {len(albums)} album folders so far...")
            dirnames[:] = [d for d in dirnames if parse_disc_number(d) is None]
    return sorted(set(albums))


def find_album_folders_quiet(root_dir):
    """
    Same walk as find_album_folders, but with no progress bar or milestone
    logging of its own -- for a caller (find_album_folders_under_paths)
    that calls this once per scoped path and reports progress itself, over
    that list of paths, rather than showing one tiny, spammy "Finding
    albums" bar per call.
    """
    albums = []
    for dirpath, dirnames, filenames in os.walk(root_dir):
        prune_excluded_dirs(dirnames)
        if is_album_folder(dirpath, filenames, dirnames):
            albums.append(dirpath)
            dirnames[:] = [d for d in dirnames if parse_disc_number(d) is None]
    return sorted(set(albums))


def find_album_folders_with_discs(root_dir):
    """Return album paths that have at least one disc-like child with audio."""
    return [
        path for path in find_album_folders(root_dir)
        if find_disc_children(path)
    ]


def find_album_folders_under_paths(paths):
    """
    Resolve a --scope-file's raw path list into actual album folders: walk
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
        paths (list): Raw path strings, e.g. from read_scoped_album_paths
            (either flavor -- classical's in standardize.py, or this
            module's popular-flavored one below).

    Returns:
        list: Deduplicated, sorted album folder paths.
    """
    albums = set()
    for index, path in enumerate(tqdm(paths, desc="Finding albums", unit="path"), start=1):
        albums.update(find_album_folders_quiet(path))
        if index % ALBUM_MILESTONE_INTERVAL == 0:
            logger.info(f"Resolved {index} of {len(paths)} scoped path(s) so far...")
    return sorted(albums)


def read_scoped_album_paths(file_list_path):
    """
    Read a popular report CSV (any status, any row type) and return the
    unique 'path' values it lists, for --scope-file.

    Every row type's path is a valid scan root: an 'album' row's path is
    an album folder itself; a 'grouping-folder' or 'artist-folder' row's
    path is an ancestor that can hold more than one album folder; an
    'album-collision' row's path is one of the colliding album folders.
    find_album_folders_under_paths resolves each into actual album
    folders, so this just needs to gather the raw list. Classical's CSV
    shapes 'path' differently per row type, so it has its own same-named
    function in standardize.py instead of this one.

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

KEEP_FILE_EXTENSIONS = ('.flac', '.cue', '.log', '.pdf')

def _dir_contains_keep_file(path):
    """True if path holds a .flac/.cue/.log/.pdf file anywhere inside it."""
    for _dirpath, dirnames, filenames in os.walk(path):
        prune_excluded_dirs(dirnames)
        if any(name.lower().endswith(KEEP_FILE_EXTENSIONS) for name in filenames):
            return True
    return False

def scan_album_tree(album_path):
    """
    One os.walk of an album folder -- the single listing pass every
    per-album check draws from, instead of each running its own
    os.listdir / os.walk.

    Returns:
        tuple: (flac_files, subfolders, cue_log_by_dir).
            flac_files (list): (dirpath, filename) for every .flac, in
                walk order, sorted by name within each directory.
            subfolders (dict): {immediate-subdir-name: holds_keep_file}.
                A disc-like subdir (parse_disc_number) is always True; any
                other is True iff a .flac/.cue/.log/.pdf sits anywhere
                under it. Every immediate subdir appears, even an empty
                one.
            cue_log_by_dir (dict): {dirpath: (cue_names, log_names)} for
                the album folder itself and each immediate disc-like
                subfolder -- the only places plan_cue_log looks.
    """
    flac_files = []
    subfolders = {}
    cue_log_by_dir = {}
    for dirpath, dirnames, filenames in os.walk(album_path):
        prune_excluded_dirs(dirnames)
        rel = os.path.relpath(dirpath, album_path)
        is_album_root = rel == os.curdir
        is_immediate = (not is_album_root) and (os.sep not in rel)
        top = None if is_album_root else rel.split(os.sep)[0]

        if is_album_root:
            for name in dirnames:
                subfolders[name] = parse_disc_number(name) is not None

        cues, logs, holds_keep = [], [], False
        for name in sorted(filenames):
            low = name.lower()
            if low.endswith('.flac'):
                flac_files.append((dirpath, name))
                holds_keep = True
            elif low.endswith('.cue'):
                cues.append(name)
                holds_keep = True
            elif low.endswith('.log'):
                logs.append(name)
                holds_keep = True
            elif low.endswith('.pdf'):
                holds_keep = True

        if top is not None and holds_keep:
            subfolders[top] = True
        if is_album_root or (is_immediate and parse_disc_number(rel) is not None):
            cue_log_by_dir[dirpath] = (cues, logs)

    return flac_files, subfolders, cue_log_by_dir

def album_subfolder_keepmap(album_path):
    """
    Map each immediate subdirectory of an album folder to whether it holds
    a keep-list file (FLAC, CUE, LOG, or PDF) anywhere inside it.

    A disc folder (parse_disc_number matches its name) always holds FLACs
    and is never a deletion candidate, so it maps to True without a walk.
    Only the non-disc subfolders are actually walked -- so live mode can
    tell an "Artwork" folder it may delete from a "Bonus" folder holding
    audio it must not. Returns {} if album_path cannot be listed.

    Args:
        album_path (str): Path to an album directory.

    Returns:
        dict: {subfolder_name: bool}.
    """
    result = {}
    try:
        entries = sorted(filter_excluded_dirs(os.listdir(album_path)))
    except OSError:
        return result
    for name in entries:
        path = os.path.join(album_path, name)
        if not os.path.isdir(path):
            continue
        if parse_disc_number(name) is not None:
            result[name] = True
        else:
            result[name] = _dir_contains_keep_file(path)
    return result

def parse_track_number(value):
    """
    Parse a track-number value to an int, or None when it cannot be parsed.

    Accepts a bare number ("7", "07") or a "number/total" form ("7/12"),
    with surrounding whitespace. Returns None for empty, missing, or
    non-numeric values (including the pandas NaN an empty spreadsheet cell
    becomes).

    Args:
        value: Track-number value (str, int, float, or None).

    Returns:
        int or None: The track number, or None if not parseable.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    text = text.split('/', 1)[0].strip()
    if text.isdigit():
        return int(text)
    # A spreadsheet column with any blank cell is read as float, so a plain
    # track number can arrive as "3.0".
    try:
        number = float(text)
    except ValueError:
        return None
    if number.is_integer() and number >= 0:
        return int(number)
    return None

def track_pad_width(track_numbers):
    """
    Zero-pad width for a set of track numbers: len(str(highest number)),
    minimum 1. Mirrors the disc-number padding used for "Disc NN" folders,
    so every track in an album is padded to the album's widest track number.

    Args:
        track_numbers: Iterable of parsed track numbers; None entries and
            non-int values are ignored.

    Returns:
        int: Number of digits to pad track numbers to (1 when the iterable
            has no usable numbers).
    """
    numbers = [n for n in track_numbers if isinstance(n, int) and not isinstance(n, bool)]
    if not numbers:
        return 1
    return len(str(max(numbers)))

MISSING_CHECKSUM_MD5 = '0' * 32

def get_audio_md5(audio):
    """
    Get the FLAC STREAMINFO audio checksum as a hex string.

    This is the MD5 of the decoded audio samples, computed by the encoder
    and stored in the file. It is unaffected by tag edits or renames, and
    only changes if the audio itself is re-encoded.

    Args:
        audio (mutagen.flac.FLAC): An open FLAC file.

    Returns:
        str: 32-character hex string.
    """
    return f"{audio.info.md5_signature:032x}"

def is_missing_checksum(audio_md5):
    """Check whether an audio checksum is the all-zero value some encoders leave behind instead of computing one."""
    return audio_md5 == MISSING_CHECKSUM_MD5

def repair_missing_checksum(path):
    """
    Compute the real audio checksum for a file whose STREAMINFO checksum was
    never computed (left as all zeros), and write it back into the file's
    own STREAMINFO block.

    Decodes and re-encodes the file through sox into a throwaway temporary
    file, purely so sox's encoder computes a correct MD5 of the decoded
    audio. This has to be a real, seekable file rather than a pipe: the
    encoder writes the STREAMINFO header before it knows the checksum, then
    seeks back to patch it in once encoding finishes, which it cannot do on
    a non-seekable stream (confirmed by testing: piping sox's FLAC output
    to stdout leaves the checksum missing). Reads the computed checksum
    back via mutagen, deletes the temp file, then patches only the
    STREAMINFO md5_signature field of the original file and saves it. sox
    is given no rate/bit-depth flags, so this is a lossless pass-through;
    the original file's compressed audio bytes and tags are never touched
    by sox, only by the mutagen write below.

    Args:
        path (str): Path to a FLAC file with a missing audio checksum.

    Returns:
        tuple: (new_md5, error)
            new_md5 (str or None): 32-character hex checksum on success,
                else None.
            error (str or None): Reason repair failed, else None.
    """
    directory = os.path.dirname(path) or '.'
    temp_fd, temp_path = tempfile.mkstemp(prefix='.flac-repair-', suffix='.tmp', dir=directory)
    os.close(temp_fd)
    os.remove(temp_path)  # reserve a unique name; sox needs to write a fresh file, not overwrite one

    try:
        command = ['sox', path, '-t', 'flac', temp_path]
        try:
            result = subprocess.run(command, capture_output=True)
        except OSError as e:
            return None, f"could not run sox: {e}"

        stderr = result.stderr.decode('utf-8', errors='replace').strip()
        if result.returncode != 0:
            return None, stderr or f"sox exited with code {result.returncode}"
        if not os.path.isfile(temp_path) or os.path.getsize(temp_path) == 0:
            return None, stderr or "sox produced no output file"

        try:
            new_md5 = get_audio_md5(FLAC(temp_path))
        except Exception as e:
            return None, f"could not read checksum from re-encoded audio: {e}"

        if is_missing_checksum(new_md5):
            return None, "re-encoded audio also produced a missing (all-zero) checksum"

        try:
            original = FLAC(path)
            original.info.md5_signature = int(new_md5, 16)
            original.save()
        except Exception as e:
            return None, f"computed checksum but could not write it back to the file: {e}"

        return new_md5, None
    finally:
        if os.path.isfile(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass

def find_files_with_empty_tags(search_dir):
    empty_tag_files = []
    corrupt_files = []
    flac_files = []

    # First, obtain the list of all FLAC files
    for root, _, files in os.walk(search_dir):
        for file in files:
            if file.endswith('.flac'):
                flac_files.append(os.path.join(root, file))

    print(f"Scanning {len(flac_files)} FLAC files...")

    # Iterate over the list of FLAC files with a single progress bar
    for file_path in tqdm(flac_files):
        try:
            audio_file = mutagen.flac.FLAC(file_path)
            if any(tag_value == [''] for tag_value in audio_file.tags.values()):
                empty_tag_files.append(file_path)
        except mutagen.flac.error as e:
            print(f"Corrupt file: {file_path} - {e}")
            corrupt_files.append(file_path)

    print(f"Completed!")
    print(f"Found {len(empty_tag_files)} files with empty tags")
    print(f"Found {len(corrupt_files)} corrupt files")

    # Write the list of files to empty_tags.csv
    with open('empty_tags.csv', 'w', newline='', encoding='utf-8-sig') as csvfile:
        writer = csv.writer(csvfile)
        for file_path in sorted(empty_tag_files):
            writer.writerow([file_path])

    # Write the list of corrupt files to corrupt_files.csv
    with open('corrupt_files.csv', 'w', newline='', encoding='utf-8-sig') as csvfile:
        writer = csv.writer(csvfile)
        for file_path in corrupt_files:
            writer.writerow([file_path])

    return

def remove_empty_tags():
    """
    Function to remove empty tags. That is, the tag is present but has no value.
    In conjunction with find_empty_tags function, used to retroactively fix improper tags 
    created by an issue that was fixed in commit 1555c62.
    
    Args:
        None (reads a list of files with empty tags from empty_tags.csv)

    Returns:
        None (writes a list of successes and failures to success.csv and failure.csv)
    
    """
    successful_paths = []
    failed_paths = []

    with open('empty_tags.csv', 'r', encoding='utf-8-sig') as csvfile:
        reader = csv.reader(csvfile)
        files = list(reader)

    print(f"Removing empty tags from {len(files)} files...")

    for file_path in tqdm(files):
        try:
            audio_file = mutagen.flac.FLAC(file_path[0])
            # Extract the comment block
            tags_to_keep = {tag: value for tag, value in audio_file.tags.items() if value != ['']}
            # Delete all tags
            audio_file.delete()
            # Write new comment block with non-empty tags
            for tag, value in tags_to_keep.items():
                audio_file[tag] = value
            audio_file.save()
            successful_paths.append(file_path)
        except Exception as e:
            failed_paths.append(file_path)

    print(f"Completed!")
    print(f"Successfully processed: {len(successful_paths)} files")
    print(f"Failed: {len(failed_paths)} files")

    with open('success.csv', 'w', newline='', encoding='utf-8-sig') as csvfile:
        writer = csv.writer(csvfile)
        for file_path in sorted(successful_paths):
            writer.writerow([file_path])

    with open('failure.csv', 'w', newline='', encoding='utf-8-sig') as csvfile:
        writer = csv.writer(csvfile)
        for file_path in sorted(failed_paths):
            writer.writerow([file_path])

################################################################################
### Case-only rename helpers (case-insensitive shares)
################################################################################

def same_fs_object(path_a, path_b):
    """
    True when both paths resolve to the same file on disk.

    Used to tell a real name collision apart from a rename that only
    changes case: on a case-insensitive share os.path.exists(dest) is
    already true because dest resolves back to src itself. Shared by
    standardize.py and standardize_popular.py's rename/move apply logic.
    """
    try:
        return os.path.samefile(path_a, path_b)
    except OSError:
        return False


def rename_case_only(src, dest):
    """
    Rename src -> dest when the two names differ only by case (or another
    form the share folds together), so dest already appears to exist
    because it resolves to src. A direct os.rename is refused or a no-op
    on such a share, so move src to a temporary name first.

    If dest still resolves to something once src is out of the way, it was
    a genuinely separate file after all: undo and report the collision.
    """
    parent = os.path.dirname(dest) or '.'
    temp_path = os.path.join(parent, f".std_rename_{uuid.uuid4().hex}")
    try:
        os.rename(src, temp_path)
    except OSError as e:
        return [f"{src} -> {dest}: {e}"]
    if os.path.exists(dest):
        try:
            os.rename(temp_path, src)
        except OSError:
            pass
        return [f"destination already exists: {dest}"]
    try:
        os.rename(temp_path, dest)
    except OSError as e:
        try:
            os.rename(temp_path, src)
        except OSError:
            pass
        return [f"{src} -> {dest}: {e}"]
    return []


def find_cue_log_files(directory):
    """
    Return (cues, logs): base filenames of the .cue and .log files directly
    in directory, matched case-insensitively, each list sorted.

    Args:
        directory (str): Directory to list.

    Returns:
        tuple: (list of .cue filenames, list of .log filenames).
    """
    cues = []
    logs = []
    try:
        entries = os.listdir(directory)
    except OSError:
        return cues, logs
    for entry in entries:
        if not os.path.isfile(os.path.join(directory, entry)):
            continue
        ext = os.path.splitext(entry)[1].lower()
        if ext == '.cue':
            cues.append(entry)
        elif ext == '.log':
            logs.append(entry)
    return sorted(cues), sorted(logs)


def rename_within(directory, old_name, new_name, is_file):
    """
    Rename one entry inside directory from old_name to new_name, with the
    same collision handling standardize's folder/file renames use:

    - missing source -> reported, nothing done
    - old_name and new_name are the same once NFC-normalized -> no-op
    - destination exists as the same filesystem object (a case-only or
      normalization-only change on a share that folds them) -> two-phase
      rename via rename_case_only
    - destination exists as a different object -> reported, nothing done
    - otherwise -> os.rename

    Args:
        directory (str): Folder both names live in.
        old_name (str): Current entry name.
        new_name (str): Target entry name.
        is_file (bool): True to require a file at the source, False a dir.

    Returns:
        list: error message strings (empty on success / no-op).
    """
    src = os.path.join(directory, old_name)
    dest = os.path.join(directory, new_name)
    exists = os.path.isfile if is_file else os.path.isdir
    if not exists(src):
        return [f"missing source: {src}"]
    if filenames_match(old_name, new_name):
        return []
    if os.path.exists(dest):
        if not same_fs_object(src, dest):
            return [f"destination already exists: {dest}"]
        return rename_case_only(src, dest)
    try:
        os.rename(src, dest)
    except OSError as e:
        return [f"{src} -> {dest}: {e}"]
    return []
