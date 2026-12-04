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
from typing import TYPE_CHECKING, Any, Callable, Iterable, Iterator, Optional, Sequence, TypeVar
import pandas as pd
import mutagen
import mutagen.flac
from mutagen.flac import FLAC
from contextlib import contextmanager
from tqdm import tqdm
from tqdm.contrib.logging import logging_redirect_tqdm
import csv

if TYPE_CHECKING:
    from audio_backend import AudioFile
    from schema import LibraryFormat

T = TypeVar('T')
R = TypeVar('R')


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

def earliest_year(year_values: Iterable[Optional[str]]) -> Optional[str]:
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

def prune_excluded_dirs(dirnames: list[str]) -> None:
    """
    Drop Synology system dirs from a topdown os.walk dirnames list, in place.

    Args:
        dirnames: The dirnames list os.walk yielded; edited in place.
    """
    dirnames[:] = [d for d in dirnames if d not in EXCLUDED_DIR_NAMES]

def filter_excluded_dirs(names: Iterable[str]) -> list[str]:
    """
    Drop Synology system dir names from an os.listdir() result.

    Args:
        names: Entry names from os.listdir().

    Returns:
        The names, without Synology system folders.
    """
    return [n for n in names if n not in EXCLUDED_DIR_NAMES]

def get_repo_root() -> str:
    """
    Get the absolute path to the repository root (the parent of src/).

    Returns:
        Absolute path to the repository root.
    """
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def setup_logging(log_level: str = 'INFO', log_file: Optional[str] = None) -> None:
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
    Each run starts the log file fresh: an existing file at log_file is
    overwritten, never added to, so it holds only the latest run.

    Args:
        log_level: One of DEBUG, INFO, WARNING, ERROR, CRITICAL.
            Controls the console handler only.
        log_file: Path to the log file, or None to log to the
            console only.
    """
    handlers = []

    console_handler = logging.StreamHandler(sys.stderr)
    console_handler.setLevel(getattr(logging, log_level.upper()))
    console_handler.setFormatter(logging.Formatter('%(message)s'))
    handlers.append(console_handler)

    if log_file is not None:
        file_handler = logging.FileHandler(log_file, mode='w')
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(logging.Formatter(
            '%(asctime)s - %(name)s - %(levelname)s - %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S',
        ))
        handlers.append(file_handler)

    logging.basicConfig(level=logging.DEBUG, handlers=handlers, force=True)

@contextmanager
def console_logging_through_tqdm() -> Iterator[None]:
    """
    Print console log lines above a tqdm progress bar instead of through it.
    Wraps tqdm's logging_redirect_tqdm, which does not copy the console
    handler's level to its replacement handler: without the copy, DEBUG
    lines would appear on the console. Log file handlers are not touched.
    """
    root = logging.getLogger()
    console_levels = [
        handler.level for handler in root.handlers
        if isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler)
    ]
    before = list(root.handlers)
    with logging_redirect_tqdm():
        if console_levels:
            for handler in root.handlers:
                if handler not in before:
                    handler.setLevel(console_levels[0])
        yield

def find_audio_files(search_dir: str, extension: str) -> list[str]:
    """
    Recursively find the audio files with one extension under a directory,
    showing progress as they're found.

    Args:
        search_dir: Directory to search.
        extension: Lowercase extension with the leading dot, e.g. '.flac'
            or '.mp3'. Matched in any case.

    Returns:
        Sorted paths of the files found.
    """
    label = extension.lstrip('.').upper()
    found = []
    with tqdm(desc=f"Finding {label} files", unit="file") as pbar:
        for dirpath, dirnames, filenames in os.walk(search_dir):
            prune_excluded_dirs(dirnames)
            for file in filenames:
                if file.lower().endswith(extension):
                    found.append(os.path.join(dirpath, file))
                    pbar.update(1)
                    if len(found) % TRACK_MILESTONE_INTERVAL == 0:
                        logger.info(f"Found {len(found)} {label} files so far...")
    return sorted(found)

def find_flac_files(search_dir: str) -> list[str]:
    """
    Recursively find FLAC files under a directory, showing progress as they're found.

    Args:
        search_dir: Directory to search for FLAC files.

    Returns:
        Sorted paths of files ending in '.flac' (case-insensitive).
    """
    return find_audio_files(search_dir, '.flac')

def walk_with_progress(
    search_dir: str, desc: str, unit: str = "folder"
) -> Iterator[tuple[str, list[str], list[str]]]:
    """
    Wrap os.walk with a live tqdm counter, so a long directory walk shows
    visible progress instead of running silently.

    Yields the same (dirpath, dirnames, filenames) tuples as os.walk,
    including the same dirnames list instance os.walk uses internally, so
    callers can still prune traversal by mutating it in place
    (dirnames[:] = ...). Synology's @eaDir is pruned here, before yielding,
    since no caller ever wants to see it.

    Args:
        search_dir: Directory to walk.
        desc: Progress bar label.
        unit: Progress bar unit label.

    Yields:
        tuple: (dirpath, dirnames, filenames), exactly as os.walk yields.
    """
    with tqdm(desc=desc, unit=unit) as pbar:
        for dirpath, dirnames, filenames in os.walk(search_dir):
            prune_excluded_dirs(dirnames)
            pbar.update(1)
            yield dirpath, dirnames, filenames

def run_in_pool(
    items: Sequence[T],
    fn: Callable[[T], R],
    *,
    jobs: Optional[int] = 1,
    desc: str = "Processing",
    unit: str = "item",
    milestone_every: Optional[int] = None,
    milestone_logger: Optional[logging.Logger] = None,
    on_result: Optional[Callable[[R], None]] = None,
) -> list[R]:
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
        items: units of work.
        fn: fn(item) -> result.
        jobs: worker threads; <= 1 runs serially in the calling
            thread (keeps tracebacks and --pdb usable).
        desc: progress bar / milestone label.
        unit: progress bar unit label.
        milestone_every: log a milestone every N completions.
        milestone_logger: where to log milestones.
        on_result: called with each result as it completes, always in the
            calling thread (never a worker), so it may use objects that
            must stay in one thread, such as a sqlite3 connection. Lets a
            long run save its progress as it goes.

    Returns:
        fn's results (completion order when threaded).
    """
    total = len(items)

    def _milestone(done: int) -> None:
        """Log a milestone line when done hits a multiple of milestone_every."""
        if milestone_every and milestone_logger and done % milestone_every == 0:
            milestone_logger.info(f"{desc}: {done} of {total} done...")

    if jobs is None or jobs <= 1:
        results = []
        for index, item in enumerate(tqdm(items, desc=desc, unit=unit), start=1):
            result = fn(item)
            results.append(result)
            if on_result is not None:
                on_result(result)
            _milestone(index)
        return results

    results = []
    lock = threading.Lock()
    done = 0
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = [pool.submit(fn, item) for item in items]
        for future in tqdm(as_completed(futures), total=total, desc=desc, unit=unit):
            result = future.result()
            results.append(result)
            if on_result is not None:
                on_result(result)
            with lock:
                done += 1
                current = done
            _milestone(current)
    return results

