################################################################################
### tagger.py
### Copyright (c) 2024, Joshua J Hamilton
################################################################################

################################################################################
### Import packages
################################################################################

import argparse
import logging
import os
import sys
from datetime import datetime
import pandas as pd
import catalog
import cleanup
import convert
import read
import remove_flac
import standardize
import structure
import utils
import write

################################################################################
### Define functions
################################################################################

def validate_inputs(args):
    """
    Validate inputs for tagger commands.
    For read: ensures that a valid directory path is given
    For read: ensures that the output Excel file path is valid
    For write: ensures that the input Excel file path is valid
    For write: ensures that the output Excel file path is valid
    For cleanup: ensures that a valid directory path is given, and that
        --file-list, if given, points at an existing file
    For remove-flac: ensures that a valid directory path is given
    For convert: ensures that either a valid directory or file list is given
    For structure: ensures that a valid directory path is given
    For standardize: ensures that either a valid directory or file list is given
    For catalog: ensures that a valid directory path is given, and that the
        database output path is valid (the XLSX export path is derived from it)
    For read, write: only --library-type classical is supported
    For standardize: --library-type popular with neither --dry-run nor
        --file-list is a live one-pass rename plus leading/trailing
        whitespace cleanup; --dir is still required for it, checked below
        alongside classical's bare --dir live mode
    For standardize: --scope-file (either library type, --dry-run or bare
        --dir only, never with --file-list) must exist; it replaces the
        walk over --dir with the album folders found under its listed paths

    Args:
        args (argparse.Namespace): Parsed command-line arguments.

    Raises:
        ValueError: If any of the input arguments are invalid.
    """
    library_type = getattr(args, 'library_type', 'classical')
    if args.command in ('read', 'write') and library_type != 'classical':
        raise ValueError(
            f"The '{args.command}' command supports only --library-type classical."
        )

    if args.command == 'read':
        if not args.dir or not os.path.isdir(args.dir):
            raise ValueError("Invalid or missing directory path containing music files.")
        if not args.excel_out:
            raise ValueError("Invalid or missing file path for writing tag information.")
        output_dir = os.path.dirname(args.excel_out) or '.'  # Default to current directory if no directory given
        if not args.excel_out or not os.path.isdir(output_dir):
            raise ValueError("Invalid or missing file path for writing tag information.")
    elif args.command == 'write':
        if not args.excel_in or not os.path.isfile(args.excel_in):
            raise ValueError("Invalid or missing file path for reading tag information.")
        if not args.excel_out:
            raise ValueError("Invalid or missing file path for writing failed tags.")
        output_dir = os.path.dirname(args.excel_out) or '.'  # Default to current directory if no directory given
        if not args.excel_out or not os.path.isdir(output_dir):
            raise ValueError("Invalid or missing file path for writing failed tags.")
    elif args.command == 'cleanup':
        if not args.dir or not os.path.isdir(args.dir):
            raise ValueError("Invalid or missing directory path containing music files.")
        file_list = getattr(args, 'file_list', None)
        if file_list and not os.path.isfile(file_list):
            raise ValueError("Invalid or missing --file-list path.")
    elif args.command == 'remove-flac':
        if not args.dir or not os.path.isdir(args.dir):
            raise ValueError("Invalid or missing directory path containing music files.")
    elif args.command == 'convert':
        if not args.dir and not args.file_list:
            raise ValueError("You must specify either --dir or --file-list.")
        if args.dir and not os.path.isdir(args.dir):
            raise ValueError("Invalid or missing directory path containing music files.")
        if args.file_list and not os.path.isfile(args.file_list):
            raise ValueError("Invalid or missing file list path.")
    elif args.command == 'structure':
        if not args.dir or not os.path.isdir(args.dir):
            raise ValueError("Invalid or missing directory path containing music files.")
    elif args.command == 'standardize':
        if not args.dir and not args.file_list:
            raise ValueError("You must specify either --dir or --file-list.")
        if args.dir and not os.path.isdir(args.dir):
            raise ValueError("Invalid or missing directory path containing music files.")
        if args.file_list and not os.path.isfile(args.file_list):
            raise ValueError("Invalid or missing file list path.")
        if args.dry_run and args.file_list:
            raise ValueError("Do not combine --dry-run with --file-list.")
        if args.dry_run and not args.output_file:
            raise ValueError("--output-file is required when using --dry-run.")
        if args.output_file:
            output_dir = os.path.dirname(args.output_file) or '.'
            if not os.path.isdir(output_dir):
                raise ValueError("Invalid or missing directory for --output-file.")
        # A live standardize pass (no --dry-run) also writes a manual-review
        # report to --output-file: a bare --dir run in either library, and a
        # classical retag --file-list run. A rename-plan --file-list run
        # writes no report and needs nothing.
        retag_file_list = (
            args.file_list and not args.dry_run and library_type == 'classical'
            and standardize.detect_file_list_kind(args.file_list) == 'retag'
        )
        if not args.dry_run and not args.file_list and not args.output_file:
            raise ValueError("--output-file is required for a live run.")
        if retag_file_list and not args.output_file:
            raise ValueError("--output-file is required when applying a retag map.")
        # Retag mapping CSVs require --dir; rename CSVs do not. Classical only --
        # the popular report's --file-list uses its own report format, not
        # the classical rename/retag CSV shapes detect_file_list_kind expects.
        if retag_file_list and (not args.dir or not os.path.isdir(args.dir)):
            raise ValueError("Retag --file-list requires a valid --dir.")
        scope_file = getattr(args, 'scope_file', None)
        if scope_file:
            if args.file_list:
                raise ValueError("Do not combine --scope-file with --file-list.")
            if not os.path.isfile(scope_file):
                raise ValueError("Invalid or missing --scope-file path.")
    elif args.command == 'catalog':
        if not args.dir or not os.path.isdir(args.dir):
            raise ValueError("Invalid or missing directory path containing music files.")
        if not args.db:
            raise ValueError("Invalid or missing path for the catalog database.")
        db_dir = os.path.dirname(args.db) or '.'
        if not os.path.isdir(db_dir):
            raise ValueError("Invalid or missing path for the catalog database.")
    else:
        raise ValueError("Invalid command.")
    
