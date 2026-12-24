################################################################################
### convert_flac_to_flac.py
### Copyright (c) 2025, Joshua J Hamilton
### This utility program finds 24 bit FLAC files and converts them to 16 bit,
### 44 kHz FLAC files using SoX. 
### The script features an "overwrite" option to replace the original files.
### The script can be run in dry-run mode to generate reports of files to be 
### converted and other FLAC files with different bit depths or sample rates.
### Reports go to --output-dir under fixed names that start with
### "convert_flac_to_flac": convert_flac_to_flac.csv (dry run),
### convert_flac_to_flac_failures.csv, convert_flac_to_flac_errors.csv, and
### convert_flac_to_flac_warnings.csv. --output-dir defaults to the library root found
### from --dir, or, with only --file-list, the folder the file list is in.
### Each report is written on every run that produces it, even when it has
### no rows, so a report left by an earlier run is never mistaken for this
### run's: the failures report on every --dir scan, and the errors and
### warnings reports on every run that converts.
################################################################################

################################################################################
### Import packages
################################################################################

import argparse
import csv
import logging
import os
import subprocess
from typing import Optional

from mutagen.flac import FLAC
from tqdm import tqdm

from popular import find_library_root
from schema import get_schema
from utils import TRACK_MILESTONE_INTERVAL, find_flac_files

logger = logging.getLogger(__name__)

################################################################################
### Constants
################################################################################

# Report names, written to --output-dir.
CONVERT_REPORT = 'convert_flac_to_flac.csv'
FAILURE_REPORT = 'convert_flac_to_flac_failures.csv'
ERROR_REPORT = 'convert_flac_to_flac_errors.csv'
WARNING_REPORT = 'convert_flac_to_flac_warnings.csv'

################################################################################
### Define functions
################################################################################

def read_file_list(file_list_path: str) -> list[tuple[str, int, int]]:
    """
    Read a list of file paths, bit depths, and sample rates from a CSV file.

    Args:
        file_list_path: Path to the CSV file.

    Returns:
        List of tuples (file_path, bit_depth, sample_rate).
    """
    files_to_convert = []
    try:
        with open(file_list_path, 'r', encoding='utf-8-sig') as csvfile:
            reader = csv.DictReader(csvfile)
            for row in reader:
                file_path = row['file_path']
                bit_depth = int(row['bit_depth'])
                sample_rate = int(row['sample_rate'])
                files_to_convert.append((file_path, bit_depth, sample_rate))
    except Exception as e:
        logger.error(f"Error reading file list: {e}")
    return files_to_convert

def check_flac_metadata(file_path: str) -> Optional[tuple[int, int]]:
    """
    Check the bit depth and sample rate of a FLAC file.

    Args:
        file_path: Path to the FLAC file.

    Returns:
        (bit_depth, sample_rate), or None if the file cannot be read.
    """
    try:
        audio = FLAC(file_path)
        bit_depth = audio.info.bits_per_sample
        sample_rate = audio.info.sample_rate
        return bit_depth, sample_rate
    except Exception as e:
        return None