def map_albums(
    albums: Sequence[T],
    fn: Callable[[T], R],
    *,
    jobs: Optional[int] = 1,
    desc: str = "Processing albums",
    milestone_every: Optional[int] = None,
    milestone_logger: Optional[logging.Logger] = None,
) -> list[R]:
    """
    run_in_pool specialized for album folders (unit="album"). See
    run_in_pool for the full contract; standardize.py is the caller.

    Args:
        albums: Album folders (or per-album work items).
        fn: fn(album) -> result.
        jobs: Worker threads; see run_in_pool.
        desc: Progress bar / milestone label.
        milestone_every: Log a milestone every N completions.
        milestone_logger: Where to log milestones.

    Returns:
        fn's results (completion order when threaded).
    """
    return run_in_pool(albums, fn, jobs=jobs, desc=desc, unit="album",
                        milestone_every=milestone_every, milestone_logger=milestone_logger)

def load_album_list(path: str) -> list[str]:
    """
    Read album folder paths (one per line) from a text file written by an
    earlier run's --album-list-out. Keeps only paths that still exist as
    directories; returns them sorted and deduplicated. [] if the file
    cannot be read.

    Args:
        path: The text file.

    Returns:
        Sorted, deduplicated album folder paths.
    """
    try:
        with open(path, encoding='utf-8') as handle:
            lines = [line.strip() for line in handle]
    except OSError:
        return []
    return sorted({line for line in lines if line and os.path.isdir(line)})

def write_album_list(path: str, albums: Iterable[str]) -> None:
    """
    Write album folder paths, one per line, sorted, to path.

    Args:
        path: The text file to write.
        albums: Album folder paths.
    """
    with open(path, 'w', encoding='utf-8') as handle:
        for album in sorted(albums):
            handle.write(f"{album}\n")

def load_file_list(path: str) -> list[str]:
    """
    Read file paths (one per line) from a text file written by an earlier
    run's --file-list-out. Keeps only paths that still exist as files;
    returns them sorted and deduplicated. [] if the file cannot be read.

    Args:
        path: The text file.

    Returns:
        Sorted, deduplicated file paths.
    """
    try:
        with open(path, encoding='utf-8') as handle:
            lines = [line.strip() for line in handle]
    except OSError:
        return []
    return sorted({line for line in lines if line and os.path.isfile(line)})

