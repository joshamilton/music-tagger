################################################################################
### cue_log.py
### Copyright (c) 2026, Joshua J Hamilton
### Shared CUE/LOG file renaming for standardize.
###
### plan_cue_log() is pure: given an album's resolved ALBUM title and the
### canonical name of each disc folder, it returns the CUE/LOG renames to
### make, the files already named correctly, and the folders to flag for a
### human (more than one .cue or .log in one folder, or -- classical only
### -- a title that will not resolve).
###
### apply_cue_log() is the one filesystem-touching function.
###
### Shared by the popular and classical libraries. See
### plan-popular-standardize-cue-log.md.
################################################################################

################################################################################
### Import packages
################################################################################

import os
from dataclasses import dataclass, field
from typing import Optional

from utils import filenames_match, find_cue_log_files, rename_within, sanitize_path_component

################################################################################
### Data class
################################################################################

@dataclass
class CueLogResult:
    """
    plan_cue_log's return.

    Attributes:
        flags: (directory, filename, reason) per file that needs a
            human -- one entry per file, so a caller can build one row per
            file or join the reasons.
        renames: (directory, old_name, new_name) per file whose
            name differs from the target. Safe to apply.
        already_correct: (directory, old_name, new_name) per file
            that is already named correctly -- classical writes these as
            'skipped' rows; popular ignores them.
    """
    flags: list[tuple[str, str, str]] = field(default_factory=list)
    renames: list[tuple[str, str, str]] = field(default_factory=list)
    already_correct: list[tuple[str, str, str]] = field(default_factory=list)

    @property
    def flag_reasons(self) -> list[str]:
        """
        One string per flagged folder-and-reason, for a popular album row:
        "<reason>: <file>, <file>". The reason leads so the flag_reason
        column sorts with related flags next to each other; the file names
        follow, comma-joined and sorted.

        Returns:
            The reason strings, in the order the folders were first flagged.
        """
        grouped = {}
        for directory, name, reason in self.flags:
            grouped.setdefault((directory, reason), []).append(name)
        return [
            f"{reason}: {', '.join(sorted(names))}"
            for (_directory, reason), names in grouped.items()
        ]

################################################################################
### Plan
################################################################################

def plan_cue_log(
    album_path: str,
    album_title: Optional[str],
    disc_labels: dict[str, str],
    *,
    unresolved_reason: str = "the ALBUM tag does not resolve to a single value",
    flag_unresolved_title: bool = True,
    cue_log_by_dir: Optional[dict[str, tuple[list[str], list[str]]]] = None,
) -> CueLogResult:
    """
    Plan the CUE/LOG renames for one album.

    Target names:
      - a file in the album folder itself -> "<Album>.cue" / "<Album>.log"
      - a file inside a disc folder -> "<Album> - <Disc N>.cue", where
        "<Disc N>" is that disc folder's canonical name (from disc_labels).
    "<Album>" is album_title run through utils.sanitize_path_component.

    A folder holding more than one .cue (or more than one .log) is always
    flagged and its files are left untouched -- there is no safe way to
    pick which one is canonical.

    Args:
        album_path: Path to the album folder.
        album_title: the album's single resolved ALBUM value
            (already whitespace-clean), or None when it cannot be
            resolved.
        disc_labels: {current_disc_subfolder_name: "Disc N"} for
            every disc folder of the album; empty for a single-disc album.
            The key locates the folder on disk; the value is the name to
            put in the CUE/LOG filename (so a disc folder that is itself
            about to be renamed still gets the right CUE name, and the
            folder rename carries it).
        unresolved_reason: reason text when album_title is None
            (classical passes its own "conflicting Album titles ..." etc).
        flag_unresolved_title: when True (classical), a single
            CUE/LOG in a folder is flagged if album_title is None. When
            False (popular), that case is silent -- the missing/mixed
            ALBUM tag is already flagged elsewhere on the album's row --
            but a multi-file folder is still flagged.
        cue_log_by_dir: {dirpath: (cue_names, log_names)}
            from utils.scan_album_tree, when the caller already walked the
            tree. None falls back to a fresh find_cue_log_files listing
            per location.

    Returns:
        The flags, renames, and already-correct files for the album.
    """
    result = CueLogResult()

    locations = [(album_path, None)]
    for name, label in sorted(disc_labels.items()):
        locations.append((os.path.join(album_path, name), label))

    for directory, disc_label in locations:
        if cue_log_by_dir is not None:
            cues, logs = cue_log_by_dir.get(directory, ([], []))
        else:
            cues, logs = find_cue_log_files(directory)
        for names, ext in ((cues, '.cue'), (logs, '.log')):
            if not names:
                continue
            if len(names) > 1:
                reason = f"multiple {ext} files in one folder -- rename by hand"
                for name in sorted(names):
                    result.flags.append((directory, name, reason))
                continue

            old_name = names[0]
            if album_title is None:
                if flag_unresolved_title:
                    result.flags.append((directory, old_name, unresolved_reason))
                continue

            base = sanitize_path_component(album_title)
            if disc_label is not None:
                base = f"{base} - {disc_label}"
            new_name = f"{base}{ext}"
            if filenames_match(old_name, new_name):
                result.already_correct.append((directory, old_name, new_name))
            else:
                result.renames.append((directory, old_name, new_name))

    return result

################################################################################
### Apply
################################################################################

def apply_cue_log(renames: list[tuple[str, str, str]]) -> list[str]:
    """
    Apply CueLogResult.renames on disk. Each entry is
    (directory, old_name, new_name); the rename is done with
    utils.rename_within, so a target that already exists as a different
    file is reported, not overwritten.

    Args:
        renames: (directory, old_name, new_name) per file to rename.

    Returns:
        Error message strings (empty on full success).
    """
    errors = []
    for directory, old_name, new_name in renames:
        errors.extend(rename_within(directory, old_name, new_name, is_file=True))
    return errors
