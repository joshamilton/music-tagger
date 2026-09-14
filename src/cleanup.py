################################################################################
### cleanup.py
### Copyright (c) 2025, Joshua J Hamilton
### This utility program finds and removes files that are not flac, cue, log or
### pdf. In addition, it renames files with uppercase extensions to lowercase,
### and strips any FLAC tag not allowed for the given --library-type (the
### allowed tag lists live in config/library-schema.yml).
### The script can be run in dry-run mode to generate a report without making
### any changes to the filesystem.
################################################################################

################################################################################
### Import packages
################################################################################
import csv
import logging
import os
from collections import defaultdict

from mutagen.flac import FLAC, Padding

from schema import get_schema
from utils import (
    TRACK_MILESTONE_INTERVAL,
    load_file_list,
    run_in_pool,
    walk_with_progress,
    write_file_list,
)

logger = logging.getLogger(__name__)

################################################################################
### Constants
################################################################################

VALID_EXTENSIONS = {'.flac', '.log', '.cue', '.pdf'}
VALID_FILES = {'README.txt', 'Setlist Info.txt'}

################################################################################
### Discovery and classification
################################################################################

def discover_files(directory):
    """Walk directory once, with progress, and return every file path found."""
    logger.info('Scanning directory for files to process...')
    paths = []
    for root, _, files in walk_with_progress(directory, desc="Scanning directory", unit="folder"):
        for file in files:
            paths.append(os.path.join(root, file))
    return paths


def classify_file(file_path):
    """
    Classify one file by name only (no I/O): 'rename' if it has an allowed
    extension written in the wrong case, 'delete' if its extension/name
    isn't on the allowed list, else None (already fine).
    """
    file = os.path.basename(file_path)
    ext = os.path.splitext(file)[1]
    if ext.lower() in VALID_EXTENSIONS or file in VALID_FILES:
        if ext != ext.lower():
            return 'rename'
        return None
    return 'delete'


def classify_paths(paths):
    """
    Classify every path (from a fresh walk or a cached --file-list) into
    rename candidates, delete candidates, and FLAC paths (any case) for the
    tag/padding scan.

    Returns:
        tuple: (files_to_rename, files_to_delete, flac_paths), each sorted.
    """
    files_to_rename = []
    files_to_delete = []
    flac_paths = []
    for file_path in paths:
        if file_path.lower().endswith('.flac'):
            flac_paths.append(file_path)
        kind = classify_file(file_path)
        if kind == 'rename':
            files_to_rename.append(file_path)
            logger.debug(f"Rename candidate (uppercase extension): {file_path}")
        elif kind == 'delete':
            files_to_delete.append(file_path)
            logger.debug(f"Delete candidate (disallowed file): {file_path}")
    return sorted(files_to_rename), sorted(files_to_delete), sorted(flac_paths)


def resolve_paths(args):
    """
    The file list for a cleanup run: read from --file-list when given
    (skipping the discovery walk), else discovered under --dir. Writes the
    list to --file-list-out when set, so a later run can pass it back as
    --file-list.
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

def rename_files(files, jobs=1):
    """
    Lowercase the extension of every file in files. Returns (busy_files,
    renamed_map): paths that could not be renamed because they were busy,
    and {old_path: new_path} for every file actually renamed -- the caller
    uses renamed_map to keep any already-discovered FLAC path in sync.
    """
    def _rename(file):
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


def delete_files(files, jobs=1):
    def _delete(file):
        try:
            os.remove(file)
            return None
        except OSError as e:
            if e.errno == 16:  # Resource busy
                return file
            raise

    results = run_in_pool(files, _delete, jobs=jobs, desc="Deleting files", unit="file")
    return sorted(f for f in results if f)


def generate_report(files_to_rename, files_to_delete, busy_files_rename, busy_files_delete, output_dir):
    with open(os.path.join(output_dir, "rename.txt"), "w") as rename_file:
        rename_file.write("Files to be renamed:\n")
        for file in files_to_rename:
            base, ext = os.path.splitext(file)
            rename_file.write(f"{file} -> {base + ext.lower()}\n")

    with open(os.path.join(output_dir, "delete.txt"), "w") as delete_file:
        delete_file.write("Files to be deleted:\n")
        for file in files_to_delete:
            delete_file.write(f"{file}\n")

    with open(os.path.join(output_dir, "busy.txt"), "w") as busy_file:
        busy_file.write("Files that are busy and could not be processed:\n")
        busy_file.write("Renaming:\n")
        for file in busy_files_rename:
            busy_file.write(f"{file}\n")
        busy_file.write("\nDeleting:\n")
        for file in busy_files_delete:
            busy_file.write(f"{file}\n")

################################################################################
### FLAC scan: disallowed tags + missing padding, one open per file
################################################################################

def _scan_one_flac(path, allowed_lower):
    """
    Open one FLAC once; return (path, tag_actions, needs_padding, error).
    Self-describing (carries its own path) so callers don't need to
    correlate results back to inputs by position once threaded.
    """
    try:
        audio = FLAC(path)
    except Exception as e:
        return path, [], False, f"{path}: failed to open ({e})"

    actions = []
    if audio.tags is not None:
        for key in audio.tags.keys():
            if key.lower() not in allowed_lower:
                actions.append({'path': path, 'tag': key})

    needs_padding = not any(isinstance(block, Padding) for block in audio.metadata_blocks)
    return path, actions, needs_padding, None


def scan_flac_files(flac_paths, schema, jobs=1):
    """
    Scan every FLAC for disallowed tags (not on schema.allowed_tags) and a
    missing PADDING block, with a single open per file.

    Args:
        flac_paths (list): Paths to scan.
        schema (LibrarySchema): Schema for this run's --library-type.
        jobs (int): Worker threads; see utils.run_in_pool.

    Returns:
        tuple: (tag_actions, padding_paths, errors), each sorted for a
            stable report regardless of thread completion order.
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

    tag_actions.sort(key=lambda a: (a['path'], a['tag']))
    padding_paths.sort()
    errors.sort()
    return tag_actions, padding_paths, errors


