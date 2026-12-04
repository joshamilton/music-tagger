################################################################################
### cleanup.py
### Copyright (c) 2025, Joshua J Hamilton
### This utility program finds and removes files that an album folder may not
### hold, for the copy of the library named by --library-format (lossless:
### FLAC; lossy: MP3). The allowed files for each copy, and the allowed FLAC
### tags for each --library-type, live in config/library-schema.yml. It also
### renames files with uppercase extensions to lowercase, and removes tags that
### are not allowed. A FLAC keeps only its own Vorbis comments, and only those
### on the schema's list; any ID3v2, ID3v1, APEv2, or Lyrics3 tag attached to
### it is removed, and so is any embedded picture (cover art). An MP3 keeps only its one ID3v2 tag, with only the popular
### frames; every other tag attached to it is removed. Every tag removed is
### listed in cleanup_tags.csv.
### Files directly in the library root (catalog databases, reports) are never
### deleted. The script can be run in dry-run mode to generate reports without
### making any changes to the filesystem.
################################################################################

################################################################################
### Import packages
################################################################################
import argparse
import csv
import logging
import os
from collections import defaultdict
from typing import Iterable, Optional

from mutagen.flac import FLAC, Padding
from mutagen.id3 import PictureType

from audio_backend import (
    FLAC_FORMAT,
    POPULAR_FRAME_MAP,
    TAG_APEV2,
    TAG_ID3V1,
    TAG_ID3V2,
    MP3Audio,
    TagBlock,
    apev2_keys,
    find_tag_blocks,
    remove_byte_range,
    truncate_at,
)
from popular import find_library_root
from schema import LibraryFormat, LibrarySchema, get_schema, resolve_library_format
from utils import (
    TRACK_MILESTONE_INTERVAL,
    load_file_list,
    normalize_nfc,
    run_in_pool,
    walk_with_progress,
    write_file_list,
)

logger = logging.getLogger(__name__)

################################################################################
### Constants
################################################################################

# Report file names, written to --output-dir. Each starts with the tool's
# name, so several tools can write reports to the same library root.
RENAME_REPORT = 'cleanup_rename.txt'
DELETE_REPORT = 'cleanup_delete.txt'
BUSY_REPORT = 'cleanup_busy.txt'
TAG_REPORT = 'cleanup_tags.csv'
PADDING_REPORT = 'cleanup_padding.csv'
TAG_REPORT_COLUMNS = ['path', 'tag_type', 'tag']

# The ID3v2 frames an MP3 may keep: one per popular tag.
ALLOWED_FRAME_IDS = frozenset(POPULAR_FRAME_MAP.values())

# tag_type of a FLAC's own tags in cleanup_tags.csv. The other types are the
# tag block kinds from audio_backend: ID3v2, ID3v1, APEv2, Lyrics3.
TAG_VORBIS = 'Vorbis'

# tag_type of a FLAC's embedded picture (a PICTURE metadata block, such as
# cover art) in cleanup_tags.csv. The tag column holds the picture type, for
# example COVER_FRONT.
TAG_PICTURE = 'Picture'

# The tag column for a tag block removed as a whole, when there are no item
# names to list (every tag block except APEv2).
WHOLE_TAG = '(entire tag)'

################################################################################
### Discovery and classification
################################################################################

def discover_files(directory: str) -> list[str]:
    """
    Walk directory once, with progress, and return every file path found.

    Args:
        directory: Folder to walk.

    Returns:
        Every file path found.
    """
    logger.info('Scanning directory for files to process...')
    paths = []
    for root, _, files in walk_with_progress(directory, desc="Scanning directory", unit="folder"):
        for file in files:
            paths.append(os.path.join(root, file))
    return paths


def classify_file(file_path: str, library_format: LibraryFormat) -> Optional[str]:
    """
    Classify one file by name only (no I/O): 'rename' if it has an allowed
    extension written in the wrong case, 'delete' if its extension/name
    isn't on the allowed list for this copy of the library, else None
    (already fine).

    Args:
        file_path: Path to the file.
        library_format: The copy of the library being cleaned.

    Returns:
        'rename', 'delete', or None.
    """
    file = os.path.basename(file_path)
    ext = os.path.splitext(file)[1]
    if library_format.is_allowed_file(file):
        if ext != ext.lower():
            return 'rename'
        return None
    return 'delete'