def write_file_list(path: str, paths: Iterable[str]) -> None:
    """
    Write file paths, one per line, sorted, to path.

    Args:
        path: The text file to write.
        paths: File paths.
    """
    with open(path, 'w', encoding='utf-8') as handle:
        for file_path in sorted(paths):
            handle.write(f"{file_path}\n")

def filenames_match(name_a: str, name_b: str) -> bool:
    """
    Compare two filenames as Unicode text, treating names that differ only by
    normalization form (e.g. NFD vs NFC accented characters) as equal.

    The Synology volume stores accented names in NFC, while macOS shows them
    as NFD over SMB, so a rename that would only change normalization form
    cannot take effect. Callers should skip renaming when this returns True.

    Args:
        name_a: First filename to compare.
        name_b: Second filename to compare.

    Returns:
        True if the names are equal once both are normalized to NFC.
    """
    return unicodedata.normalize('NFC', name_a) == unicodedata.normalize('NFC', name_b)

def normalize_nfc(value: T) -> T:
    """
    Normalize a string to NFC Unicode form; non-strings pass through unchanged.

    Args:
        value: A string, or anything else.

    Returns:
        The NFC form of a string, or value unchanged.
    """
    if isinstance(value, str):
        return unicodedata.normalize('NFC', value)
    return value

def nfc_values(values: Iterable[Any]) -> list[Any]:
    """
    Return values as a list with each string normalized to NFC.

    Call this on every list of tag values before it is written, so a value
    copied from a macOS file name (often NFD) is stored as NFC, like every
    other tag in the library.

    Args:
        values: Tag values to write; non-strings pass through unchanged.

    Returns:
        A new list.
    """
    return [normalize_nfc(value) for value in values]

def resolve_entry(directory: str, name: str) -> Optional[str]:
    """
    Find the entry in directory whose name equals name once both are NFC, and
    return it spelled as this mount lists it.

    The Synology volume stores an accented name in NFC, while macOS shows the
    same name as NFD over SMB; a lookup finds an entry only by the spelling
    its mount uses. A name built from a tag (NFC) can therefore miss an
    entry that exists. An ASCII name has one spelling, so it costs one
    lexists call and no listing.

    Args:
        directory: Folder to look in.
        name: An entry name, in any normalization form.

    Returns:
        The name as listed in directory, or None if there is no such entry.
    """
    if name.isascii():
        return name if os.path.lexists(os.path.join(directory, name)) else None
    target = normalize_nfc(name)
    try:
        for entry in os.listdir(directory):
            if normalize_nfc(entry) == target:
                return entry
    except OSError:
        return None
    return None

def real_path(path: str) -> Optional[str]:
    """
    Return path spelled the way this mount presents it, or None if no entry
    exists. Use it for every test of whether an entry exists, and before an
    open or a rename of one, when the path was built from tag text or read
    from a catalog (NFC). Every component that has no entry as spelled is
    resolved, so a path whose artist folder and album folder are both
    accented is found.

    Args:
        path: A path, in any normalization form.

    Returns:
        The path as the mount lists it, or None if nothing exists there.
    """
    if os.path.lexists(path):
        return path
    if path.isascii():
        return None
    parts = path.split(os.sep)
    current = parts[0] if parts[0] else os.sep
    for part in parts[1:]:
        if not part:
            continue
        candidate = os.path.join(current, part)
        if os.path.lexists(candidate):
            current = candidate
            continue
        found = resolve_entry(current, part)
        if found is None:
            return None
        current = os.path.join(current, found)
    return current

# The longest "NN - Title" part of a track file name, in UTF-8 bytes. The extension is not
# counted, so the FLAC and the MP3 of one track get the same name apart from the extension
# (counting it made the MP3 name keep one more byte of the title than the FLAC name).
# The limit sits well below the 255 bytes a file system allows, which leaves room for a suffix.
MAX_TRACK_NAME_BYTES = 200


