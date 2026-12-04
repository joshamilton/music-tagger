################################################################################
### standardize.py
### Copyright (c) 2026, Joshua J Hamilton
### Shared entry point for `standardize`: dispatches on --mode
### (dry-run/live/apply), then on --library-type, to
### standardize_classical.py or standardize_popular.py. Also hosts the
### handful of genuinely identical pieces both of those modules build on:
### the shared report columns, the report's file name and folder
### (--output-dir), and the generic CSV read/write and album-list
### resolution built on them.
###
### standardize_classical.py and standardize_popular.py import
### SHARED_FIELDNAMES / write_report_csv / read_report_file_list /
### resolve_album_list / report_path from this module; this module in turn imports
### both of them (bare `import`, not `from ... import`, and only used
### inside run(), never at module-load time) so that whichever of the
### three modules a caller loads first, the other two resolve cleanly --
### see run()'s docstring for the exact reasoning.
################################################################################

################################################################################
### Import packages
################################################################################

import argparse
import csv
import logging
import os
from typing import Any

from popular import find_library_root
from schema import LibrarySchema
from utils import (
    find_album_folders,
    find_album_folders_under_paths,
    load_album_list,
    read_scoped_album_paths,
    write_album_list,
)

logger = logging.getLogger(__name__)

################################################################################
### Shared report schema
################################################################################

# Every report row, either library type: path is always the album folder
# the row is about, new_path is the album's new folder path/name if this
# row's fix involves a move or rename (blank otherwise). type/status/
# flag_reason are plain descriptive columns -- type no longer changes what
# path means, unlike the old classical/popular schemas this replaced.
SHARED_FIELDNAMES = ['path', 'type', 'status', 'flag_reason', 'new_path']

# The main report's file name, in --output-dir. The bulk-retag companion
# CSVs take its stem: standardize_genres.csv, standardize_artists.csv, ...
# (retag.write_unique_tag_lists).
REPORT_FILENAME = 'standardize.csv'


def report_path(args: argparse.Namespace, schema: LibrarySchema) -> str:
    """
    Where the main report goes: standardize.csv in --output-dir, or, when
    --output-dir is not given, in the library root (for popular, the folder
    holding the Super-Genre folders, found from --dir; for classical, --dir
    itself).

    Args:
        args: Parsed arguments (dir, and optionally output_dir).
        schema: The schema for this run's library type.

    Returns:
        The report's path.
    """
    output_dir = getattr(args, 'output_dir', None) or find_library_root(args.dir, schema)
    return os.path.join(output_dir, REPORT_FILENAME)


def write_report_csv(
    rows: list[dict[str, Any]], fieldnames: list[str], output_path: str
) -> None:
    """
    Write a report CSV, filtering out 'skipped' rows (nothing to review).

    Args:
        rows: Row dicts, each keyed by (a subset of) fieldnames.
        fieldnames: The full column list for this library type
            (SHARED_FIELDNAMES plus its own extra columns).
        output_path: Where to write the CSV.
    """
    with open(output_path, 'w', newline='', encoding='utf-8-sig') as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames, extrasaction='ignore')
        writer.writeheader()
        for row in rows:
            if row.get('status') == 'skipped':
                continue
            writer.writerow({key: row.get(key, '') for key in fieldnames})


def read_report_file_list(file_list_path: str, fieldnames: list[str]) -> list[dict[str, str]]:
    """
    Read a report CSV back and return only its 'planned' rows, full
    columns intact.

    Args:
        file_list_path: Path to a report CSV.
        fieldnames: The full column list for this library type.

    Returns:
        Full-column row dicts for every 'planned' row.
    """
    rows = []
    with open(file_list_path, 'r', encoding='utf-8-sig') as csvfile:
        reader = csv.DictReader(csvfile)
        for row in reader:
            if (row.get('status') or '').strip() != 'planned':
                continue
            rows.append({key: (row.get(key) or '').strip() for key in fieldnames})
    return rows