def convert_flac(file_path: str, output_path: str) -> tuple[Optional[str], Optional[str]]:
    """
    Convert a FLAC file to 16 bit 44 kHz using SoX.

    Args:
        file_path: Path to the input FLAC file.
        output_path: Path to the output FLAC file.

    Returns:
        (error, warning). error is a message if sox failed (non-zero exit,
        or missing/empty output), else None. warning is sox's stderr text
        if sox succeeded but emitted non-fatal messages (e.g. "dither
        clipped N samples"), else None.
    """
    command = [
        'sox', file_path,
        '-G',
        '-b', '16',
        output_path,
        'rate', '-v', '-L', '44100',
        'dither'
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    stderr = result.stderr.strip()

    if result.returncode != 0:
        return stderr or f"sox exited with code {result.returncode}", None

    if not os.path.isfile(output_path) or os.path.getsize(output_path) == 0:
        return stderr or "sox produced no output file", None

    if stderr:
        return None, stderr
    return None, None

def get_file_size(file_path: str) -> int:
    """
    Get the size of a file in bytes.

    Args:
        file_path: Path to the file.

    Returns:
        Size of the file in bytes.
    """
    return os.path.getsize(file_path)

def resolve_output_dir(args: argparse.Namespace) -> str:
    """
    The folder a conversion command writes its reports to: --output-dir if given; else
    the library root found from --dir (for popular, the folder holding the
    Super-Genre folders; for classical, --dir itself); else, with only
    --file-list, the folder the file list is in.

    Args:
        args: Parsed arguments (dir, file_list, and optionally
            output_dir and library_type).

    Returns:
        The report folder, as a path.
    """
    output_dir = getattr(args, 'output_dir', None)
    if output_dir:
        return output_dir
    if args.dir:
        return find_library_root(args.dir, get_schema(getattr(args, 'library_type', 'classical')))
    return os.path.dirname(os.path.abspath(args.file_list))

################################################################################
### Define run function
################################################################################

def run(args: argparse.Namespace) -> None:
    """
    Convert FLAC files to 16 bit 44 kHz using SoX.

    Args:
        args: Parsed arguments with dir, file_list, dry_run, overwrite,
            and optionally output_dir and library_type.
    """
    output_dir = resolve_output_dir(args)
    logger.info(f"Reports go to {output_dir}.")

    total_size_to_convert = 0
    if args.file_list:
        files_to_convert = read_file_list(args.file_list)
    elif args.dir:
        flac_files = find_flac_files(args.dir)

        files_to_convert = []
        failed_paths = []  # List to store files with errors

        for index, file_path in enumerate(tqdm(flac_files, desc="Checking FLAC metadata"), start=1):
            metadata = check_flac_metadata(file_path)
            if metadata is None:
                failed_paths.append(file_path)
                logger.warning(f"{file_path}: could not read FLAC metadata")
                continue
            bit_depth, sample_rate = metadata
            if bit_depth != 16 or sample_rate != 44100:
                files_to_convert.append((file_path, bit_depth, sample_rate))
                total_size_to_convert += get_file_size(file_path)
            if index % TRACK_MILESTONE_INTERVAL == 0:
                logger.info(f"Checked {index} of {len(flac_files)} files' metadata...")

        # Write failed paths to a CSV file, even when there are none, so a
        # report from an earlier scan is replaced.
        with open(os.path.join(output_dir, FAILURE_REPORT), 'w', newline='', encoding='utf-8-sig') as csvfile:
            writer = csv.writer(csvfile)
            writer.writerow(['file_path'])
            for file_path in sorted(failed_paths):
                writer.writerow([file_path])
        if failed_paths:
            logger.warning(f"Found {len(failed_paths)} files with errors. Corrupt or unreadable files logged to {FAILURE_REPORT}.")

    if args.dry_run:
        with open(os.path.join(output_dir, CONVERT_REPORT), "w", newline='', encoding='utf-8-sig') as csvfile:
            fieldnames = ['file_path', 'bit_depth', 'sample_rate']
            writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
            writer.writeheader()
            for file, bit_depth, sample_rate in sorted(files_to_convert):
                writer.writerow({'file_path': file, 'bit_depth': bit_depth, 'sample_rate': sample_rate})

        logger.info(f"Dry run complete. List of files saved to {CONVERT_REPORT}.")
        logger.info(f"Files to convert: {len(files_to_convert)}")
        logger.info(f"Total size of files to convert: {total_size_to_convert / (1024 * 1024):.2f} MB")
    else:
        errors = []
        warnings = []
        total_space_saved = 0
        for file, _, _ in tqdm(files_to_convert, desc="Converting files"):
            try:
                original_size = get_file_size(file)
                # Split off the extension in any case (.flac, .FLAC), so the output
                # is never the input file.
                output_path = os.path.splitext(file)[0] + '_converted.flac'
                error, warning = convert_flac(file, output_path)
                if error:
                    errors.append((file, error))
                    if os.path.isfile(output_path):
                        try:
                            os.remove(output_path)
                        except OSError:
                            pass
                    continue
                if warning:
                    warnings.append((file, warning))
                converted_size = get_file_size(output_path)
                space_saved = original_size - converted_size
                total_space_saved += space_saved
                if args.overwrite:
                    os.remove(file)
                    os.rename(output_path, file)
            except Exception as e:
                errors.append((file, str(e)))

        # Both reports are written even when empty, so a report from an
        # earlier run is replaced.
        with open(os.path.join(output_dir, ERROR_REPORT), "w", newline='', encoding='utf-8-sig') as csvfile:
            fieldnames = ['file_path', 'error']
            writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
            writer.writeheader()
            for file, error in errors:
                writer.writerow({'file_path': file, 'error': error})
        if errors:
            logger.warning(f"Conversion complete with errors. Errors logged to {ERROR_REPORT}.")
        else:
            logger.info(f"Conversion complete. All files processed successfully.")

        with open(os.path.join(output_dir, WARNING_REPORT), "w", newline='', encoding='utf-8-sig') as csvfile:
            fieldnames = ['file_path', 'warning']
            writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
            writer.writeheader()
            for file, warning in warnings:
                writer.writerow({'file_path': file, 'warning': warning})
        if warnings:
            logger.warning(f"{len(warnings)} file(s) emitted sox warnings (still converted). Logged to {WARNING_REPORT}.")

        logger.info(f"Files successfully converted: {len(files_to_convert) - len(errors)}")
        logger.info(f"Files with errors: {len(errors)}")
        logger.info(f"Files with warnings: {len(warnings)}")
        logger.info(f"Total disk space saved: {total_space_saved / (1024 * 1024):.2f} MB")