def build_safe_filename(
    track_number: str, title: str, extension: str = '.flac', max_bytes: int = MAX_TRACK_NAME_BYTES
) -> str:
    """
    Build a filesystem-safe filename from a track number and title.

    Replaces characters that are forbidden in filenames, then shortens the
    title if needed so that "{track_number} - {title}" fits within max_bytes
    when UTF-8 encoded. The extension is not counted. Some tracks span
    multiple works and their Title tag legitimately exceeds the limit; the
    tag itself is left untouched, only the on-disk filename is shortened.
    Truncation happens on a UTF-8 character boundary so multi-byte characters
    are never split, and white space left at the cut is removed.

    Args:
        track_number: Track number, zero-padded as desired.
        title: Title text to use for the filename.
        extension: File extension, including the leading dot. Not counted in max_bytes.
        max_bytes: Maximum length of "{track_number} - {title}" in UTF-8 bytes.

    Returns:
        A filename of the form "{track_number} - {title}{extension}", with the
        title truncated if necessary to fit within max_bytes.
    """
    safe_title = re.sub(r'[\\/:*?"<>|]', '_', title)
    prefix = f"{track_number} - "
    budget = max_bytes - len(prefix.encode('utf-8'))
    encoded_title = safe_title.encode('utf-8')
    if len(encoded_title) > budget:
        safe_title = encoded_title[:max(budget, 0)].decode('utf-8', errors='ignore').rstrip()
    return f"{prefix}{safe_title}{extension}"


# A track file name that leads with its number: "07 - Title.flac".
_NUMBERED_TRACK_FILE_RE = re.compile(r'^(\d+) - ')


def shortened_track_file_name(file_name: str, title: str) -> Optional[str]:
    """
    Find the new name for a track file whose title is too long for a file name.

    A live run builds "<number> - <title>.<ext>" with the title cut so that
    "<number> - <title>" fits in MAX_TRACK_NAME_BYTES. This returns that name
    when the cut shortens the title and the file does not carry it yet. A
    name that is already cut to the limit counts as correct, so it gives None.
    Both library types use it: popular passes the TitleCased title, classical
    passes the TITLE tag as it is.

    Args:
        file_name: The track file's own name (no folder).
        title: The title text the file name is built from.

    Returns:
        The shortened name, or None when the title fits, the name is already
        correct, or the name has no leading number.
    """
    match = _NUMBERED_TRACK_FILE_RE.match(file_name)
    if not match:
        return None
    extension = os.path.splitext(file_name)[1]
    cut_name = build_safe_filename(match.group(1), title, extension)
    uncut_name = build_safe_filename(match.group(1), title, extension, max_bytes=10 ** 9)
    if cut_name == uncut_name or filenames_match(file_name, cut_name):
        return None
    return cut_name

def sanitize_path_component(text: str) -> str:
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

def get_tag(audio: "AudioFile", *keys: str) -> Optional[str]:
    """
    Return the first non-empty tag value for any of the given keys
    (case-insensitive).

    Returned exactly as stored (after NFC normalization only), including
    any leading or trailing whitespace -- that's a data defect, not
    something to silently clean up on read; see has_untrimmed_whitespace.
    A value that is entirely whitespace is treated as absent.

    Args:
        audio: An open FLAC or MP3.
        *keys: Tag names to try, in order.

    Returns:
        The first non-empty value, or None.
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


def trim_whitespace(value: str) -> str:
    """
    Trim leading and trailing whitespace, except one space after an ellipsis.

    The library convention puts a space on each side of an ellipsis, so a
    name that ends in '...' keeps one trailing space ('For My Pain ... ').
    Any other trailing whitespace is removed. A value with no trailing
    whitespace is never given one.

    Args:
        value: A tag value or folder name.

    Returns:
        The trimmed value.
    """
    core = value.strip()
    if core.endswith('...') and value != value.rstrip():
        return core + ' '
    return core


def has_untrimmed_whitespace(value: Optional[str]) -> bool:
    """
    True if value is a non-empty string with any leading or trailing
    whitespace.

    A stray space at the start or end of an ARTIST / ALBUM value or a
    folder name is a data defect the tool surfaces. The one exception is
    a single trailing space after an ellipsis (see trim_whitespace). See
    strip_whitespace_defect for the correction.

    Args:
        value: A tag value or folder name.

    Returns:
        True if value has leading or trailing whitespace.
    """
    if not value:
        return False
    return value != trim_whitespace(value)


def strip_whitespace_defect(value: Optional[str]) -> Optional[str]:
    """
    Return value with any leading or trailing whitespace removed (except
    one space after an ellipsis, see trim_whitespace) -- the write-side
    counterpart to has_untrimmed_whitespace, and what live mode writes back
    to a tag or uses to build a corrected folder name.

    Args:
        value: A tag value or folder name.

    Returns:
        value, trimmed.
    """
    if not value:
        return value
    return trim_whitespace(value)


def get_all_tag_values(audio: "AudioFile", *keys: str) -> Optional[str]:
    """
    Return every value of the first present tag among keys, joined with '; '.

    Each value is NFC-normalized but otherwise returned exactly as stored,
    including any leading or trailing whitespace -- see get_tag. A value
    that is entirely whitespace is dropped, same as an empty one. Returns
    None if none of the keys are present with a non-empty value. Use this
    for tags that legitimately hold more than one value (e.g. ARTIST);
    get_tag returns only the first value.

    Args:
        audio: An open FLAC or MP3.
        *keys: Tag names to try, in order.

    Returns:
        The '; '-joined values, or None.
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