def build_log_parent_parser():
    """
    Build a parent parser providing the --log-level and --log-file flags
    shared by every subcommand.

    Returns:
        argparse.ArgumentParser: Parent parser to pass via parents=[...] to
            each subcommand's parser.
    """
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument('--library-type', choices=['classical', 'popular'], required=True,
                        help='Which library is being processed (no default). '
                             'read and write support only classical; standardize '
                             'supports popular via --dry-run/--file-list, plus a bare '
                             '--dir live mode for naming-only album renames.')
    parent.add_argument('--log-level', choices=['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'],
                        default='INFO', help='Logging verbosity shown on screen (default: INFO)')
    parent.add_argument('--log-file', default=None,
                        help='Path to the log file (default: logs/<command>_<timestamp>.log in the repo root)')
    return parent

def main():
    """Command-line utility for music file tagging and collection maintenance.

    Built for a classical library; cleanup and catalog also support a
    separate popular-music library via --library-type, and standardize adds
    popular-library genre/grouping checks and moves
    (--library-type popular --dry-run / --file-list).
    """

    log_parent = build_log_parent_parser()
    parser = argparse.ArgumentParser(
        description='Music file tagger and collection maintenance (see --library-type)'
    )
    subparsers = parser.add_subparsers(dest='command', required=True)

    read_parser = subparsers.add_parser('read', help='Read tags from music files', parents=[log_parent])
    read_parser.add_argument('--dir', '-d', required=True,
                             help='Directory containing music files')
    read_parser.add_argument('--excel_out', '-o', required=True,
                             help='Excel file path for writing tag information')

    write_parser = subparsers.add_parser('write', help='Write tags to music files', parents=[log_parent])
    write_parser.add_argument('--excel_in', '-i', required=True,
                              help='Excel file path for reading tag information')
    write_parser.add_argument('--excel_out', '-o', required=True,
                              help='Excel file path for writing failed tags')

    cleanup_parser = subparsers.add_parser('cleanup', help='Clean up non-music files and normalize extensions', parents=[log_parent])
    cleanup_parser.add_argument('--dir', '-d', required=True,
                                help='Directory containing music files')
    cleanup_parser.add_argument('--dry-run', action='store_true',
                                help='Generate a report without making changes')
    cleanup_parser.add_argument(
        '--file-list',
        help=(
            'A text file with one file path per line (as written by '
            '--file-list-out on an earlier run). Replaces the discovery walk '
            'of --dir. Paths that no longer exist are skipped.'
        ),
    )
    cleanup_parser.add_argument(
        '--file-list-out',
        help='Write every file path found this run, one per line, to this file.',
    )
    cleanup_parser.add_argument(
        '--jobs', '-j', type=int, default=6,
        help=(
            'Worker threads for scanning and fixing FLAC files (default 6). The work is '
            'network round trips with an idle CPU, so more workers is faster up to the '
            'share\'s connection limit; use 1 to run serially.'
        ),
    )

    remove_flac_parser = subparsers.add_parser('remove-flac', help='Delete FLAC, log, cue, and image/playlist files (post-conversion cleanup)', parents=[log_parent])
    remove_flac_parser.add_argument('--dir', '-d', required=True,
                                    help='Directory containing music files')

    convert_parser = subparsers.add_parser('convert', help='Convert FLAC files to 16 bit 44 kHz', parents=[log_parent])
    convert_parser.add_argument('--dir', '-d',
                                help='Directory to scan for FLAC files')
    convert_parser.add_argument('--file-list',
                                help='CSV file containing a list of files to convert')
    convert_parser.add_argument('--dry-run', action='store_true',
                                help='Generate a report of files to convert without converting')
    convert_parser.add_argument('--overwrite', action='store_true',
                                help='Overwrite the original files after conversion')

    structure_parser = subparsers.add_parser('structure', help='Organize album directories and Scans.pdf', parents=[log_parent])
    structure_parser.add_argument('--dir', '-d', required=True,
                                  help='Directory containing music files')
    structure_parser.add_argument('--mode', required=True,
                                  choices=['make_scans', 'fix_scans', 'rename_dirs', 'cleanup', 'all'],
                                  help='Mode of operation')
    structure_parser.add_argument('--dry-run', action='store_true',
                                  help='Perform a dry run without making changes')
    structure_parser.add_argument('--output-csv',
                                  help='Path to the output CSV file (default: output.csv in --dir)')

    standardize_parser = subparsers.add_parser(
        'standardize',
        help='Normalize disc/album folders and retag from mapping CSVs',
        parents=[log_parent],
    )
    standardize_parser.add_argument('--dir', '-d',
                                    help='Directory containing music files')
    standardize_parser.add_argument(
        '--file-list',
        help=(
            'CSV to apply. Classical: a rename plan (path, original_name, new_name) or '
            'retag map (original_*/new_*); retag requires --dir. Popular: the '
            '--dry-run report, with planned rows edited in; requires --dir.'
        ),
    )
    standardize_parser.add_argument('--dry-run', action='store_true',
                                    help='Write planned/flagged renames (or, for popular, the '
                                         'combined genre/grouping report) without making changes')
    standardize_parser.add_argument(
        '--output-file',
        help=(
            'CSV report path. Required with --dry-run and for a live run. '
            'With --dry-run: the full plan. On a live run (bare --dir, or '
            '--file-list with a retag map): the leftover items that still '
            'need manual review, same format -- edit it and feed it back '
            'through --file-list.'
        ),
    )
    standardize_parser.add_argument(
        '--scope-file',
        help=(
            'Either library type, with --dry-run or bare --dir (live mode): a CSV (typically a '
            'previous report from this same command) whose rows replace the walk over --dir, '
            'so only the album folders those rows point at are checked/cleaned. Speeds up a '
            'large library where only a small, shrinking set of albums still need attention; '
            'run an occasional --dry-run without it to catch anything elsewhere.'
        ),
    )
    standardize_parser.add_argument(
        '--album-list',
        help=(
            'A text file with one album folder path per line (as written by '
            '--album-list-out on an earlier run). Replaces the ~40-minute discovery '
            'walk of --dir. Paths that no longer exist are skipped.'
        ),
    )
    standardize_parser.add_argument(
        '--album-list-out',
        help='Write the discovered album folder paths, one per line, to this file.',
    )
    standardize_parser.add_argument(
        '--jobs', '-j', type=int, default=6,
        help=(
            'Worker threads for the per-album work (default 6). The work is network '
            'round trips with an idle CPU, so more workers is faster up to the share\'s '
            'connection limit; use 1 to run serially.'
        ),
    )

    catalog_parser = subparsers.add_parser(
        'catalog',
        help='Build/update a database and CSV catalog of tagged tracks',
        parents=[log_parent],
    )
    catalog_parser.add_argument('--dir', '-d', required=True,
                                help='Directory containing music files')
    catalog_parser.add_argument('--db', required=True,
                                help='Path to the SQLite catalog database; .db is appended if omitted '
                                     '(catalog -> catalog.db), and the XLSX export is written alongside '
                                     'it (catalog.xlsx)')
    catalog_parser.add_argument('--prune', action='store_true',
                                help='Remove catalog rows for tracks no longer found in --dir')

    args = parser.parse_args()

    log_file = args.log_file
    if log_file is None:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        log_file = os.path.join(utils.get_repo_root(), 'logs', f'{args.command}_{timestamp}.log')
    os.makedirs(os.path.dirname(log_file), exist_ok=True)
    utils.setup_logging(args.log_level, log_file)
    logger = logging.getLogger(__name__)

    try:
        # Validate inputs
        validate_inputs(args)

        if args.command == 'read':
            # Create dataframe and get tags
            tags_df = read.get_tracks_create_dataframe(args.dir)
            tags_df = read.get_tags(tags_df)
            # Use XLSXwriter engine to allow for foreign-language characters
            tags_df.to_excel(args.excel_out, engine = 'xlsxwriter')
            logger.info(f"Tags saved to {args.excel_out}")

        elif args.command == 'write':
            # Read tags from Excel and update files
            tags_df = pd.read_excel(args.excel_in, dtype=str, index_col=0)
            tags_df = tags_df.fillna('')
            successful_df, failed_df = write.update_tags(tags_df)
            # Use XLSXwriter engine to allow for foreign-language characters
            failed_df.to_excel(args.excel_out, engine = 'xlsxwriter')
            logger.info(f"Failed tags saved to {args.excel_out}")

        elif args.command == 'cleanup':
            cleanup.run(args)

        elif args.command == 'remove-flac':
            remove_flac.run(args)

        elif args.command == 'convert':
            convert.run(args)

        elif args.command == 'structure':
            structure.run(args)

        elif args.command == 'standardize':
            standardize.run(args)

        elif args.command == 'catalog':
            catalog.run(args)

    except Exception as e:
        logger.error(f"Error: {str(e)}")
        sys.exit(1)

if __name__ == '__main__':
    main()
