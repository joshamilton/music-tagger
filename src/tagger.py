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
import convert_flac_to_flac
import convert_flac_to_mp3
import mirror
import read
import remove_flac
import schema
import standardize
import structure
import utils
import write

################################################################################
### Define functions
################################################################################

def validate_inputs(args: argparse.Namespace) -> None:
    """
    Validate inputs for tagger commands.
    For read: ensures that a valid directory path is given
    For read: ensures that the output Excel file path is valid
    For write: ensures that the input Excel file path is valid
    For write: ensures that the output Excel file path is valid
    For cleanup: ensures that a valid directory path is given, that
        --file-list, if given, points at an existing file, and that
        --output-dir, if given, is an existing folder
    For remove-flac: ensures that a valid directory path is given
    For convert-flac-to-flac and convert-flac-to-mp3: ensures that either a valid directory or file list is
        given, and that --output-dir, if given, is an existing folder
    For structure: ensures that a valid directory path is given
    For standardize: nothing checked here beyond --library-format --
        standardize.py's own run() validates --mode-specific requirements
        (--dir/--file-list/--output-dir/--scope-file), the same for both
        library types
    For catalog: ensures that a valid directory path is given, that the
        database output path is valid (the XLSX export path is derived from
        it), and that --output-dir, if given, is an existing folder
    For mirror: only --library-type popular; --dir and --lossless-root are
        existing folders; both catalog databases exist; --file-list-out and
        --album-list-out are used only with --mode live and --lossy-holds
        all; --output-dir, if given, is an existing folder
    For read, write: only --library-type classical is supported
    For any command that takes --library-format: see validate_library_format

    Args:
        args: Parsed command-line arguments.

    Raises:
        ValueError: If any of the input arguments are invalid.
    """
    library_type = getattr(args, 'library_type', 'classical')
    if args.command in ('read', 'write') and library_type != 'classical':
        raise ValueError(
            f"The '{args.command}' command supports only --library-type classical."
        )
    if hasattr(args, 'library_format'):
        validate_library_format(args)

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
        output_dir = getattr(args, 'output_dir', None)
        if output_dir and not os.path.isdir(output_dir):
            raise ValueError("Invalid --output-dir: not an existing folder.")
    elif args.command == 'remove-flac':
        if not args.dir or not os.path.isdir(args.dir):
            raise ValueError("Invalid or missing directory path containing music files.")
    elif args.command in ('convert-flac-to-flac', 'convert-flac-to-mp3'):
        if not args.dir and not args.file_list:
            raise ValueError("You must specify either --dir or --file-list.")
        if args.dir and not os.path.isdir(args.dir):
            raise ValueError("Invalid or missing directory path containing music files.")
        if args.file_list and not os.path.isfile(args.file_list):
            raise ValueError("Invalid or missing file list path.")
        output_dir = getattr(args, 'output_dir', None)
        if output_dir and not os.path.isdir(output_dir):
            raise ValueError("Invalid --output-dir: not an existing folder.")
    elif args.command == 'structure':
        if not args.dir or not os.path.isdir(args.dir):
            raise ValueError("Invalid or missing directory path containing music files.")
    elif args.command == 'standardize':
        pass  # standardize.py's own run() validates --mode-specific requirements.
    elif args.command == 'mirror':
        validate_mirror_args(args)
    elif args.command == 'catalog':
        if not args.dir or not os.path.isdir(args.dir):
            raise ValueError("Invalid or missing directory path containing music files.")
        if not args.db:
            raise ValueError("Invalid or missing path for the catalog database.")
        db_dir = os.path.dirname(args.db) or '.'
        if not os.path.isdir(db_dir):
            raise ValueError("Invalid or missing path for the catalog database.")
        output_dir = getattr(args, 'output_dir', None)
        if output_dir and not os.path.isdir(output_dir):
            raise ValueError("Invalid --output-dir: not an existing folder.")
    else:
        raise ValueError("Invalid command.")
    