def parse_disc_number(folder_name: str) -> Optional[int]:
    """
    Extract the disc number from a disc-like folder name.

    Args:
        folder_name: Immediate child folder name.

    Returns:
        Disc number if the name matches DISC_LIKE_PATTERN, else None.
    """
    match = DISC_LIKE_PATTERN.match(folder_name)
    if match:
        return int(match.group(1))
    return None

def album_folder_for_file(file_path: str) -> str:
    """
    Album folder that holds a track file: its parent directory, or the
    grandparent when the parent is a "Disc N" folder.

    Args:
        file_path: Path to a track file.

    Returns:
        Path to the album folder.
    """
    parent = os.path.dirname(file_path)
    if parse_disc_number(os.path.basename(parent)) is not None:
        return os.path.dirname(parent)
    return parent

################################################################################
### Album discovery -- shared by standardize.py (classical) and
### standardize_popular.py, plus the --scope-file resolver below
################################################################################

AUDIO_EXTENSIONS = {'.flac', '.mp3', '.ape', '.wv', '.wav', '.iso', '.m4a'}

def has_audio_files(directory: str) -> bool:
    """
    Return True if directory directly contains at least one audio file.

    Args:
        directory: Folder to look in.

    Returns:
        Whether any file has an extension in AUDIO_EXTENSIONS.
    """
    try:
        for entry in filter_excluded_dirs(os.listdir(directory)):
            if os.path.splitext(entry)[1].lower() in AUDIO_EXTENSIONS:
                return True
    except OSError:
        return False
    return False


def has_audio_files_of(directory: str, audio_extension: str) -> bool:
    """
    Return True if directory directly contains at least one audio file of
    the given format.

    Args:
        directory: Folder to look in.
        audio_extension: Lowercase extension with the leading dot, e.g.
            '.flac' or '.mp3' (LibraryFormat.audio_extension).

    Returns:
        Whether any file ends in audio_extension (any case).
    """
    try:
        for entry in filter_excluded_dirs(os.listdir(directory)):
            if entry.lower().endswith(audio_extension):
                return True
    except OSError:
        return False
    return False