def is_in_library_root(file_path: str, root_dir: str) -> bool:
    """
    Whether a file sits directly in the library root (not in a folder below
    it). Such files -- catalog databases, reports -- are never deleted.

    Args:
        file_path: Path to the file.
        root_dir: The library root, as an absolute path.

    Returns:
        True if the file's folder is the library root.
    """
    # normalize_nfc: a path from an SMB share, or from a --file-list, can be
    # NFD while --dir was typed as NFC; compare in one form.
    folder = normalize_nfc(os.path.dirname(os.path.abspath(file_path)))
    return folder == normalize_nfc(os.path.abspath(root_dir))


def classify_paths(
    paths: list[str], library_format: LibraryFormat, root_dir: str
) -> tuple[list[str], list[str], list[str], list[str]]:
    """
    Classify every path (from a fresh walk or a cached --file-list) into
    rename candidates, delete candidates, and audio paths (this copy's audio
    extension, any case) for the tag scan. A disallowed file directly in the
    library root is kept, not deleted, and listed separately.

    Args:
        paths: Every file path found.
        library_format: The copy of the library being cleaned.
        root_dir: The library root, as an absolute path.

    Returns:
        (files_to_rename, files_to_delete, audio_paths, kept_in_root),
        each sorted.
    """
    files_to_rename = []
    files_to_delete = []
    audio_paths = []
    kept_in_root = []
    for file_path in paths:
        if file_path.lower().endswith(library_format.audio_extension):
            audio_paths.append(file_path)
        kind = classify_file(file_path, library_format)
        if kind == 'rename':
            files_to_rename.append(file_path)
            logger.debug(f"Rename candidate (uppercase extension): {file_path}")
        elif kind == 'delete':
            if is_in_library_root(file_path, root_dir):
                kept_in_root.append(file_path)
                logger.debug(f"Kept (directly in the library root): {file_path}")
            else:
                files_to_delete.append(file_path)
                logger.debug(f"Delete candidate (disallowed file): {file_path}")
    return sorted(files_to_rename), sorted(files_to_delete), sorted(audio_paths), sorted(kept_in_root)


def resolve_paths(args: argparse.Namespace) -> list[str]:
    """
    The file list for a cleanup run: read from --file-list when given
    (skipping the discovery walk), else discovered under --dir. Writes the
    list to --file-list-out when set, so a later run can pass it back as
    --file-list.

    Args:
        args: Parsed arguments (dir, and optionally file_list,
            file_list_out).

    Returns:
        The file paths to process.
    """
    file_list = getattr(args, 'file_list', None)
    if file_list:
        paths = load_file_list(file_list)
        logger.info(
            f"--file-list {file_list}: {len(paths)} file(s); skipping discovery walk."
        )
    else:
        paths = discover_files(args.dir)
    out = getattr(args, 'file_list_out', None)
    if out:
        write_file_list(out, paths)
        logger.info(f"Wrote {len(paths)} file path(s) to {out}.")
    return paths

################################################################################
### Rename / delete non-music files
################################################################################

def rename_files(files: list[str], jobs: int = 1) -> tuple[list[str], dict[str, str]]:
    """
    Lowercase the extension of every file in files.

    Args:
        files: Paths to rename.
        jobs: Worker threads; see utils.run_in_pool.

    Returns:
        (busy_files, renamed_map): paths that could not be renamed because
        they were busy, and {old_path: new_path} for every file actually
        renamed -- the caller uses renamed_map to keep any
        already-discovered FLAC path in sync.
    """
    def _rename(file: str) -> tuple[str, str, Optional[str]]:
        """Rename one file via a temporary name; returns (old, new, 'busy' or None)."""
        base, ext = os.path.splitext(file)
        new_file = base + ext.lower()
        if file == new_file:
            return file, new_file, None
        temp_file = base + ".tmp"
        try:
            os.rename(file, temp_file)
            os.rename(temp_file, new_file)
            return file, new_file, None
        except OSError as e:
            if e.errno == 16:  # Resource busy
                return file, file, 'busy'
            raise

    results = run_in_pool(files, _rename, jobs=jobs, desc="Renaming files", unit="file")
    busy_files = sorted(old for old, _new, status in results if status == 'busy')
    renamed_map = {old: new for old, new, status in results if status is None and old != new}
    return busy_files, renamed_map


