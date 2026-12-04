################################################################################
### lossy_convert.py
### Copyright (c) 2026, Joshua J Hamilton
### Converts a Lossless album (FLAC) to a Lossy album (MP3) at the same
### relative path, for the mirror command.
###
### Each FLAC file is encoded with LAME VBR quality 0 (V0), through ffmpeg's
### libmp3lame encoder. The tags are carried over from the FLAC file, as
### ID3v2.4 with no ID3v1 tag and no cover art. The files that the Lossy
### library may hold besides MP3 files (.pdf, README.txt, Setlist Info.txt)
### are copied too. The converter leaves an ffmpeg TSSE frame in each MP3;
### the cleanup command removes it.
###
### Safe to run again: a finished MP3 is left alone, so a stopped run picks up
### where it stopped.
################################################################################

################################################################################
### Import packages
################################################################################

import hashlib
import logging
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from mutagen.flac import FLAC
from mutagen.mp3 import MP3

logger = logging.getLogger(__name__)

################################################################################
### Constants
################################################################################

# A file being written has this ending. It gets its final name only when it is complete.
TEMP_SUFFIX = '.convert-tmp'
TEMP_HASH_LENGTH = 16

# The files that the Lossy library keeps besides MP3 files. Names are compared in lower case.
EXTRA_NAMES = {'readme.txt', 'setlist info.txt'}
EXTRA_SUFFIXES = {'.pdf'}

# A finished MP3 is the same length as its FLAC file, give or take this many seconds.
LENGTH_TOLERANCE_SECONDS = 1.0

# The tracks are encoded at lower priority, so the NAS stays responsive.
NICE_LEVEL = '10'

################################################################################
### Data classes
################################################################################

@dataclass
class TrackTask:
    """One FLAC file to convert."""
    source: Path
    destination: Path


@dataclass
class AlbumResult:
    """What happened to one album."""
    lossless_path: str
    lossy_path: str = ''
    tracks_expected: int = 0
    tracks_converted: int = 0
    tracks_skipped: int = 0
    tracks_failed: int = 0
    extras_copied: int = 0
    notes: list[str] = field(default_factory=list)
    # The MP3 files in place at the end (converted now, or finished by an earlier run).
    mp3_paths: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        """
        Returns:
            True when the album has at least one track and every track is in place.
        """
        in_place = self.tracks_converted + self.tracks_skipped
        return self.tracks_expected > 0 and not self.tracks_failed and in_place == self.tracks_expected

################################################################################
### Define functions
################################################################################

def check_encoder() -> Optional[str]:
    """
    Check that ffmpeg is installed and has the LAME MP3 encoder.

    Returns:
        A message describing the problem, or None if ffmpeg is ready.
    """
    try:
        result = subprocess.run(
            ['ffmpeg', '-hide_banner', '-encoders'], capture_output=True, text=True, check=False,
        )
    except FileNotFoundError:
        return "ffmpeg was not found. Run this command inside the music-tagger container."
    if 'libmp3lame' not in result.stdout:
        return "this ffmpeg has no libmp3lame encoder."
    return None


def find_flac_files(album_path: Path) -> list[Path]:
    """
    Find the FLAC files of an album, including those in disc folders.

    Args:
        album_path: The Lossless album folder.

    Returns:
        The FLAC files, sorted by path.
    """
    return sorted(
        Path(directory) / name
        for directory, _, names in os.walk(album_path)
        for name in names if name.lower().endswith('.flac')
    )


def find_extras(album_path: Path) -> list[Path]:
    """
    Find the non-audio files that are kept with an album.

    Args:
        album_path: The Lossless album folder.

    Returns:
        The .pdf, README.txt, and Setlist Info.txt files anywhere under the album.
    """
    extras = []
    for directory, _, names in os.walk(album_path):
        for name in names:
            if name.lower() in EXTRA_NAMES or Path(name).suffix.lower() in EXTRA_SUFFIXES:
                extras.append(Path(directory) / name)
    return sorted(extras)