def find_disc_children(album_path: str) -> list[tuple[str, int]]:
    """
    Return list of (folder_name, disc_number) for disc-like children with audio.

    Args:
        album_path: Path to an album directory.

    Returns:
        Sorted by disc_number, then folder_name.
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


def is_album_folder(
    directory: str,
    audio_extension: str,
    filenames: Optional[Sequence[str]] = None,
    dirnames: Optional[Sequence[str]] = None,
) -> bool:
    """
    Album if it has audio files of the library's format directly, or disc
    children with audio; never a disc folder.

    filenames / dirnames: when the caller already has the directory's own
    listing (from os.walk), pass it -- the direct-audio test then costs no
    I/O, and find_disc_children (which does listdirs) is only reached when
    there are no direct audio files and a subfolder name looks disc-like.
    Passing neither keeps the old always-listdir behavior.

    Args:
        directory: Folder to test.
        audio_extension: The library's audio extension ('.flac' or
            '.mp3').
        filenames: The folder's own file names, if already known.
        dirnames: The folder's own subfolder names, if already known.

    Returns:
        Whether directory is an album folder.
    """
    name = os.path.basename(directory.rstrip(os.sep))
    if parse_disc_number(name) is not None:
        return False

    if filenames is None:
        return has_audio_files_of(directory, audio_extension) or bool(find_disc_children(directory))

    if any(f.lower().endswith(audio_extension) for f in filenames):
        return True
    if dirnames and any(parse_disc_number(d) is not None for d in dirnames):
        return bool(find_disc_children(directory))
    return False


def find_album_folders(root_dir: str, audio_extension: str) -> list[str]:
    """
    Walk root_dir and return album folder paths (with or without disc children).

    Deduplicated: a directory walk should never yield the same path twice,
    but a network share can (a bind mount, an alias, a listing glitch), and
    every downstream consumer -- the dry-run report, a live rename --
    assumes one row per unique album folder. A dirpath repeated in the walk
    would otherwise become a duplicate row and, in a live rename, a second
    attempt on an already-moved source ("missing source").

    Args:
        root_dir: Folder to walk.
        audio_extension: The library's audio extension ('.flac' or
            '.mp3').

    Returns:
        Sorted, deduplicated album folder paths.
    """
    albums = []
    for dirpath, dirnames, filenames in walk_with_progress(
        root_dir, desc="Finding albums", unit="folder"
    ):
        if is_album_folder(dirpath, audio_extension, filenames, dirnames):
            albums.append(dirpath)
            if len(albums) % ALBUM_MILESTONE_INTERVAL == 0:
                logger.info(f"Found {len(albums)} album folders so far...")
            dirnames[:] = [d for d in dirnames if parse_disc_number(d) is None]
    return sorted(set(albums))


def find_album_folders_quiet(root_dir: str, audio_extension: str) -> list[str]:
    """
    Same walk as find_album_folders, but with no progress bar or milestone
    logging of its own -- for a caller (find_album_folders_under_paths)
    that calls this once per scoped path and reports progress itself, over
    that list of paths, rather than showing one tiny, spammy "Finding
    albums" bar per call.

    Args:
        root_dir: Folder to walk.
        audio_extension: The library's audio extension ('.flac' or
            '.mp3').

    Returns:
        Sorted, deduplicated album folder paths.
    """
    albums = []
    for dirpath, dirnames, filenames in os.walk(root_dir):
        prune_excluded_dirs(dirnames)
        if is_album_folder(dirpath, audio_extension, filenames, dirnames):
            albums.append(dirpath)
            dirnames[:] = [d for d in dirnames if parse_disc_number(d) is None]
    return sorted(set(albums))


def find_album_folders_with_discs(root_dir: str, audio_extension: str) -> list[str]:
    """
    Return album paths that have at least one disc-like child with audio.

    Args:
        root_dir: Folder to walk.
        audio_extension: The library's audio extension ('.flac' or
            '.mp3').

    Returns:
        The album folder paths that have disc folders.
    """
    return [
        path for path in find_album_folders(root_dir, audio_extension)
        if find_disc_children(path)
    ]


def find_album_folders_under_paths(paths: Sequence[str], audio_extension: str) -> list[str]:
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
        paths: Raw path strings, e.g. from read_scoped_album_paths
            (either flavor -- classical's in standardize.py, or this
            module's popular-flavored one below).
        audio_extension: The library's audio extension ('.flac' or
            '.mp3').

    Returns:
        Deduplicated, sorted album folder paths.
    """
    albums = set()
    for index, path in enumerate(tqdm(paths, desc="Finding albums", unit="path"), start=1):
        albums.update(find_album_folders_quiet(path, audio_extension))
        if index % ALBUM_MILESTONE_INTERVAL == 0:
            logger.info(f"Resolved {index} of {len(paths)} scoped path(s) so far...")
    return sorted(albums)