def resolve_album_list(args: argparse.Namespace, audio_extension: str) -> list[str]:
    """
    The album folder list for a --dir run: from --scope-file, then
    --album-list (skipping the discovery walk), else discovered under
    --dir. Writes the list to --album-list-out when set, so a later run
    can pass it back as --album-list. Shared by both library types --
    path is always the album folder now, so a report from either one
    works the same way as a --scope-file.

    Args:
        args: Parsed arguments (dir, and optionally scope_file,
            album_list, album_list_out).
        audio_extension: The library's audio extension ('.flac' or
            '.mp3'); a folder is an album when it holds files with it.

    Returns:
        The album folder paths to process.
    """
    scope_file = getattr(args, 'scope_file', None)
    if scope_file:
        scoped_paths = read_scoped_album_paths(scope_file)
        albums = find_album_folders_under_paths(scoped_paths, audio_extension)
        logger.info(
            f"--scope-file {scope_file}: {len(scoped_paths)} path(s) resolved to "
            f"{len(albums)} album(s); skipping the full walk of {args.dir}."
        )
    elif getattr(args, 'album_list', None):
        albums = load_album_list(args.album_list)
        logger.info(
            f"--album-list {args.album_list}: {len(albums)} album folder(s); skipping discovery."
        )
    else:
        albums = find_album_folders(args.dir, audio_extension)
    out = getattr(args, 'album_list_out', None)
    if out:
        write_album_list(out, albums)
        logger.info(f"Wrote {len(albums)} album folder path(s) to {out}.")
    return albums

################################################################################
### Import the two library-type modules
################################################################################

# Bare imports (not "from ... import"), and only after every name above is
# already defined: standardize_classical.py and standardize_popular.py
# both do "from standardize import SHARED_FIELDNAMES, write_report_csv,
# read_report_file_list, resolve_album_list, report_path" at their own top, so whichever
# of the three modules a caller loads first, this one's definitions must
# already exist by the time that import runs. A bare "import X" here never
# touches X's attributes at load time (only run() does, later, at call
# time), so it's safe even when X is mid-load because *it* imported this
# module first.
import standardize_classical
import standardize_popular

################################################################################
### Validation
################################################################################

def _validate_standardize_args(args: argparse.Namespace) -> None:
    """
    The file/directory existence checks common to every `standardize`
    invocation, regardless of --library-type: --mode apply needs a real
    --file-list; every other mode needs a real --dir; --scope-file, if
    given, must exist and isn't combined with --mode apply; --output-dir,
    if given, must be an existing folder. Each library
    type's own run_dry_run/run_live/run_apply still raises for anything
    more specific to its own report/retag shapes (e.g. a retag
    --file-list also needing --dir).

    Args:
        args: Parsed `standardize` arguments.

    Raises:
        ValueError: If a required path is missing or does not exist.
    """
    if args.mode == 'apply':
        if not args.file_list:
            raise ValueError("--file-list is required for --mode apply.")
        if not os.path.isfile(args.file_list):
            raise ValueError("Invalid or missing --file-list path.")
    else:
        if not args.dir:
            raise ValueError(f"--dir is required for --mode {args.mode}.")
        if not os.path.isdir(args.dir):
            raise ValueError("Invalid or missing directory path containing music files.")

    scope_file = getattr(args, 'scope_file', None)
    if scope_file:
        if args.mode == 'apply':
            raise ValueError("Do not combine --scope-file with --mode apply.")
        if not os.path.isfile(scope_file):
            raise ValueError("Invalid or missing --scope-file path.")

    output_dir = getattr(args, 'output_dir', None)
    if output_dir and not os.path.isdir(output_dir):
        raise ValueError("Invalid --output-dir: not an existing folder.")

################################################################################
### Run
################################################################################

def run(args: argparse.Namespace) -> Any:
    """
    Dispatch a `standardize` invocation: branch on --mode first, then on
    --library-type, to the matching function in standardize_classical.py
    or standardize_popular.py.

    Args:
        args: Parsed `standardize` arguments.

    Returns:
        Whatever the chosen mode's function returns.
    """
    _validate_standardize_args(args)
    module = standardize_popular if args.library_type == 'popular' else standardize_classical
    if args.mode == 'dry-run':
        return module.run_dry_run(args)
    if args.mode == 'apply':
        return module.run_apply(args)
    return module.run_live(args)