def remove_leftover_temp_files(folders: set[Path]) -> None:
    """
    Delete the half-written files that an earlier, stopped run left behind.

    Args:
        folders: The destination folders to look in. Their subfolders are not searched.
    """
    for folder in folders:
        if not folder.is_dir():
            continue
        for path in folder.iterdir():
            if path.name.endswith(TEMP_SUFFIX):
                logger.warning(f"Removing leftover temporary file: {path}")
                path.unlink()


def audio_length(path: Path) -> Optional[float]:
    """
    Read the length of a FLAC or MP3 file.

    Args:
        path: Path to the audio file. A name that ends in .flac is read as a
            FLAC file. Any other name, including a temporary name, is read as an MP3.

    Returns:
        The length in seconds, or None if the file cannot be read.
    """
    try:
        if path.name.lower().endswith('.flac'):
            return FLAC(path).info.length
        return MP3(path).info.length
    except Exception:
        return None


def temporary_path(destination: Path) -> Path:
    """
    Name the temporary file for a destination, in the same folder.

    The name is short and always the same length: a dot, 16 hex digits from the
    destination's file name, and TEMP_SUFFIX. A temporary name built by adding
    the suffix to the destination's name would be too long for the file system
    when the destination's name is already near the limit of 255 bytes. The same
    destination always gets the same temporary name, and two destinations in one
    folder never share one (their file names differ).

    Args:
        destination: The final path of the file.

    Returns:
        The temporary path, in the folder of the destination.
    """
    digest = hashlib.md5(destination.name.encode('utf-8')).hexdigest()[:TEMP_HASH_LENGTH]
    return destination.with_name(f'.{digest}{TEMP_SUFFIX}')


def lengths_match(source: Path, candidate: Path) -> bool:
    """
    Check that an MP3 file is as long as the FLAC file it came from.

    Args:
        source: The FLAC file.
        candidate: The MP3 file, finished or temporary.

    Returns:
        True if both can be read and their lengths differ by no more than
        LENGTH_TOLERANCE_SECONDS.
    """
    source_length = audio_length(source)
    candidate_length = audio_length(candidate)
    if source_length is None or candidate_length is None:
        return False
    return abs(source_length - candidate_length) <= LENGTH_TOLERANCE_SECONDS


def build_ffmpeg_command(source: Path, temporary: Path) -> list[str]:
    """
    Build the command that encodes one FLAC file as an MP3 file.

    Args:
        source: The FLAC file.
        temporary: The temporary output file.

    Returns:
        The command, as a list for subprocess.
    """
    command = [
        'ffmpeg', '-nostdin', '-v', 'error', '-y',
        '-i', str(source),
        '-map', '0:a:0',               # the first audio stream only: no cover art
        '-map_metadata', '0',          # carry the tags over
        '-c:a', 'libmp3lame', '-q:a', '0',   # LAME VBR quality 0, the same as lame -V0
        '-id3v2_version', '4', '-write_id3v1', '0',
        '-f', 'mp3',                   # the temporary name does not end in .mp3
        str(temporary),
    ]
    if shutil.which('nice'):
        command = ['nice', '-n', NICE_LEVEL] + command
    return command


def first_line(text: str) -> str:
    """
    Take the first line of a message, so a long error stays on one line.

    Args:
        text: The message, possibly with many lines.

    Returns:
        The first non-empty line, or an empty string.
    """
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ''