def delete_files(files: list[str], jobs: int = 1) -> list[str]:
    """
    Delete every file in files.

    Args:
        files: Paths to delete.
        jobs: Worker threads; see utils.run_in_pool.

    Returns:
        Sorted paths that could not be deleted because they were busy.
    """
    def _delete(file: str) -> Optional[str]:
        """Delete one file; returns its path if it was busy, else None."""
        try:
            os.remove(file)
            return None
        except OSError as e:
            if e.errno == 16:  # Resource busy
                return file
            raise

    results = run_in_pool(files, _delete, jobs=jobs, desc="Deleting files", unit="file")
    return sorted(f for f in results if f)


def generate_report(
    files_to_rename: list[str],
    files_to_delete: list[str],
    busy_files_rename: list[str],
    busy_files_delete: list[str],
    output_dir: str,
) -> None:
    """
    Write cleanup_rename.txt, cleanup_delete.txt, and cleanup_busy.txt to
    output_dir.

    Args:
        files_to_rename: Files whose extension is (or was) being lowercased.
        files_to_delete: Files that are (or were) being deleted.
        busy_files_rename: Files that could not be renamed because they were busy.
        busy_files_delete: Files that could not be deleted because they were busy.
        output_dir: Folder to write the three text files to.
    """
    with open(os.path.join(output_dir, RENAME_REPORT), "w") as rename_file:
        rename_file.write("Files to be renamed:\n")
        for file in files_to_rename:
            base, ext = os.path.splitext(file)
            rename_file.write(f"{file} -> {base + ext.lower()}\n")

    with open(os.path.join(output_dir, DELETE_REPORT), "w") as delete_file:
        delete_file.write("Files to be deleted:\n")
        for file in files_to_delete:
            delete_file.write(f"{file}\n")

    with open(os.path.join(output_dir, BUSY_REPORT), "w") as busy_file:
        busy_file.write("Files that are busy and could not be processed:\n")
        busy_file.write("Renaming:\n")
        for file in busy_files_rename:
            busy_file.write(f"{file}\n")
        busy_file.write("\nDeleting:\n")
        for file in busy_files_delete:
            busy_file.write(f"{file}\n")

################################################################################
### Tag rows: one per tag to remove, for cleanup_tags.csv
################################################################################

def _tag_row(path: str, tag_type: str, tag: str) -> dict[str, str]:
    """One row of cleanup_tags.csv."""
    return {'path': path, 'tag_type': tag_type, 'tag': tag}


def _tag_block_rows(path: str, blocks: Iterable[TagBlock]) -> list[dict[str, str]]:
    """
    Rows for tag blocks that are removed as a whole. An APEv2 tag gets one
    row per item, when its items can be read; every other block, one row.

    Args:
        path: The file's path.
        blocks: The tag blocks to remove.

    Returns:
        The rows.
    """
    rows = []
    for block in blocks:
        items = None
        if block.kind == TAG_APEV2:
            try:
                items = apev2_keys(path)
            except Exception:
                items = None
        if items:
            rows.extend(_tag_row(path, block.kind, item) for item in items)
        else:
            rows.append(_tag_row(path, block.kind, WHOLE_TAG))
    return rows


