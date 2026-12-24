################################################################################
### convert_flac_to_mp3.py
### Copyright (c) 2026, Joshua J Hamilton
### Converts FLAC files to MP3 files, each next to its FLAC file, with the
### same encoder as the mirror command (lossy_convert.py).
###
### With --overwrite, a FLAC file is deleted once its MP3 is in place. A FLAC
### file whose conversion failed is kept.
###
### Reports go to --output-dir: convert_flac_to_mp3.csv (dry run) and
### convert_flac_to_mp3_errors.csv (every run that converts). Each is written
### even when it has no rows.
###
### Safe to run again: a finished MP3 is left alone.
################################################################################

################################################################################
### Import packages
################################################################################

import argparse
import csv
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tqdm import tqdm

import lossy_convert
from convert_flac_to_flac import resolve_output_dir
from utils import console_logging_through_tqdm, find_flac_files

logger = logging.getLogger(__name__)

################################################################################
### Constants
################################################################################

# Report names, written to --output-dir.
DRY_RUN_REPORT = 'convert_flac_to_mp3.csv'
ERROR_REPORT = 'convert_flac_to_mp3_errors.csv'

################################################################################
### Define functions
################################################################################

def read_file_list(file_list_path: str) -> list[str]:
    """
    Read the FLAC file paths from the file_path column of a CSV file.

    Args:
        file_list_path: Path to the CSV file.

    Returns:
        The paths, in file order.

    Raises:
        ValueError: If there is no file_path column, or a path does not end in
            .flac. An MP3 path would be its own destination, and --overwrite
            would then delete it.
    """
    with open(file_list_path, 'r', newline='', encoding='utf-8-sig') as csvfile:
        reader = csv.DictReader(csvfile)
        if 'file_path' not in (reader.fieldnames or []):
            raise ValueError(f"{file_list_path} has no file_path column.")
        paths = [row['file_path'] or '' for row in reader]
    for path in paths:
        if not path.lower().endswith('.flac'):
            raise ValueError(f"{file_list_path} lists a path that is not a FLAC file: '{path}'")
    return paths


def build_tasks(flac_paths: list[str]) -> list[lossy_convert.TrackTask]:
    """
    Pair each FLAC file with the MP3 file to make next to it.

    Args:
        flac_paths: FLAC file paths. A path listed twice is used once.

    Returns:
        One task per FLAC file, sorted by path.
    """
    return [
        lossy_convert.TrackTask(Path(path), Path(path).with_suffix('.mp3'))
        for path in sorted(set(flac_paths))
    ]


def convert_tasks(
    tasks: list[lossy_convert.TrackTask], jobs: int
) -> list[tuple[lossy_convert.TrackTask, str, str]]:
    """
    Convert the files, several at a time, with a progress bar.

    Args:
        tasks: The files to convert.
        jobs: Tracks converted at the same time.

    Returns:
        One (task, outcome, reason) per task, as lossy_convert.convert_track
        returns it.
    """
    lossy_convert.remove_leftover_temp_files({task.destination.parent for task in tasks})
    # Each ffmpeg process does the work. The threads only wait for the processes.
    with console_logging_through_tqdm(), ThreadPoolExecutor(max_workers=max(1, jobs)) as executor:
        return list(tqdm(
            executor.map(lossy_convert.convert_track, tasks),
            total=len(tasks), desc="Converting files",
        ))


def write_report(path: str, fieldnames: list[str], rows: list[dict[str, str]]) -> None:
    """
    Write one CSV report.

    Args:
        path: The report file.
        fieldnames: Column names.
        rows: One dictionary per row.
    """
    with open(path, 'w', newline='', encoding='utf-8-sig') as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

################################################################################
### Define run function
################################################################################

def run(args: argparse.Namespace) -> None:
    """
    Entry point for `tagger.py convert-flac-to-mp3`.

    Args:
        args: Parsed arguments with dir, file_list, dry_run, overwrite, jobs,
            and optionally output_dir and library_type.

    Raises:
        ValueError: If the file list is not usable.
        RuntimeError: If ffmpeg is not ready, or any file failed.
    """
    output_dir = resolve_output_dir(args)
    logger.info(f"Reports go to {output_dir}.")
    paths = read_file_list(args.file_list) if args.file_list else find_flac_files(args.dir)
    tasks = build_tasks(paths)

    if args.dry_run:
        rows = [
            {
                'file_path': str(task.source),
                'mp3_path': str(task.destination),
                'action': 'exists' if task.destination.exists() else 'convert',
            }
            for task in tasks
        ]
        write_report(os.path.join(output_dir, DRY_RUN_REPORT), ['file_path', 'mp3_path', 'action'], rows)
        to_convert = sum(row['action'] == 'convert' for row in rows)
        logger.info(f"Dry run complete. List of files saved to {DRY_RUN_REPORT}.")
        logger.info(f"Files to convert: {to_convert}. MP3 already there: {len(rows) - to_convert}.")
        return

    problem = lossy_convert.check_encoder()
    if problem:
        raise RuntimeError(problem)

    errors = []
    converted = skipped = deleted = 0
    for task, outcome, reason in convert_tasks(tasks, args.jobs):
        if outcome == 'failed':
            errors.append({'file_path': str(task.source), 'error': reason})
            logger.error(f"{task.source}: {reason}")
            continue
        if outcome == 'converted':
            converted += 1
        else:
            skipped += 1
        # 'converted' and 'skipped' both mean an MP3 of the right length is in place.
        if args.overwrite:
            try:
                task.source.unlink()
                deleted += 1
            except OSError as error:
                errors.append({'file_path': str(task.source), 'error': f"FLAC not deleted: {error}"})
                logger.error(f"{task.source}: FLAC not deleted: {error}")

    write_report(os.path.join(output_dir, ERROR_REPORT), ['file_path', 'error'], errors)
    logger.info(f"Files converted: {converted}. Skipped (MP3 already there): {skipped}.")
    if args.overwrite:
        logger.info(f"FLAC files deleted: {deleted}.")
    if errors:
        raise RuntimeError(f"{len(errors)} file(s) had errors. See {ERROR_REPORT}.")