def validate_mirror_args(args: argparse.Namespace) -> None:
    """
    Check the mirror command's arguments (see validate_inputs).

    Args:
        args: Parsed `mirror` arguments.

    Raises:
        ValueError: If any argument is invalid.
    """
    if args.library_type != 'popular':
        raise ValueError("The 'mirror' command supports only --library-type popular.")
    if not os.path.isdir(args.dir):
        raise ValueError(f"--dir is not a folder: {args.dir}")
    if not os.path.isdir(args.lossless_root):
        raise ValueError(f"--lossless-root is not a folder: {args.lossless_root}")
    for catalog_path in (mirror.lossless_catalog_path(args), mirror.lossy_catalog_path(args)):
        if not os.path.isfile(catalog_path):
            raise ValueError(f"Catalog database not found: {catalog_path}")
    output_dir = getattr(args, 'output_dir', None)
    if output_dir and not os.path.isdir(output_dir):
        raise ValueError("Invalid --output-dir: not an existing folder.")
    if args.mode != 'live' and (args.file_list_out or args.album_list_out):
        raise ValueError("--file-list-out and --album-list-out are used only with --mode live.")
    if args.lossy_holds == mirror.LOSSY_HOLDS_UNIQUE and (args.file_list_out or args.album_list_out):
        raise ValueError(
            "--file-list-out and --album-list-out are used only with --lossy-holds all: "
            "nothing is converted with --lossy-holds unique."
        )
    for list_path in (args.file_list_out, args.album_list_out):
        if list_path and not os.path.isdir(os.path.dirname(os.path.abspath(list_path))):
            raise ValueError(f"The folder of {list_path} does not exist.")

def validate_library_format(args: argparse.Namespace) -> None:
    """
    Check --library-format against --library-type, and fill in the default.
    Each library type lists its copies in config/library-schema.yml. A type
    with one copy (classical: lossless) uses it by default, so classical
    commands work as before. A type with more than one (popular: lossless
    and lossy) needs the flag, because a wrong guess would delete the
    library's audio files.

    Args:
        args: Parsed command-line arguments with library_type and
            library_format. library_format is filled in when it is None
            and the library type has only one copy.

    Raises:
        ValueError: If the flag is missing and the library type has more
            than one copy, or the flag names a copy the type does not have.
    """
    library_type = getattr(args, 'library_type', 'classical')
    args.library_format = schema.resolve_library_format(library_type, args.library_format).name

def add_library_format_argument(subparser: argparse.ArgumentParser) -> None:
    """
    Add the --library-format flag to one subcommand's parser. Only commands
    that handle both FLAC and MP3 files take it; validate_library_format
    checks it after parsing.

    Args:
        subparser: The subcommand's parser.
    """
    subparser.add_argument(
        '--library-format', choices=schema.library_format_names(), default=None,
        help='Which copy of the library is being processed: lossless (FLAC files) or '
             'lossy (MP3 files). It decides which files are kept. Required with '
             '--library-type popular. With --library-type classical only lossless '
             'is accepted, and it is the default.',
    )

def build_log_parent_parser() -> argparse.ArgumentParser:
    """
    Build a parent parser providing the --log-level and --log-file flags
    shared by every subcommand.

    Returns:
        Parent parser to pass via parents=[...] to each subcommand's parser.
    """
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument('--library-type', choices=['classical', 'popular'], required=True,
                        help='Which library is being processed (no default). '
                             'read and write support only classical; mirror supports '
                             'only popular; standardize, cleanup, and catalog support both.')
    parent.add_argument('--log-level', choices=['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'],
                        default='INFO', help='Logging verbosity shown on screen (default: INFO)')
    parent.add_argument('--log-file', default=None,
                        help='Path to the log file (default: logs/<command>_<timestamp>.log in the repo root)')
    return parent