def convert_track(task: TrackTask) -> tuple[TrackTask, str, str]:
    """
    Convert one FLAC file to MP3.

    The MP3 is written under a temporary name and renamed only when ffmpeg
    succeeds and the length is right. An MP3 that already exists is never
    overwritten.

    Args:
        task: The FLAC file and the MP3 file to make.

    Returns:
        (task, outcome, reason). outcome is 'converted', 'skipped', or 'failed'.
        reason is empty unless the track failed.
    """
    source, destination = task.source, task.destination

    # A finished MP3 from an earlier run is kept. One of the wrong length is a problem for the user.
    if destination.exists():
        if lengths_match(source, destination):
            return task, 'skipped', ''
        return task, 'failed', "the MP3 already exists, but its length differs from the FLAC; not overwritten"

    temporary = temporary_path(destination)
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(build_ffmpeg_command(source, temporary), capture_output=True, text=True)
        if result.returncode != 0:
            temporary.unlink(missing_ok=True)
            logger.debug(f"{source}: ffmpeg said:\n{result.stderr.strip()}")
            return task, 'failed', f"ffmpeg failed: {first_line(result.stderr) or result.returncode}"
        if not lengths_match(source, temporary):
            temporary.unlink(missing_ok=True)
            return task, 'failed', "the MP3 is missing, or its length differs from the FLAC"
        os.replace(temporary, destination)
    except OSError as error:
        temporary.unlink(missing_ok=True)
        return task, 'failed', str(error)
    return task, 'converted', ''


def copy_extras(extras: list[tuple[Path, Path]], result: AlbumResult) -> None:
    """
    Copy the .pdf, README.txt, and Setlist Info.txt files of an album.

    A file that is already in the Lossy album is left alone. Each file is copied
    under a temporary name first, like the tracks.

    Args:
        extras: (source, destination) pairs.
        result: The album result, which counts the copies and holds the notes.
    """
    for source, destination in extras:
        if destination.exists():
            continue
        temporary = temporary_path(destination)
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, temporary)
            os.replace(temporary, destination)
            result.extras_copied += 1
        except OSError as error:
            temporary.unlink(missing_ok=True)
            result.notes.append(f"{source.name}: not copied: {error}")
            logger.error(f"{source}: not copied: {error}")


def convert_album(lossless_album: Path, lossless_root: Path, lossy_root: Path, jobs: int = 3) -> AlbumResult:
    """
    Convert one Lossless album to a Lossy album at the same relative path, with
    the same disc folders and file names (only the extension differs).

    Args:
        lossless_album: The Lossless album folder, below lossless_root.
        lossless_root: The Lossless library folder.
        lossy_root: The Lossy library folder.
        jobs: How many tracks to convert at the same time.

    Returns:
        The album result. Its notes say why it is not complete, when it is not.
    """
    result = AlbumResult(lossless_path=str(lossless_album))
    try:
        relative = lossless_album.relative_to(lossless_root)
    except ValueError:
        result.notes.append(f"not inside the Lossless library folder ({lossless_root})")
        return result
    lossy_album = lossy_root / relative
    result.lossy_path = str(lossy_album)

    flac_files = find_flac_files(lossless_album)
    result.tracks_expected = len(flac_files)
    if not flac_files:
        result.notes.append("no FLAC files found")
        return result

    tasks = [
        TrackTask(source, lossy_root / source.relative_to(lossless_root).with_suffix('.mp3'))
        for source in flac_files
    ]
    remove_leftover_temp_files({task.destination.parent for task in tasks})

    # Each ffmpeg process does the work. The threads only wait for the processes, so threads are enough.
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as executor:
        outcomes = list(executor.map(convert_track, tasks))
    for task, outcome, reason in outcomes:
        if outcome == 'converted':
            result.tracks_converted += 1
        elif outcome == 'skipped':
            result.tracks_skipped += 1
        else:
            result.tracks_failed += 1
            result.notes.append(f"{task.source.name}: {reason}")
            logger.error(f"{task.source}: {reason}")
        if outcome != 'failed':
            result.mp3_paths.append(str(task.destination))

    copy_extras(
        [(extra, lossy_root / extra.relative_to(lossless_root)) for extra in find_extras(lossless_album)],
        result,
    )
    return result