def read_scoped_album_paths(file_list_path: str) -> list[str]:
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
        file_list_path: Path to a popular report CSV.

    Returns:
        Unique, non-empty path strings, in the order first seen.
    """
    seen = []
    with open(file_list_path, 'r', encoding='utf-8-sig') as csvfile:
        reader = csv.DictReader(csvfile)
        for row in reader:
            path = (row.get('path') or '').strip()
            if path and path not in seen:
                seen.append(path)
    return seen

def _is_keep_file(name: str, library_format: "LibraryFormat") -> bool:
    """
    Whether a file keeps the subfolder holding it from being deleted: its
    extension is one the library's album folders may hold (for lossless
    .flac, .cue, .log, .pdf; for lossy .mp3, .pdf -- see
    config/library-schema.yml). Allowed file names such as README.txt do
    not count.

    Args:
        name: A file name, without its folder.
        library_format: The copy of the library being standardized.

    Returns:
        Whether the file is one to keep.
    """
    return os.path.splitext(name)[1].lower() in library_format.allowed_extensions

def _is_core_keep_file(name: str, library_format: "LibraryFormat") -> bool:
    """
    Whether a file is a keep file (see _is_keep_file) that is not a .cue or
    .log. For a disc folder these are the files that make it worth keeping
    when it holds no audio (a .pdf of scans); a .cue or .log describes a
    disc and is only worth keeping with that disc's audio.

    Args:
        name: A file name, without its folder.
        library_format: The copy of the library being standardized.

    Returns:
        Whether the file is a keep file other than .cue and .log.
    """
    return _is_keep_file(name, library_format) and os.path.splitext(name)[1].lower() not in ('.cue', '.log')

def _dir_contains_keep_file(path: str, library_format: "LibraryFormat", core_only: bool = False) -> bool:
    """
    True if path holds a keep file (see _is_keep_file) anywhere inside it.

    Args:
        path: Folder to search.
        library_format: The copy of the library being standardized.
        core_only: True to ignore .cue and .log files (see _is_core_keep_file).

    Returns:
        Whether a keep file was found.
    """
    is_keep = _is_core_keep_file if core_only else _is_keep_file
    for _dirpath, dirnames, filenames in os.walk(path):
        prune_excluded_dirs(dirnames)
        if any(is_keep(name, library_format) for name in filenames):
            return True
    return False

def scan_album_tree(
    album_path: str, library_format: "LibraryFormat"
) -> tuple[list[tuple[str, str]], dict[str, bool], dict[str, tuple[list[str], list[str]]]]:
    """
    One os.walk of an album folder -- the single listing pass every
    per-album check draws from, instead of each running its own
    os.listdir / os.walk.

    Args:
        album_path: The album folder.
        library_format: The copy of the library being standardized. It
            sets which audio files are collected, which files keep a
            subfolder, and whether .cue/.log files are listed at all (not
            in lossy, where they are not allowed).

    Returns:
        (audio_files, subfolders, cue_log_by_dir).
            audio_files (list): (dirpath, filename) for every audio file
                of the library's format, in walk order, sorted by name
                within each directory.
            subfolders (dict): {immediate-subdir-name: holds_keep_file}.
                A disc-like subdir (parse_disc_number) is True iff audio or
                another keep file other than .cue and .log (a .pdf) sits
                anywhere under it, so a disc folder with no audio and
                nothing but .cue/.log files (or nothing) reads False. Any
                other subdir is True iff a keep file (_is_keep_file) sits
                anywhere under it. Every immediate subdir appears, even an
                empty one.
            cue_log_by_dir (dict): {dirpath: (cue_names, log_names)} for
                the album folder itself and each immediate disc-like
                subfolder -- the only places plan_cue_log looks. Both
                lists are always empty when the format does not allow
                .cue/.log files.
    """
    list_cue = '.cue' in library_format.allowed_extensions
    list_log = '.log' in library_format.allowed_extensions
    audio_files = []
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
                subfolders[name] = False

        cues, logs, holds_keep, holds_core = [], [], False, False
        for name in sorted(filenames):
            low = name.lower()
            if low.endswith(library_format.audio_extension):
                audio_files.append((dirpath, name))
            elif list_cue and low.endswith('.cue'):
                cues.append(name)
            elif list_log and low.endswith('.log'):
                logs.append(name)
            if _is_keep_file(name, library_format):
                holds_keep = True
                if _is_core_keep_file(name, library_format):
                    holds_core = True

        if top is not None:
            # A disc folder is kept for audio or a .pdf; any other subfolder
            # is kept for any keep file.
            if holds_core or (holds_keep and parse_disc_number(top) is None):
                subfolders[top] = True
        if is_album_root or (is_immediate and parse_disc_number(rel) is not None):
            cue_log_by_dir[dirpath] = (cues, logs)

    return audio_files, subfolders, cue_log_by_dir

def album_subfolder_keepmap(album_path: str, library_format: "LibraryFormat") -> dict[str, bool]:
    """
    Map each immediate subdirectory of an album folder to whether it holds
    a keep file (see _is_keep_file) anywhere inside it.

    A disc folder (parse_disc_number matches its name) maps to True iff it
    holds audio or another keep file other than .cue and .log (a .pdf), the
    same rule as scan_album_tree; a disc folder with nothing else than
    .cue/.log files (or nothing) maps to False. Any other subfolder maps to
    True iff it holds any keep file -- so live mode can tell an "Artwork"
    folder it may delete from a "Bonus" folder holding audio it must not.
    Returns {} if album_path cannot be listed.

    Args:
        album_path: Path to an album directory.
        library_format: The copy of the library being standardized.

    Returns:
        {subfolder_name: bool}.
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
        result[name] = _dir_contains_keep_file(
            path, library_format, core_only=parse_disc_number(name) is not None
        )
    return result