def _sort_rows(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Sort rows for a stable report regardless of thread completion order."""
    return sorted(rows, key=lambda row: (row['path'], row['tag_type'], row['tag']))


def _summarize(rows: list[dict[str, str]]) -> str:
    """' (by type: 2 APEv2, 1 ID3v1)', or '' when there are no rows."""
    counts: dict[str, int] = defaultdict(int)
    for row in rows:
        counts[row['tag_type']] += 1
    if not counts:
        return ''
    return ' (by type: ' + ', '.join(f"{counts[kind]} {kind}" for kind in sorted(counts)) + ')'


def write_tag_report(actions: list[dict[str, str]], output_dir: str) -> None:
    """
    Write cleanup_tags.csv: one row per tag removed (or, in a dry run, to be
    removed), with columns path, tag_type, and tag. tag_type is Vorbis (a
    FLAC's own tags), Picture (a FLAC's embedded picture), ID3v2, ID3v1,
    APEv2, or Lyrics3. tag is the Vorbis name, the picture type (e.g.
    'COVER_FRONT'), the ID3v2 frame (e.g. 'APIC:cover'), the APEv2 item (e.g.
    'REPLAYGAIN_TRACK_GAIN'), or '(entire tag)' for a tag removed as a whole.

    Args:
        actions: One {'path', 'tag_type', 'tag'} dict per tag.
        output_dir: Folder to write the report to.
    """
    with open(os.path.join(output_dir, TAG_REPORT), "w", newline='', encoding='utf-8-sig') as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=TAG_REPORT_COLUMNS)
        writer.writeheader()
        for action in actions:
            writer.writerow(action)


def write_padding_report(paths: list[str], output_dir: str) -> None:
    """
    Write cleanup_padding.csv, listing each FLAC that lacks a padding block.

    Args:
        paths: FLAC paths needing padding.
        output_dir: Folder to write the report to.
    """
    with open(os.path.join(output_dir, PADDING_REPORT), "w", newline='', encoding='utf-8-sig') as csvfile:
        writer = csv.writer(csvfile)
        writer.writerow(['path'])
        for path in paths:
            writer.writerow([path])


def _remove_trailing_tags(path: str) -> Optional[str]:
    """
    Remove every tag block after a file's audio, whatever their order, by
    cutting the file off where the audio ends.

    Args:
        path: Path to the file.

    Returns:
        An error message, or None on success (including when there were none).
    """
    try:
        layout = find_tag_blocks(path)
    except (OSError, ValueError) as e:
        return f"{path}: could not read its tags ({e})"
    if not layout.trailing:
        return None
    return truncate_at(path, layout.audio_end)

################################################################################
### FLAC scan: disallowed tags + missing padding, one open per file
################################################################################

def _scan_one_flac(
    path: str, allowed_lower: set[str]
) -> tuple[str, list[dict[str, str]], bool, Optional[str]]:
    """
    Read one FLAC's tags and list what cleanup would fix. Self-describing
    (carries its own path) so callers don't need to correlate results back
    to inputs by position once threaded.

    Args:
        path: Path to the FLAC file.
        allowed_lower: Lowercased Vorbis comment names that may stay.

    Returns:
        (path, tag_actions, needs_padding, error). tag_actions has one row
        per Vorbis comment not on the list, per embedded picture, and per
        foreign tag block (ID3v2, ID3v1, APEv2, Lyrics3) attached to the file.
    """
    try:
        audio = FLAC(path)
        layout = find_tag_blocks(path)
    except Exception as e:
        return path, [], False, f"{path}: failed to open ({e})"

    actions = []
    if audio.tags is not None:
        for key in audio.tags.keys():
            if key.lower() not in allowed_lower:
                actions.append(_tag_row(path, TAG_VORBIS, key))
    for picture in audio.pictures:
        # This mutagen's PictureType has no .name: str() gives 'PictureType.COVER_FRONT'.
        picture_name = str(PictureType(picture.type)).split('.')[-1]
        actions.append(_tag_row(path, TAG_PICTURE, picture_name))
    actions.extend(_tag_block_rows(path, layout.leading + layout.trailing))

    needs_padding = not any(isinstance(block, Padding) for block in audio.metadata_blocks)
    return path, actions, needs_padding, None


def scan_flac_files(
    flac_paths: list[str], schema: LibrarySchema, jobs: int = 1
) -> tuple[list[dict[str, str]], list[str], list[str]]:
    """
    Scan every FLAC for disallowed Vorbis comments (not on
    schema.allowed_tags), embedded pictures, foreign tag blocks, and a
    missing PADDING block.

    Args:
        flac_paths: Paths to scan.
        schema: Schema for this run's --library-type.
        jobs: Worker threads; see utils.run_in_pool.

    Returns:
        (tag_actions, padding_paths, errors), each sorted for a stable
        report regardless of thread completion order.
    """
    logger.info('Scanning FLAC files for disallowed tags and missing padding...')
    allowed_lower = {name.lower() for name in schema.allowed_tags}

    results = run_in_pool(
        flac_paths, lambda path: _scan_one_flac(path, allowed_lower),
        jobs=jobs, desc="Scanning FLAC files", unit="file",
        milestone_every=TRACK_MILESTONE_INTERVAL, milestone_logger=logger,
    )

    tag_actions = []
    padding_paths = []
    errors = []
    for path, actions, needs_padding, error in results:
        if error:
            errors.append(error)
            continue
        tag_actions.extend(actions)
        if needs_padding:
            padding_paths.append(path)

    return _sort_rows(tag_actions), sorted(padding_paths), sorted(errors)

################################################################################
### FLAC fixes: foreign tags, disallowed Vorbis comments, pictures, padding
################################################################################

def apply_flac_fixes(
    tag_actions: list[dict[str, str]], padding_paths: list[str], jobs: int = 1
) -> list[str]:
    """
    Apply the planned fixes to each FLAC:

    1. Tag blocks after the audio (ID3v1, APEv2, Lyrics3, appended ID3v2)
       are cut off, whatever their order.
    2. The file is saved once if it has Vorbis comments or pictures to
       remove, lacks a padding block, or has ID3v2 tags in front of the FLAC
       stream: the disallowed comments and every picture are stripped,
       mutagen adds a default padding block if there was none, and
       deleteid3=True removes the ID3v2 tags.

    The tag blocks are found again from the file itself, so what is removed
    is what is there now.

    Args:
        tag_actions: Rows from scan_flac_files.
        padding_paths: FLAC paths needing a padding block.
        jobs: Worker threads; see utils.run_in_pool.

    Returns:
        Error messages (empty on full success), sorted by path.
    """
    remove_lower_by_path = defaultdict(set)
    picture_paths = set()
    foreign_paths = set()
    for action in tag_actions:
        if action['tag_type'] == TAG_VORBIS:
            remove_lower_by_path[action['path']].add(action['tag'].lower())
        elif action['tag_type'] == TAG_PICTURE:
            picture_paths.add(action['path'])
        else:
            foreign_paths.add(action['path'])
    padding_paths = set(padding_paths)
    affected_paths = sorted(set(remove_lower_by_path) | padding_paths | picture_paths | foreign_paths)

    def _apply(path: str) -> Optional[str]:
        """Fix one FLAC; returns an error message or None."""
        has_leading_id3 = False
        if path in foreign_paths:
            error = _remove_trailing_tags(path)
            if error:
                return error
            try:
                has_leading_id3 = bool(find_tag_blocks(path).leading)
            except (OSError, ValueError) as e:
                return f"{path}: could not read its tags ({e})"
        if not (path in remove_lower_by_path or path in padding_paths
                or path in picture_paths or has_leading_id3):
            return None

        try:
            audio = FLAC(path)
        except Exception as e:
            return f"{path}: failed to open ({e})"

        remove_lower = remove_lower_by_path.get(path)
        if remove_lower and audio.tags is not None:
            tags_to_keep = {
                key: value for key, value in audio.tags.items()
                if key.lower() not in remove_lower
            }
            audio.delete()
            for key, value in tags_to_keep.items():
                audio[key] = value
        if path in picture_paths:
            audio.clear_pictures()

        try:
            if has_leading_id3:
                audio.save(deleteid3=True)
            else:
                audio.save()
        except Exception as e:
            return f"{path}: failed to save ({e})"
        return None

    results = run_in_pool(
        affected_paths, _apply, jobs=jobs, desc="Applying FLAC fixes", unit="file",
        milestone_every=TRACK_MILESTONE_INTERVAL, milestone_logger=logger,
    )
    return sorted(message for message in results if message)

################################################################################
### MP3 scan: disallowed ID3v2 frames and every other tag block
################################################################################

def _scan_one_mp3(path: str) -> tuple[str, list[dict[str, str]], Optional[str]]:
    """
    Read one MP3's tags and list what cleanup would remove. Self-describing
    (carries its own path), like _scan_one_flac.

    Args:
        path: Path to the MP3 file.

    Returns:
        (path, tag_actions, error). tag_actions has one row per ID3v2
        frame whose frame ID is not a popular frame, and per tag block
        other than the file's own (first) ID3v2 tag: further ID3v2 tags,
        and every ID3v1, APEv2, and Lyrics3 tag.
    """
    try:
        audio = MP3Audio(path)
        layout = find_tag_blocks(path)
    except Exception as e:
        return path, [], f"{path}: failed to open ({e})"

    actions = [
        _tag_row(path, TAG_ID3V2, key)
        for key in audio.frame_ids
        if key.split(':')[0] not in ALLOWED_FRAME_IDS
    ]
    actions.extend(_tag_block_rows(path, layout.leading[1:] + layout.trailing))
    return path, actions, None


def scan_mp3_files(
    mp3_paths: list[str], jobs: int = 1
) -> tuple[list[dict[str, str]], list[str]]:
    """
    Scan every MP3 for disallowed ID3v2 frames and tag blocks.

    Args:
        mp3_paths: Paths to scan.
        jobs: Worker threads; see utils.run_in_pool.

    Returns:
        (tag_actions, errors), each sorted for a stable report regardless
        of thread completion order.
    """
    logger.info('Scanning MP3 files for disallowed tags...')
    results = run_in_pool(
        mp3_paths, _scan_one_mp3,
        jobs=jobs, desc="Scanning MP3 files", unit="file",
        milestone_every=TRACK_MILESTONE_INTERVAL, milestone_logger=logger,
    )
    tag_actions = []
    errors = []
    for _path, actions, error in results:
        if error:
            errors.append(error)
            continue
        tag_actions.extend(actions)
    return _sort_rows(tag_actions), sorted(errors)


def _fix_one_mp3(path: str, rewrite_frames: bool) -> Optional[str]:
    """
    Remove every disallowed tag from one MP3, in four steps. The tag blocks
    are found again from the file before each step.

    1. If an ID3v1 tag is not the last block in the file, cut off whatever
       follows it, so mutagen can read it in step 2.
    2. If the file has disallowed frames or an ID3v1 tag, rewrite its ID3v2
       tag: keep the popular values, clear the tag, write them back, and
       save as ID3v2.4, which also removes the ID3v1 tag. The values are
       read the normal way, so an ID3v1 value fills any field the ID3v2 tag
       lacks: a file whose only tag was ID3v1 comes out with those values
       in an ID3v2.4 tag. standardize then checks the values.
    3. Remove any ID3v2 tags after the first one at the front of the file.
    4. Cut off every tag block left after the audio.

    Args:
        path: Path to the MP3 file.
        rewrite_frames: True if the scan found disallowed ID3v2 frames.

    Returns:
        An error message, or None on success.
    """
    try:
        layout = find_tag_blocks(path)
        id3v1_blocks = [block for block in layout.trailing if block.kind == TAG_ID3V1]
        if id3v1_blocks and id3v1_blocks[-1] is not layout.trailing[-1]:
            error = truncate_at(path, id3v1_blocks[-1].end)
            if error:
                return error

        if rewrite_frames or id3v1_blocks:
            audio = MP3Audio(path)
            tags = audio.tags
            kept = {key: tags[key] for key in tags.keys()} if tags is not None else {}
            audio.delete()
            for key, values in kept.items():
                audio[key] = values
            audio.save()

        layout = find_tag_blocks(path)
        for block in reversed(layout.leading[1:]):
            error = remove_byte_range(path, block.start, block.end)
            if error:
                return error
    except Exception as e:
        return f"{path}: failed to fix its tags ({e})"
    return _remove_trailing_tags(path)


def apply_mp3_fixes(tag_actions: list[dict[str, str]], jobs: int = 1) -> list[str]:
    """
    Remove every tag the scan listed from each MP3 (see _fix_one_mp3).

    Args:
        tag_actions: Rows from scan_mp3_files.
        jobs: Worker threads; see utils.run_in_pool.

    Returns:
        Error messages (empty on full success), sorted by path.
    """
    frame_paths = {
        action['path'] for action in tag_actions
        if action['tag_type'] == TAG_ID3V2 and action['tag'] != WHOLE_TAG
    }
    affected_paths = sorted({action['path'] for action in tag_actions})
    results = run_in_pool(
        affected_paths, lambda path: _fix_one_mp3(path, path in frame_paths),
        jobs=jobs, desc="Applying MP3 fixes", unit="file",
        milestone_every=TRACK_MILESTONE_INTERVAL, milestone_logger=logger,
    )
    return sorted(message for message in results if message)

################################################################################
### Define run function
################################################################################

def _clean_flac_tags(
    flac_paths: list[str], schema: LibrarySchema, output_dir: str, dry_run: bool, jobs: int
) -> list[str]:
    """
    Scan every FLAC for disallowed tags and a missing padding block, write
    cleanup_tags.csv and cleanup_padding.csv, and fix both unless dry_run.

    Args:
        flac_paths: FLAC paths to scan.
        schema: Schema for this run's --library-type.
        output_dir: Folder for the reports.
        dry_run: True to report only.
        jobs: Worker threads.

    Returns:
        Error messages from scanning and fixing.
    """
    tag_actions, padding_paths, errors = scan_flac_files(flac_paths, schema, jobs=jobs)
    write_tag_report(tag_actions, output_dir)
    write_padding_report(padding_paths, output_dir)
    affected_files = len({action['path'] for action in tag_actions} | set(padding_paths))
    by_type = _summarize(tag_actions)

    if dry_run:
        logger.info(f"Dry run: {len(tag_actions)} disallowed tag(s) and {len(padding_paths)} missing padding block(s) across {affected_files} file(s) would be fixed.{by_type}")
        return errors
    apply_errors = apply_flac_fixes(tag_actions, padding_paths, jobs=jobs)
    logger.info(f"Fixed {len(tag_actions)} disallowed tag(s) and {len(padding_paths)} missing padding block(s) across {affected_files} file(s).{by_type}")
    return errors + apply_errors


def _clean_mp3_tags(mp3_paths: list[str], output_dir: str, dry_run: bool, jobs: int) -> list[str]:
    """
    Scan every MP3 for disallowed tags, write cleanup_tags.csv, and remove
    them unless dry_run.

    Args:
        mp3_paths: MP3 paths to scan.
        output_dir: Folder for the reports.
        dry_run: True to report only.
        jobs: Worker threads.

    Returns:
        Error messages from scanning and fixing.
    """
    tag_actions, errors = scan_mp3_files(mp3_paths, jobs=jobs)
    write_tag_report(tag_actions, output_dir)
    affected_files = len({action['path'] for action in tag_actions})
    counts = f"{len(tag_actions)} disallowed tag(s) across {affected_files} file(s)"

    if dry_run:
        logger.info(f"Dry run: {counts} would be removed.{_summarize(tag_actions)}")
        return errors
    apply_errors = apply_mp3_fixes(tag_actions, jobs=jobs)
    logger.info(f"Removed {counts}.{_summarize(tag_actions)}")
    return errors + apply_errors


def run(args: argparse.Namespace) -> None:
    """
    Run cleanup: rename uppercase extensions, delete files this copy of the
    library may not hold (never files directly in the library root), and
    remove tags that are not allowed -- for FLAC, Vorbis comments not on
    the schema's list for this library type and every foreign tag block
    (ID3v2, ID3v1, APEv2, Lyrics3), plus a missing padding block repaired;
    for MP3, ID3v2 frames that are not popular frames, and every tag block
    but its own ID3v2 tag. Every tag removed is listed in cleanup_tags.csv.
    Scanning and applying fixes run on a thread pool (--jobs); the file list
    can come from a fresh walk of --dir or a cached --file-list.

    Args:
        args: Parsed arguments with dir, dry_run, library_type, and
            optionally library_format, output_dir, jobs, file_list,
            file_list_out.
    """
    schema = get_schema(args.library_type)
    library_format = resolve_library_format(args.library_type, getattr(args, 'library_format', None))
    jobs = getattr(args, 'jobs', 1) or 1
    root_dir = find_library_root(args.dir, schema)
    output_dir = getattr(args, 'output_dir', None) or root_dir
    logger.info(f"Library root: {root_dir} ({library_format.name}). Reports go to {output_dir}.")

    paths = resolve_paths(args)
    files_to_rename, files_to_delete, audio_paths, kept_in_root = classify_paths(paths, library_format, root_dir)
    if kept_in_root:
        logger.info(f"Kept {len(kept_in_root)} file(s) directly in the library root; files there are never deleted.")

    if args.dry_run:
        generate_report(files_to_rename, files_to_delete, [], [], output_dir)
        logger.info(f"Dry run complete. {len(files_to_rename)} files to be renamed and {len(files_to_delete)} files to be deleted.")
    else:
        busy_files_rename, renamed_map = rename_files(files_to_rename, jobs=jobs)
        busy_files_delete = delete_files(files_to_delete, jobs=jobs)
        audio_paths = sorted(renamed_map.get(path, path) for path in audio_paths)
        generate_report(files_to_rename, files_to_delete, busy_files_rename, busy_files_delete, output_dir)
        logger.info(f"Operation complete. {len(files_to_rename)} files renamed, {len(files_to_delete)} files deleted, and {len(busy_files_rename) + len(busy_files_delete)} files could not be processed due to being busy.")

    if library_format.audio_extension == FLAC_FORMAT.extension:
        errors = _clean_flac_tags(audio_paths, schema, output_dir, args.dry_run, jobs)
    else:
        errors = _clean_mp3_tags(audio_paths, output_dir, args.dry_run, jobs)

    for message in sorted(errors):
        logger.error(f"Error: {message}")