def write_tag_report(actions, output_dir):
    with open(os.path.join(output_dir, "tags.csv"), "w", newline='', encoding='utf-8-sig') as csvfile:
        writer = csv.writer(csvfile)
        writer.writerow(['path', 'tag'])
        for action in actions:
            writer.writerow([action['path'], action['tag']])


def write_padding_report(paths, output_dir):
    with open(os.path.join(output_dir, "padding.csv"), "w", newline='', encoding='utf-8-sig') as csvfile:
        writer = csv.writer(csvfile)
        writer.writerow(['path'])
        for path in paths:
            writer.writerow([path])

################################################################################
### FLAC fixes: strip disallowed tags + add padding, one open+save per file
################################################################################

def apply_flac_fixes(tag_actions, padding_paths, jobs=1):
    """
    Apply the planned tag removals and padding repairs. A file needing
    either (or both) is opened and saved exactly once: disallowed tags are
    stripped, then the file is saved, which also makes mutagen add a
    default padding block if the file didn't already have one.

    Returns:
        list: Error messages (empty on full success), sorted by path.
    """
    remove_lower_by_path = defaultdict(set)
    for action in tag_actions:
        remove_lower_by_path[action['path']].add(action['tag'].lower())
    affected_paths = sorted(set(remove_lower_by_path) | set(padding_paths))

    def _apply(path):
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

        try:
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
### Define run function
################################################################################

def run(args):
    """
    Run cleanup: rename uppercase extensions, delete non-music files, and
    strip any FLAC tag not allowed for this library type (see
    config/library-schema.yml), plus repair any FLAC missing a padding
    block. Scanning and applying fixes run on a thread pool (--jobs); the
    file list can come from a fresh walk of --dir or a cached --file-list.

    Args:
        args (argparse.Namespace): Parsed arguments with dir, dry_run,
            library_type, and optionally jobs, file_list, file_list_out.
    """
    schema = get_schema(args.library_type)
    jobs = getattr(args, 'jobs', 1) or 1

    paths = resolve_paths(args)
    files_to_rename, files_to_delete, flac_paths = classify_paths(paths)

    if args.dry_run:
        generate_report(files_to_rename, files_to_delete, [], [], args.dir)
        logger.info(f"Dry run complete. {len(files_to_rename)} files to be renamed and {len(files_to_delete)} files to be deleted.")
    else:
        busy_files_rename, renamed_map = rename_files(files_to_rename, jobs=jobs)
        busy_files_delete = delete_files(files_to_delete, jobs=jobs)
        flac_paths = sorted(renamed_map.get(path, path) for path in flac_paths)
        generate_report(files_to_rename, files_to_delete, busy_files_rename, busy_files_delete, args.dir)
        logger.info(f"Operation complete. {len(files_to_rename)} files renamed, {len(files_to_delete)} files deleted, and {len(busy_files_rename) + len(busy_files_delete)} files could not be processed due to being busy.")

    tag_actions, padding_paths, scan_errors = scan_flac_files(flac_paths, schema, jobs=jobs)
    write_tag_report(tag_actions, args.dir)
    write_padding_report(padding_paths, args.dir)
    affected_files = len({action['path'] for action in tag_actions} | set(padding_paths))

    if args.dry_run:
        logger.info(f"Dry run: {len(tag_actions)} disallowed tag(s) and {len(padding_paths)} missing padding block(s) across {affected_files} file(s) would be fixed.")
    else:
        apply_errors = apply_flac_fixes(tag_actions, padding_paths, jobs=jobs)
        scan_errors = sorted(scan_errors + apply_errors)
        logger.info(f"Fixed {len(tag_actions)} disallowed tag(s) and {len(padding_paths)} missing padding block(s) across {affected_files} file(s).")

    for message in scan_errors:
        logger.error(f"Error: {message}")