def parse_track_number(value: Any) -> Optional[int]:
    """
    Parse a track-number value to an int, or None when it cannot be parsed.

    Accepts a bare number ("7", "07") or a "number/total" form ("7/12"),
    with surrounding whitespace. Returns None for empty, missing, or
    non-numeric values (including the pandas NaN an empty spreadsheet cell
    becomes).

    Args:
        value: Track-number value (str, int, float, or None).

    Returns:
        The track number, or None if not parseable.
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

def track_pad_width(track_numbers: Iterable[Any]) -> int:
    """
    Zero-pad width for a set of track numbers: len(str(highest number)),
    minimum 1. Mirrors the disc-number padding used for "Disc NN" folders,
    so every track in an album is padded to the album's widest track number.

    Args:
        track_numbers: Iterable of parsed track numbers; None entries and
            non-int values are ignored.

    Returns:
        Number of digits to pad track numbers to (1 when the iterable
            has no usable numbers).
    """
    numbers = [n for n in track_numbers if isinstance(n, int) and not isinstance(n, bool)]
    if not numbers:
        return 1
    return len(str(max(numbers)))

MISSING_CHECKSUM_MD5 = '0' * 32

def get_audio_md5(audio: FLAC) -> str:
    """
    Get the FLAC STREAMINFO audio checksum as a hex string.

    This is the MD5 of the decoded audio samples, computed by the encoder
    and stored in the file. It is unaffected by tag edits or renames, and
    only changes if the audio itself is re-encoded.

    Args:
        audio: An open FLAC file.

    Returns:
        32-character hex string.
    """
    return f"{audio.info.md5_signature:032x}"

def is_missing_checksum(audio_md5: str) -> bool:
    """
    Check whether an audio checksum is the all-zero value some encoders leave behind instead of computing one.

    Args:
        audio_md5: A checksum from get_audio_md5.

    Returns:
        True if the checksum is the missing (all-zero) value.
    """
    return audio_md5 == MISSING_CHECKSUM_MD5

def repair_missing_checksum(path: str) -> tuple[Optional[str], Optional[str]]:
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
        path: Path to a FLAC file with a missing audio checksum.

    Returns:
        (new_md5, error)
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

def find_files_with_empty_tags(search_dir: str) -> None:
    """
    Find FLAC files that have a tag with no value, and list them in empty_tags.csv.

    Also lists unreadable files in corrupt_files.csv, both in the current folder.

    Args:
        search_dir: Folder to search.
    """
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

def remove_empty_tags() -> None:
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

def same_fs_object(path_a: str, path_b: str) -> bool:
    """
    True when both paths resolve to the same file on disk.

    Used to tell a real name collision apart from a rename that only
    changes case: on a case-insensitive share os.path.exists(dest) is
    already true because dest resolves back to src itself. Shared by
    standardize.py and standardize_popular.py's rename/move apply logic.

    Args:
        path_a: First path.
        path_b: Second path.

    Returns:
        Whether both paths are the same object on disk.
    """
    try:
        return os.path.samefile(path_a, path_b)
    except OSError:
        return False


def rename_case_only(src: str, dest: str) -> list[str]:
    """
    Rename src -> dest when the two names differ only by case (or another
    form the share folds together), so dest already appears to exist
    because it resolves to src. A direct os.rename is refused or a no-op
    on such a share, so move src to a temporary name first.

    If dest still resolves to something once src is out of the way, it was
    a genuinely separate file after all: undo and report the collision.

    Args:
        src: Current path.
        dest: Target path.

    Returns:
        Error message strings (empty on success).
    """
    parent = os.path.dirname(dest) or '.'
    temp_path = os.path.join(parent, f".std_rename_{uuid.uuid4().hex}")
    try:
        os.rename(src, temp_path)
    except OSError as e:
        return [f"{src} -> {dest}: {e}"]
    if real_path(dest) is not None:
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


def find_cue_log_files(directory: str) -> tuple[list[str], list[str]]:
    """
    Return (cues, logs): base filenames of the .cue and .log files directly
    in directory, matched case-insensitively, each list sorted.

    Args:
        directory: Directory to list.

    Returns:
        (list of .cue filenames, list of .log filenames).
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


def rename_within(directory: str, old_name: str, new_name: str, is_file: bool) -> list[str]:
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
        directory: Folder both names live in.
        old_name: Current entry name.
        new_name: Target entry name.
        is_file: True to require a file at the source, False a dir.

    Returns:
        error message strings (empty on success / no-op).
    """
    # real_path: old_name or new_name can be NFC text while this mount lists
    # the entry as NFD (macOS over SMB); resolve both before testing them.
    src = real_path(os.path.join(directory, old_name)) or os.path.join(directory, old_name)
    dest = os.path.join(directory, new_name)
    exists = os.path.isfile if is_file else os.path.isdir
    if not exists(src):
        return [f"missing source: {src}"]
    if filenames_match(old_name, new_name):
        return []
    existing_dest = real_path(dest)
    if existing_dest is not None:
        if not same_fs_object(src, existing_dest):
            return [f"destination already exists: {dest}"]
        return rename_case_only(src, dest)
    try:
        os.rename(src, dest)
    except OSError as e:
        return [f"{src} -> {dest}: {e}"]
    return []
