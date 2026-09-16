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
    For standardize: nothing checked here -- standardize.py's own run()
        validates --mode-specific requirements (--dir/--file-list/
        --output-file/--scope-file), the same for both library types
    For catalog: ensures that a valid directory path is given, and that the
        database output path is valid (the XLSX export path is derived from it)
    For read, write: only --library-type classical is supported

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
        pass  # standardize.py's own run() validates --mode-specific requirements.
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
                             'read and write support only classical; standardize, '
                             'cleanup, and catalog support both.')
    parent.add_argument('--log-level', choices=['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'],
                        default='INFO', help='Logging verbosity shown on screen (default: INFO)')
    parent.add_argument('--log-file', default=None,
                        help='Path to the log file (default: logs/<command>_<timestamp>.log in the repo root)')
    return parent

def main():
    """Command-line utility for music file tagging and collection maintenance.

    Built for a classical library; cleanup, catalog, and standardize also
    support a separate popular-music library via --library-type. See
    `standardize --mode {dry-run,live,apply}` for bringing folder/tag
    structure into compliance in either library.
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
        help='Bring folder/tag structure into compliance and flag anything left for manual review',
        parents=[log_parent],
    )
    standardize_parser.add_argument(
        '--mode', required=True, choices=['dry-run', 'live', 'apply'],
        help=(
            'dry-run: write a report of what would change, without touching anything '
            '(needs --dir and --output-file). live: apply every automatic fix, then '
            'write a report of what still needs a human (needs --dir and --output-file). '
            'apply: apply the planned rows from a --file-list -- either a previous '
            'report, or one of its bulk-retag companion CSVs (needs --file-list; a '
            'bulk-retag CSV also needs --dir, and, for popular, --output-file).'
        ),
    )
    standardize_parser.add_argument('--dir', '-d',
                                    help='Directory containing music files')
    standardize_parser.add_argument(
        '--file-list',
        help=(
            'CSV to apply (--mode apply): either a previous report with planned rows '
            'filled in, or one of its bulk-retag companion CSVs (original_*/new_* '
            'columns) -- auto-detected. A bulk-retag CSV also requires --dir.'
        ),
    )
    standardize_parser.add_argument(
        '--output-file',
        help=(
            'CSV report path. Required for --mode dry-run and --mode live, and for '
            '--mode apply when applying a bulk-retag CSV (popular only). With dry-run: '
            'the full plan. With live, or a retag apply: the leftover items that still '
            'need manual review, same format -- edit it and feed it back through '
            '--file-list.'
        ),
    )
    standardize_parser.add_argument(
        '--scope-file',
        help=(
            'With --mode dry-run or --mode live: a CSV (typically a previous report '
            'from this same command) whose rows replace the walk over --dir, so only '
            'the album folders those rows point at are checked/cleaned. Speeds up a '
            'large library where only a small, shrinking set of albums still need '
            'attention; run an occasional dry-run without it to catch anything elsewhere.'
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
