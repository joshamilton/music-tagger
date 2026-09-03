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
from tqdm import tqdm

from schema import get_schema
from utils import find_flac_files, walk_with_progress

logger = logging.getLogger(__name__)

################################################################################
### Define functions
################################################################################

def get_files_to_process(directory):
    logger.info('Scanning directory for files to process...')
    files_to_rename = []
    files_to_delete = []
    valid_extensions = {'.flac', '.log', '.cue', '.pdf'}
    valid_files = {'README.txt', 'Setlist Info.txt'}
    for root, _, files in walk_with_progress(directory, desc="Scanning directory", unit="folder"):
        for file in files:
            file_path = os.path.join(root, file)
            ext = os.path.splitext(file)[1]
            if (ext.lower() in valid_extensions) or (file in valid_files):
                if ext != ext.lower():
                    files_to_rename.append(file_path)
                    logger.debug(f"Rename candidate (uppercase extension): {file_path}")
            else:
                files_to_delete.append(file_path)
                logger.debug(f"Delete candidate (disallowed file): {file_path}")
    return files_to_rename, files_to_delete

def rename_files(files):
    busy_files = []
    for file in tqdm(files, desc="Renaming files"):
        base, ext = os.path.splitext(file)
        new_file = base + ext.lower()
        if file != new_file:
            temp_file = base + ".tmp"
            try:
                os.rename(file, temp_file)
                os.rename(temp_file, new_file)
            except OSError as e:
                if e.errno == 16:  # Resource busy
                    busy_files.append(file)
                else:
                    raise
    return busy_files

def delete_files(files):
    busy_files = []
    for file in tqdm(files, desc="Deleting files"):
        try:
            os.remove(file)
        except OSError as e:
            if e.errno == 16:  # Resource busy
                busy_files.append(file)
            else:
                raise
    return busy_files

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

def find_disallowed_tags(directory, schema):
    """
    Scan FLAC tags under directory; list every tag key not in schema.allowed_tags.

    Args:
        directory (str): Directory to scan for FLAC files.
        schema (LibrarySchema): Schema for this run's --library-type; its
            allowed_tags list is the keep-list.
    """
    logger.info('Scanning FLAC tags for disallowed fields...')
    allowed_lower = {name.lower() for name in schema.allowed_tags}
    actions = []
    errors = []
    flac_paths = find_flac_files(directory)
    for path in tqdm(flac_paths, desc="Scanning FLAC tags"):
        try:
            audio = FLAC(path)
        except Exception as e:
            errors.append(f"{path}: failed to open ({e})")
            continue
        if audio.tags is None:
            continue
        for key in audio.tags.keys():
            if key.lower() not in allowed_lower:
                actions.append({'path': path, 'tag': key})
    return actions, errors

def write_tag_report(actions, output_dir):
    with open(os.path.join(output_dir, "tags.csv"), "w", newline='', encoding='utf-8-sig') as csvfile:
        writer = csv.writer(csvfile)
        writer.writerow(['path', 'tag'])
        for action in actions:
            writer.writerow([action['path'], action['tag']])

def apply_tag_actions(actions):
    """Remove the planned disallowed tags from each affected file."""
    errors = []
    by_path = defaultdict(set)
    for action in actions:
        by_path[action['path']].add(action['tag'].lower())

    for path, remove_lower in tqdm(by_path.items(), desc="Stripping tags"):
        try:
            audio = FLAC(path)
        except Exception as e:
            errors.append(f"{path}: failed to open ({e})")
            continue
        if audio.tags is None:
            continue
        tags_to_keep = {
            key: value for key, value in audio.tags.items()
            if key.lower() not in remove_lower
        }
        try:
            audio.delete()
            for key, value in tags_to_keep.items():
                audio[key] = value
            audio.save()
        except Exception as e:
            errors.append(f"{path}: failed to save ({e})")
    return errors

def find_missing_padding(directory):
    """
    Scan FLAC files under directory; list every one with no PADDING block.

    A file with no padding block forces mutagen to rewrite the entire audio
    stream on its next tag save, since there's no reserved space to grow the
    metadata into. Re-saving such a file (with no other change) makes
    mutagen add its own default padding block, so later saves stay cheap.

    Args:
        directory (str): Directory to scan for FLAC files.

    Returns:
        tuple: (paths, errors) -- paths missing a padding block, and a list
            of "path: reason" strings for files that could not be opened.
    """
    logger.info('Scanning FLAC files for a missing padding block...')
    paths = []
    errors = []
    flac_paths = find_flac_files(directory)
    for path in tqdm(flac_paths, desc="Scanning for missing padding"):
        try:
            audio = FLAC(path)
        except Exception as e:
            errors.append(f"{path}: failed to open ({e})")
            continue
        if not any(isinstance(block, Padding) for block in audio.metadata_blocks):
            paths.append(path)
    return paths, errors

def write_padding_report(paths, output_dir):
    with open(os.path.join(output_dir, "padding.csv"), "w", newline='', encoding='utf-8-sig') as csvfile:
        writer = csv.writer(csvfile)
        writer.writerow(['path'])
        for path in paths:
            writer.writerow([path])

def apply_padding_repair(paths):
    """Re-save each file with no other change, so mutagen adds a padding block."""
    errors = []
    for path in tqdm(paths, desc="Adding padding"):
        try:
            audio = FLAC(path)
            audio.save()
        except Exception as e:
            errors.append(f"{path}: failed to save ({e})")
    return errors

################################################################################
### Define run function
################################################################################

def run(args):
    """
    Run cleanup: rename uppercase extensions, delete non-music files, and
    strip any FLAC tag not allowed for this library type (see
    config/library-schema.yml).

    Args:
        args (argparse.Namespace): Parsed arguments with dir, dry_run, and
            library_type.
    """
    schema = get_schema(args.library_type)
    files_to_rename, files_to_delete = get_files_to_process(args.dir)

    if args.dry_run:
        generate_report(files_to_rename, files_to_delete, [], [], args.dir)
        logger.info(f"Dry run complete. {len(files_to_rename)} files to be renamed and {len(files_to_delete)} files to be deleted.")
    else:
        busy_files_rename = rename_files(files_to_rename)
        busy_files_delete = delete_files(files_to_delete)
        generate_report(files_to_rename, files_to_delete, busy_files_rename, busy_files_delete, args.dir)
        logger.info(f"Operation complete. {len(files_to_rename)} files renamed, {len(files_to_delete)} files deleted, and {len(busy_files_rename) + len(busy_files_delete)} files could not be processed due to being busy.")

    tag_actions, tag_errors = find_disallowed_tags(args.dir, schema)
    write_tag_report(tag_actions, args.dir)
    affected_files = len({action['path'] for action in tag_actions})
    if args.dry_run:
        logger.info(f"Dry run: {len(tag_actions)} disallowed tag(s) across {affected_files} file(s) would be removed.")
    else:
        tag_errors.extend(apply_tag_actions(tag_actions))
        logger.info(f"Tag cleanup complete. {len(tag_actions)} disallowed tag(s) removed across {affected_files} file(s).")
    for message in tag_errors:
        logger.error(f"Error: {message}")

    padding_paths, padding_errors = find_missing_padding(args.dir)
    write_padding_report(padding_paths, args.dir)
    if args.dry_run:
        logger.info(f"Dry run: {len(padding_paths)} file(s) missing a padding block would be repaired.")
    else:
        padding_errors.extend(apply_padding_repair(padding_paths))
        logger.info(f"Padding repair complete. {len(padding_paths)} file(s) resaved to add a padding block.")
    for message in padding_errors:
        logger.error(f"Error: {message}")