def main() -> None:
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
    add_library_format_argument(cleanup_parser)
    cleanup_parser.add_argument(
        '--output-dir',
        help=(
            'Folder for the cleanup_*.txt and cleanup_*.csv reports (default: the '
            'library root -- for popular, the folder holding the Super-Genre folders, '
            'found from --dir; for classical, --dir itself).'
        ),
    )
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
            'Worker threads for scanning and fixing FLAC or MP3 files (default 6). The work is '
            'network round trips with an idle CPU, so more workers is faster up to the '
            'share\'s connection limit; use 1 to run serially.'
        ),
    )

    remove_flac_parser = subparsers.add_parser('remove-flac', help='Delete FLAC, log, cue, and image/playlist files (post-conversion cleanup)', parents=[log_parent])
    remove_flac_parser.add_argument('--dir', '-d', required=True,
                                    help='Directory containing music files')

    convert_parser = subparsers.add_parser('convert-flac-to-flac', help='Convert FLAC files to 16 bit 44 kHz', parents=[log_parent])
    convert_parser.add_argument('--dir', '-d',
                                help='Directory to scan for FLAC files')
    convert_parser.add_argument('--file-list',
                                help='CSV file containing a list of files to convert')
    convert_parser.add_argument('--dry-run', action='store_true',
                                help='Generate a report of files to convert without converting')
    convert_parser.add_argument('--overwrite', action='store_true',
                                help='Overwrite the original files after conversion')
    convert_parser.add_argument(
        '--output-dir',
        help=(
            'Folder for the convert_flac_to_flac*.csv reports (default: the library root '
            '-- for popular, the folder holding the Super-Genre folders, found from --dir; '
            'for classical, --dir itself; with only --file-list, the folder the file list '
            'is in).'
        ),
    )

    mp3_parser = subparsers.add_parser(
        'convert-flac-to-mp3',
        help='Convert FLAC files to MP3, each next to its FLAC file',
        parents=[log_parent],
    )
    mp3_parser.add_argument('--dir', '-d',
                            help='Directory to scan for FLAC files')
    mp3_parser.add_argument(
        '--file-list',
        help=(
            'CSV file with a file_path column listing the FLAC files to convert. '
            'Used instead of the scan of --dir.'
        ),
    )
    mp3_parser.add_argument('--dry-run', action='store_true',
                            help='Generate a report of files to convert without converting')
    mp3_parser.add_argument(
        '--overwrite', action='store_true',
        help=(
            'Delete each FLAC file once its MP3 is in place. A FLAC whose conversion failed '
            'is kept. Ignored with --dry-run. cleanup --library-format lossless deletes MP3 '
            'files, so move them out of a Lossless library before running it.'
        ),
    )
    mp3_parser.add_argument(
        '--output-dir',
        help=(
            'Folder for the convert_flac_to_mp3*.csv reports (default: the same as for '
            'convert-flac-to-flac).'
        ),
    )
    mp3_parser.add_argument(
        '--jobs', '-j', type=int, default=3,
        help='Tracks converted at the same time (default 3).',
    )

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
            '(needs --dir). live: apply every automatic fix, then write a report of '
            'what still needs a human (needs --dir). apply: apply the planned rows '
            'from a --file-list -- either a previous report, or one of its bulk-retag '
            'companion CSVs (needs --file-list, and --dir for a bulk-retag CSV or for '
            'popular; a bulk-retag apply also writes a report of what still needs a '
            'human).'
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
    add_library_format_argument(standardize_parser)
    standardize_parser.add_argument(
        '--output-dir',
        help=(
            'Folder for the reports: standardize.csv and its bulk-retag companion CSVs '
            '(standardize_genres.csv, ...). Default: the library root -- for popular, '
            'the folder holding the Super-Genre folders, found from --dir; for '
            'classical, --dir itself. With dry-run, standardize.csv is the full plan; '
            'with live, or a bulk-retag apply, it is the leftover items that still '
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

    mirror_parser = subparsers.add_parser(
        'mirror',
        help=(
            'Keep the Lossy (MP3) library either an exact mirror of the Lossless (FLAC) library, '
            'or only the albums that Lossless does not have (popular only)'
        ),
        parents=[log_parent],
    )
    mirror_parser.add_argument(
        '--lossy-holds', required=True, choices=[mirror.LOSSY_HOLDS_ALL, mirror.LOSSY_HOLDS_UNIQUE],
        help=(
            'What the Lossy library is for (no default). all: it mirrors Lossless; every Lossy album '
            'that is not a mirror is replaced by a new conversion. unique: it holds only albums that '
            'Lossless does not have; nothing is converted, and --mode live deletes every Lossy album '
            'that has a Lossless album at the same path, then updates the Lossy catalog database '
            'and its workbook.'
        ),
    )
    mirror_parser.add_argument(
        '--mode', required=True, choices=['dry-run', 'live'],
        help=(
            'dry-run: compare the two catalogs and write the reports; nothing changes. live: '
            'with --lossy-holds all, delete each Lossy album that is not a mirror and convert it '
            'again from its FLAC files; with --lossy-holds unique, delete each Lossy album that '
            'has a Lossless album. Then write the reports of what is left.'
        ),
    )
    mirror_parser.add_argument(
        '--dir', '-d', required=True,
        help=(
            'The Lossy folder to work on: the whole Lossy library, or one Super-Genre '
            'folder. The Lossy library root is found from it.'
        ),
    )
    mirror_parser.add_argument('--lossless-root', required=True, help='The Lossless library folder.')
    mirror_parser.add_argument(
        '--lossless-catalog',
        help=f'The Lossless catalog database (default: {mirror.CATALOG_NAME} in --lossless-root).',
    )
    mirror_parser.add_argument(
        '--lossy-catalog',
        help=f'The Lossy catalog database (default: {mirror.CATALOG_NAME} in the Lossy library root).',
    )
    mirror_parser.add_argument(
        '--output-dir',
        help=(
            'Folder for the mirror.csv, mirror_lossy_only_lossless_artist.csv, and '
            'mirror_lossy_only_unique_artist.csv reports, mirror_done.csv with --mode live, and '
            'mirror_catalog_check.csv with --check-catalog (default: the Lossy library root).'
        ),
    )
    mirror_parser.add_argument(
        '--check-catalog', action='store_true',
        help=(
            'At the end, compare the MP3 files on the Lossy disk with the Lossy catalog by name '
            '(no file is opened) and write mirror_catalog_check.csv. Takes a few minutes on a '
            'large library.'
        ),
    )
    mirror_parser.add_argument(
        '--file-list-out',
        help=(
            'With --mode live and --lossy-holds all: write the path of every MP3 file the run '
            'converted (or found finished), one per line, to this file. Pass it to cleanup '
            '--file-list.'
        ),
    )
    mirror_parser.add_argument(
        '--album-list-out',
        help=(
            'With --mode live and --lossy-holds all: write the folder of every album the run '
            'converted, one per line, to this file. Pass it to standardize --album-list.'
        ),
    )
    mirror_parser.add_argument(
        '--jobs', '-j', type=int, default=3,
        help='Tracks converted at the same time (default 3). Not used with --lossy-holds unique.',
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
    add_library_format_argument(catalog_parser)
    catalog_parser.add_argument(
        '--output-dir',
        help=(
            'Folder for the catalog_missing_checksums.csv and catalog_missing_values.csv '
            'reports (default: the library root -- for popular, the folder holding the '
            'Super-Genre folders, found from --dir; for classical, --dir itself). The '
            'database and XLSX go where --db says.'
        ),
    )
    catalog_parser.add_argument(
        '--jobs', '-j', type=int, default=6,
        help=(
            'Worker threads for reading FLAC or MP3 files (default 6). The work is '
            'network round trips with an idle CPU, so more workers is faster up to the '
            'share\'s connection limit; use 1 to run serially.'
        ),
    )
    catalog_parser.add_argument(
        '--rehash', action='store_true',
        help=(
            'MP3 only: compute every file\'s audio checksum again, instead of reusing the '
            'one stored in the database for a file whose size and modification time are '
            'unchanged.'
        ),
    )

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

        elif args.command == 'convert-flac-to-flac':
            convert_flac_to_flac.run(args)

        elif args.command == 'convert-flac-to-mp3':
            convert_flac_to_mp3.run(args)

        elif args.command == 'structure':
            structure.run(args)

        elif args.command == 'standardize':
            standardize.run(args)

        elif args.command == 'catalog':
            catalog.run(args)

        elif args.command == 'mirror':
            mirror.run(args)

    except Exception as e:
        logger.error(f"Error: {str(e)}")
        sys.exit(1)

if __name__ == '__main__':
    main()
