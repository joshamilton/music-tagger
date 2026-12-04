################################################################################
### disc_track.py
### Copyright (c) 2026, Joshua J Hamilton
### Shared DISCNUMBER / TRACKNUMBER rule engine for standardize.
###
### analyze_disc_track() is a pure function: it takes one album's disc
### folders and per-track disc/track tag values (already read by whatever
### caller did its own single walk of the album) and returns
###   - flag_reasons: human-readable strings for the dry-run report
###   - plan:         a DiscTrackPlan of the corrections
###
### apply_disc_folder_renames() and apply_subfolder_deletions() are the
### filesystem-touching appliers for a DiscTrackPlan's folder-level
### changes, shared by the popular and classical libraries.
###
### stage_disc_number(), stage_track_number(), and rename_track_file() are
### the per-file primitives a caller's own live-mode loop uses to apply a
### plan's tag_targets/pad_targets: the two stage_* functions mutate an
### already-open FLAC or MP3 in place without saving, so a caller can interleave
### other tag edits (Soloists normalization, whitespace trim, TitleCase)
### in the same open-and-save; rename_track_file() renames one track file
### on disk to match its (now staged) TrackNumber.
###
### Rules (requirements.md, "An album may have multiple 'DISC's"):
###   - every subfolder of an album is a disc folder named exactly
###     "Disc NN", NN zero-padded to the digit width of the highest disc
###     number (so a 2-disc set is "Disc 1"/"Disc 2"; a 10-or-more-disc
###     set is "Disc 01"); no extra text; disc numbers run 1..D over the
###     disc folders that hold audio. A disc folder with no audio is not a
###     disc: it is deleted (its .cue and .log files with it) unless it holds
###     a .pdf, which blocks the album
###   - DISCNUMBER exists only on a multi-disc set, is numeric, matches
###     the disc folder's number and padding, is the same for every track
###     in a disc folder, and is present on every track. An "N/total" form
###     ("1/2") reads as disc N and the "/total" is dropped as a Tier 2
###     fix. A single-disc album that carries DISCNUMBER is either a stray
###     tag to strip (every value is disc one, no repeated track number)
###     or a mis-organized multi-disc set flattened into one folder (any
###     other case) -- the latter is blocked, not auto-stripped
###   - TRACKNUMBER is present on every track, is a bare number, runs 1..N
###     within each disc with no gaps or duplicates (restarting at 1 per
###     disc), and is padded to the album's widest track number. An
###     "N/total" form ("5/12") reads as track N and the "/total" is
###     dropped as a Tier 2/3 fix, the same as an "N/total" DISCNUMBER.
###   - leading/trailing whitespace on a raw DISCNUMBER / TRACKNUMBER
###     value is its own flag
###
### Live-mode tiers:
###   Tier 1 (always, even on a blocked album): zero-pad TRACKNUMBER and
###     rename the track file to match; rename a disc folder whose target
###     name is unambiguous (padding, a "CD"/"Disk" prefix, or a trailing
###     subtitle/date-range/annotation stripped) -- never a folder whose
###     trailing text might itself be another disc number ("Disc 1 - 2"),
###     which stays in manual_subfolders/blocked instead. Neither of these
###     depends on resolving whatever else is blocking the album.
###   Tier 2/3 (only when the album is not blocked): DISCNUMBER set to
###     match its folder, strip a stray single-disc DISCNUMBER, drop an
###     "N/total" suffix from DISCNUMBER or TRACKNUMBER, per-disc renumber
###     of numbering that runs continuously across discs, deletion of a
###     non-disc subfolder that holds no file to keep (audio, or another
###     extension the library format allows: lossless .flac/.cue/.log/.pdf,
###     lossy .mp3/.pdf), deletion of a disc folder that holds no audio, and
###     renumbering the disc folders that hold audio to 1..D when their
###     numbers have a gap (folder names, DISCNUMBER tags, and CUE/LOG names).
###   Tier 4 (never; album stays blocked): a disc folder whose trailing
###     text may itself be another disc number, duplicate disc numbers, gaps
###     or duplicates in track numbers, a disc folder with no audio that
###     holds a .pdf, a non-numeric DISCNUMBER or TRACKNUMBER, a lone disc
###     folder, loose audio, a flattened multi-disc set, a non-disc
###     subfolder holding files to keep.
################################################################################

################################################################################
### Import packages
################################################################################

import logging
import os
import re
import shutil
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from audio_backend import AudioFile
from utils import (
    filenames_match,
    get_tag,
    has_untrimmed_whitespace,
    parse_disc_number,
    parse_track_number,
    prune_excluded_dirs,
    real_path,
    same_fs_object,
    track_pad_width,
)

################################################################################
### Constants
################################################################################

logger = logging.getLogger(__name__)

# A disc folder name that is already canonical: "Disc " + one or more
# digits, nothing else.
STRICT_DISC_RE = re.compile(r'^Disc (\d+)$')

# A disc-like folder name broken into its number and whatever text trails
# it: "CD1", "Disk 02", "Disc 1 - Live in Tokyo". Mirrors
# utils.parse_disc_number's leading match so the two agree on what counts
# as a disc folder.
DISC_PREFIX_RE = re.compile(r'^(?:CD|Disc|Disk)\s*(\d+)\s*(.*)$', re.IGNORECASE)

# A leading separator / conjunction on a disc folder's trailing text --
# stripped before checking whether a bare number follows (which would
# suggest "Disc 1 - 2" or "Disc 1 & 2", a combined disc, not a subtitle).
_COMBINED_LEADING_RE = re.compile(
    r'^(?:[-–—:/,]|&|\+|and|to|thru|through)\s*', re.IGNORECASE
)
_PAREN_WRAPPED_RE = re.compile(r'^[(\[].*[)\]]$')

# A track filename that leads with its number: "07 - Title.flac" (or .mp3).
_TRACK_FILE_RE = re.compile(r'^(\d+)( - .*)$')

# The "TRACKNUMBER is not padded" reason. A live run pads every album
# unconditionally, so when this is the only thing wrong with an album it
# is dropped from the report (see DiscTrackResult / analyze_disc_track).
_UNPADDED_REASON_PREFIX = "TRACKNUMBER is not padded to "

################################################################################
### Data classes
################################################################################

@dataclass
class DiscTrackTrack:
    """
    One track's disc/track facts, filled by the caller from its own walk.

    Attributes:
        full_path: Absolute path to the track file (FLAC or MP3).
        disc_folder: Name of the immediate folder the track
            sits in, relative to the album folder, or None when the track
            is directly in the album folder.
        discnumber_raw: DISCNUMBER tag value exactly as
            stored (not trimmed), or None/'' when absent.
        tracknumber_raw: TRACKNUMBER tag value exactly as
            stored (not trimmed), or None/'' when absent.
        file_basename: The track file's own filename.
    """
    full_path: str
    disc_folder: Optional[str]
    discnumber_raw: Optional[str]
    tracknumber_raw: Optional[str]
    file_basename: str


@dataclass
class DiscTrackInput:
    """
    One album's input to analyze_disc_track.

    Attributes:
        album_path: Absolute path to the album folder.
        subfolders: {immediate-subdir-name: holds_keep_file}. The
            boolean matters only for non-disc subfolders -- whether the
            folder contains a file to keep anywhere inside, so live mode
            knows if deleting it would lose something. See
            utils.scan_album_tree and utils.album_subfolder_keepmap.
        tracks: DiscTrackTrack, one per track file under the album.
    """
    album_path: str
    subfolders: dict[str, bool]
    tracks: list[DiscTrackTrack]


@dataclass
class DiscTrackPlan:
    """
    The corrected state for a --live run.

    Attributes:
        disc_folder_renames: (old_name, new_name) for a disc folder
            whose name needs normalizing -- padding, a "CD"/"Disk" prefix,
            or trailing text stripped. The target is always unambiguous
            (never a folder whose trailing text might itself be another
            disc number -- that's manual_subfolders instead), so this is
            safe to apply even on a blocked album.
        removed_disc_text: (old_name, stripped_text) for each disc
            folder in disc_folder_renames that lost trailing text; live
            mode logs these at WARNING so a meaningful subtitle is
            recoverable.
        renumber_renames: (old_name, new_name) for every disc folder that
            holds audio whose name changes when the discs are renumbered
            1..D (the disc numbers have a gap). Tier 2/3: applied instead of
            disc_folder_renames, and only when the album is not blocked,
            because the DISCNUMBER tags change with it (see
            folder_renames_to_apply).
        subfolder_deletions: non-disc subfolder names that hold no
            file to keep, and disc folder names that hold no audio and
            nothing to keep -- deleted whole on a --live run when the
            album is not blocked, before any rename.
        manual_subfolders: non-disc subfolders that DO hold a
            keep-list file, or disc folders whose trailing text may name a
            second disc -- these block the album, and are never in
            disc_folder_renames.
        pad_targets: full_path -> padded TRACKNUMBER string. Tier 1:
            applied on every --live run, even a blocked album.
        tag_targets: full_path -> {'discnumber': str|None,
            'tracknumber': str}. Tier 2/3: DISCNUMBER set/strip and
            per-disc renumbering, applied only when the album is not
            blocked. A None discnumber means "remove the tag".
        blocked: True when something manual (a duplicate disc number, a gap
            or duplicate in a track sequence, a disc folder with no audio
            that holds a .pdf, a lone disc folder, loose audio, a flattened
            multi-disc set, a non-numeric DISCNUMBER or TRACKNUMBER, mixed
            DISCNUMBER within a disc, a missing DISCNUMBER, a non-disc
            subfolder holding files to keep) means live mode must apply
            Tier 1 only and leave the rest for a human.
    """
    disc_folder_renames: list[tuple[str, str]] = field(default_factory=list)
    renumber_renames: list[tuple[str, str]] = field(default_factory=list)
    removed_disc_text: list[tuple[str, str]] = field(default_factory=list)
    subfolder_deletions: list[str] = field(default_factory=list)
    manual_subfolders: list[str] = field(default_factory=list)
    pad_targets: dict[str, str] = field(default_factory=dict)
    tag_targets: dict[str, dict[str, Optional[str]]] = field(default_factory=dict)
    blocked: bool = False

    def folder_renames_to_apply(self) -> list[tuple[str, str]]:
        """
        The disc folder renames a --live run applies: the renumbering when
        the album is not blocked and has one (it covers every disc folder
        whose name changes, so it replaces disc_folder_renames), else
        disc_folder_renames (Tier 1, safe on a blocked album).

        Returns:
            (old_name, new_name) pairs.
        """
        if not self.blocked and self.renumber_renames:
            return self.renumber_renames
        return self.disc_folder_renames


@dataclass
class DiscTrackResult:
    """
    analyze_disc_track's return.

    Attributes:
        flag_reasons: reasons for the dry-run report. The
            "TRACKNUMBER is not padded" reason is dropped from this list
            when it is the *only* thing wrong with the album -- a live run
            pads unconditionally, so a standalone padding row is noise
            (see needs_padding).
        plan: the corrections a --live run applies.
        needs_padding: True when any track number needs padding,
            whether or not that reason survived into flag_reasons -- for a
            "N albums need a live pass" count in the run summary.
        disc_labels: {current_disc_subfolder_name: canonical
            "Disc N"} for every disc-like subfolder of the album. Consumed
            by the CUE/LOG rename (cue_log.plan_cue_log); empty for a
            single-disc album.
    """
    flag_reasons: list[str] = field(default_factory=list)
    plan: DiscTrackPlan = field(default_factory=DiscTrackPlan)
    needs_padding: bool = False
    disc_labels: dict[str, str] = field(default_factory=dict)

################################################################################
### Helpers
################################################################################

def disc_pad_width(numbers: Iterable[Any]) -> int:
    """
    Zero-pad width for a set of disc numbers: len(str(highest number)),
    minimum 1. The same rule utils.track_pad_width uses for track numbers.

    Args:
        numbers: Iterable of ints (non-ints and bools are ignored).

    Returns:
        Digits to pad disc numbers to (1 when there are none).
    """
    values = [n for n in numbers if isinstance(n, int) and not isinstance(n, bool)]
    if not values:
        return 1
    return len(str(max(values)))


def strict_disc_name(number: int, width: int) -> str:
    """
    Canonical disc folder name: "Disc " + number zero-padded to width.

    Args:
        number: The disc number.
        width: Digits to pad to.

    Returns:
        The folder name, e.g. "Disc 02".
    """
    return f"Disc {str(number).zfill(width)}"


def _looks_like_combined_disc(trailing: str) -> bool:
    """
    True when a disc folder's trailing text might name a second disc
    ("Disc 1 - 2", "Disc 1 & 2", "Disc 1 Disc 2") rather than being a
    subtitle or an annotation. Text wholly wrapped in "()" or "[]" is
    always treated as an annotation (dates, "(Bad Rip)"), never a combined
    disc.

    A number after the leading connector only reads as another disc
    number when it is the *entire* remainder and a plausible disc count
    (1-2 digits): "Disc 1 - 2" is ambiguous, so it blocks. A longer number,
    or one followed by more text -- a year ("Disc 1 - 1996"), a year range
    ("Disc 01 - 1921-1923") -- is not a disc number at all, so it is a
    subtitle to strip, not a combined disc.
    """
    text = trailing.strip()
    if not text:
        return False
    if _PAREN_WRAPPED_RE.match(text):
        return False
    rest = _COMBINED_LEADING_RE.sub('', text, count=1).strip()
    if not rest:
        return False
    if re.match(r'(?i)(?:cd|disc|disk)\b', rest):
        return True
    return bool(re.fullmatch(r'\d{1,2}', rest))


def build_disc_track_input(
    album_path: str,
    track_records: list[dict[str, Any]],
    subfolders: dict[str, bool],
) -> DiscTrackInput:
    """
    Build a DiscTrackInput for one album.

    Shared by the popular and classical callers. Each entry of
    track_records is a dict with keys 'full_path', 'disc_folder',
    'discnumber', 'tracknumber', 'file_basename' -- the normalized shape
    both libraries produce from their own album walk.

    subfolders: the {name: holds_keep_file} map from utils.scan_album_tree
    (when the caller already walked the tree) or
    utils.album_subfolder_keepmap. Either one takes the library format,
    which decides which files keep a subfolder from being deleted.

    Returns:
        The album's input to analyze_disc_track.
    """
    return DiscTrackInput(
        album_path=album_path,
        subfolders=subfolders,
        tracks=[
            DiscTrackTrack(
                full_path=record.get('full_path', ''),
                disc_folder=record.get('disc_folder'),
                discnumber_raw=record.get('discnumber') or None,
                tracknumber_raw=record.get('tracknumber') or None,
                file_basename=record.get('file_basename', ''),
            )
            for record in track_records
        ],
    )


def _tag_target(plan: DiscTrackPlan, full_path: str, key: str, value: Optional[str]) -> None:
    """Record a Tier 2/3 tag target (applied only when not blocked)."""
    plan.tag_targets.setdefault(full_path, {})[key] = value


def _disc_numeric(raw: Optional[str]) -> Optional[str]:
    """
    The plain disc number a DISCNUMBER value denotes: its digits, or the
    numerator of an "N/total" form ("1/2" -> "1"). None when the value is
    not numeric at all. Mirrors how utils.parse_track_number reads a
    "7/12" TRACKNUMBER.

    Args:
        raw: A raw DISCNUMBER value.

    Returns:
        The disc number as digits, or None.
    """
    text = (raw or '').strip()
    if text.isdigit():
        return text
    head = text.split('/', 1)[0].strip()
    return head if head.isdigit() else None

################################################################################
### Analyze
################################################################################

def analyze_disc_track(data: DiscTrackInput) -> DiscTrackResult:
    """
    Check one album's disc folders and DISCNUMBER / TRACKNUMBER tags.

    Args:
        data: the album's disc folders and per-track tags.

    Returns:
        flag_reasons (empty when the album is compliant) and a
        DiscTrackPlan for --live mode.
    """
    result = DiscTrackResult()
    reasons = result.flag_reasons
    plan = result.plan
    tracks = data.tracks

    disc_like = {}
    for name in data.subfolders:
        number = parse_disc_number(name)
        if number is not None:
            disc_like[name] = number

    # A disc folder with no audio is not a disc: take it out of disc_like
    # (and out of the subfolders checked below) before anything is numbered.
    subfolders = _handle_discs_without_audio(data, disc_like, reasons, plan)

    multi_disc = len(disc_like) >= 2
    width = disc_pad_width(disc_like.values())
    result.disc_labels = {
        name: strict_disc_name(number, width) for name, number in disc_like.items()
    }

    _check_subfolders(subfolders, disc_like, width, reasons, plan)
    duplicate_discs = _check_disc_sequence(disc_like, reasons, plan)

    # Discs whose numbers have a gap are renumbered 1..D. The DISCNUMBER and
    # TRACKNUMBER checks below then work from the new numbers, so the tag
    # targets they write are the post-renumbering values.
    renumbered = None if duplicate_discs else _plan_renumbering(disc_like, reasons, plan)
    if renumbered:
        disc_like = renumbered
        width = disc_pad_width(renumbered.values())
        result.disc_labels = {
            name: strict_disc_name(number, width) for name, number in renumbered.items()
        }

    if len(disc_like) == 1:
        reasons.append(
            "album has a single disc folder; move its tracks up into the album folder"
        )
        plan.blocked = True

    _check_whitespace(tracks, reasons)
    by_folder = _check_discnumber(
        tracks, disc_like, width, multi_disc, reasons, plan, renumbered=bool(renumbered)
    )
    _check_tracknumber(tracks, by_folder, disc_like, multi_disc, reasons, plan)

    result.needs_padding = bool(plan.pad_targets)
    padding_only = [r for r in reasons if r.startswith(_UNPADDED_REASON_PREFIX)]
    if padding_only and len(padding_only) == len(reasons):
        # Padding is the only problem -- a live run fixes it every time, so
        # it does not earn a row in the review report.
        reasons.clear()

    return result


def _check_subfolders(
    subfolders: dict[str, bool],
    disc_like: dict[str, int],
    width: int,
    reasons: list[str],
    plan: DiscTrackPlan,
) -> None:
    """Every subfolder must be a canonical "Disc NN"."""
    for name in sorted(subfolders):
        number = disc_like.get(name)
        if number is None:
            # subfolders defaults an unknown name to "holds keep files" so
            # a caller that didn't scan contents never deletes anything.
            if subfolders.get(name, True):
                reasons.append(
                    f"subfolder '{name}' is not a disc folder and holds files to "
                    f"keep; move them out and remove it"
                )
                plan.manual_subfolders.append(name)
                plan.blocked = True
            else:
                reasons.append(
                    f"subfolder '{name}' is not a disc folder (no audio or other "
                    f"files to keep inside); will delete"
                )
                plan.subfolder_deletions.append(name)
            continue

        expected = strict_disc_name(number, width)
        if name == expected:
            continue
        match = DISC_PREFIX_RE.match(name)
        trailing = match.group(2).strip() if match else ''
        if not trailing:
            reasons.append(f"disc folder '{name}' is misnamed; expected '{expected}'")
            plan.disc_folder_renames.append((name, expected))
        elif _looks_like_combined_disc(trailing):
            reasons.append(
                f"disc folder '{name}' has extra text ('{trailing}') that may name "
                f"another disc; expected '{expected}' -- resolve by hand"
            )
            plan.manual_subfolders.append(name)
            plan.blocked = True
        else:
            reasons.append(
                f"disc folder '{name}' has extra text ('{trailing}'); expected "
                f"'{expected}' (text will be removed)"
            )
            plan.disc_folder_renames.append((name, expected))
            plan.removed_disc_text.append((name, trailing))


def _handle_discs_without_audio(
    data: DiscTrackInput,
    disc_like: dict[str, int],
    reasons: list[str],
    plan: DiscTrackPlan,
) -> dict[str, bool]:
    """
    A disc folder that holds no audio is not a disc. Remove each such folder
    from disc_like (in place) and plan what happens to it:
      - nothing but .cue/.log files, or nothing at all: delete it (Tier 2/3,
        with the other subfolder deletions);
      - a .pdf or another keep file other than .cue/.log: block the album,
        because deleting the file cannot be undone.

    Does nothing when no disc folder holds audio (loose audio, or an album
    with no audio at all): the other checks report that.

    Args:
        data: The album's disc folders and tracks.
        disc_like: {disc folder name: number}; modified in place.
        reasons: The flag reasons; appended to.
        plan: The album's plan; modified in place.

    Returns:
        The album's subfolders without the disc folders handled here.
    """
    subfolders = dict(data.subfolders)
    audio_folders = {t.disc_folder for t in data.tracks if t.disc_folder in disc_like}
    if not audio_folders:
        return subfolders

    for name in sorted(n for n in disc_like if n not in audio_folders):
        del disc_like[name]
        subfolders.pop(name, None)
        if data.subfolders.get(name, True):
            reasons.append(
                f"disc folder '{name}' holds no audio but holds a file to keep; "
                f"move it out and remove the folder"
            )
            plan.manual_subfolders.append(name)
            plan.blocked = True
        else:
            reasons.append(
                f"disc folder '{name}' holds no audio and nothing to keep but .cue/.log "
                f"files, if any, so it will be deleted"
            )
            plan.subfolder_deletions.append(name)
    return subfolders


def _check_disc_sequence(disc_like: dict[str, int], reasons: list[str], plan: DiscTrackPlan) -> bool:
    """
    Two disc folders must not share a disc number (a gap is not a problem:
    _plan_renumbering closes it).

    Args:
        disc_like: {disc folder name: number} of the discs that hold audio.
        reasons: The flag reasons; appended to.
        plan: The album's plan; modified in place.

    Returns:
        True when a disc number is used twice (the album is blocked).
    """
    numbers = sorted(disc_like.values())
    if len(set(numbers)) != len(numbers):
        duplicates = sorted({n for n in numbers if numbers.count(n) > 1})
        reasons.append(f"duplicate disc numbers among folders: {duplicates}")
        plan.blocked = True
        return True
    return False


def _plan_renumbering(
    disc_like: dict[str, int], reasons: list[str], plan: DiscTrackPlan
) -> Optional[dict[str, int]]:
    """
    Plan renumbering the disc folders that hold audio to 1..D, keeping their
    order, when their numbers are not already 1..D. Records the folder
    renames in plan.renumber_renames (final canonical names, padded to the
    width of D).

    Args:
        disc_like: {disc folder name: number} of the discs that hold audio,
            with no duplicate number.
        reasons: The flag reasons; appended to.
        plan: The album's plan; modified in place.

    Returns:
        {disc folder name: new number}, or None when no renumbering is needed
        (the numbers are already 1..D, or there are fewer than two discs).
    """
    numbers = sorted(disc_like.values())
    if len(numbers) < 2 or numbers == list(range(1, len(numbers) + 1)):
        return None

    ordered = sorted(disc_like, key=lambda name: disc_like[name])
    renumbered = {name: position for position, name in enumerate(ordered, start=1)}
    width = disc_pad_width(renumbered.values())
    plan.renumber_renames = [
        (name, strict_disc_name(number, width))
        for name, number in renumbered.items()
        if name != strict_disc_name(number, width)
    ]
    reasons.append(
        f"disc numbers are not contiguous 1..{len(numbers)}: {numbers}; "
        f"the discs will be renumbered 1..{len(numbers)}"
    )
    return renumbered


def _check_whitespace(tracks: list[DiscTrackTrack], reasons: list[str]) -> None:
    """Leading/trailing whitespace on a raw DISCNUMBER / TRACKNUMBER value."""
    total = len(tracks)
    for label, attr in (('DISCNUMBER', 'discnumber_raw'), ('TRACKNUMBER', 'tracknumber_raw')):
        bad = sum(
            1 for track in tracks
            if getattr(track, attr) and has_untrimmed_whitespace(getattr(track, attr))
        )
        if bad:
            reasons.append(
                f"{label} has leading/trailing whitespace on {bad} of {total} track(s)"
            )


def _check_discnumber(
    tracks: list[DiscTrackTrack],
    disc_like: dict[str, int],
    width: int,
    multi_disc: bool,
    reasons: list[str],
    plan: DiscTrackPlan,
    renumbered: bool = False,
) -> dict[str, list[DiscTrackTrack]]:
    """
    Check DISCNUMBER against the multi-disc rules. Returns the by-folder
    grouping (disc folder name -> [tracks]) so the track-number check can
    reuse it.

    disc_like and width hold the numbers the discs will have after the run;
    when renumbered is True those differ from the folder names on disk, so a
    changed DISCNUMBER is reported as part of the renumbering.
    """
    total = len(tracks)
    present = [t for t in tracks if (t.discnumber_raw or '').strip()]

    not_numeric = [t for t in present if _disc_numeric(t.discnumber_raw) is None]
    if not_numeric:
        seen = sorted({t.discnumber_raw.strip() for t in not_numeric})
        reasons.append(
            f"DISCNUMBER is not a number on {len(not_numeric)} track(s): {', '.join(seen)}"
        )
        plan.blocked = True

    slash_form = sorted({
        t.discnumber_raw.strip() for t in present
        if _disc_numeric(t.discnumber_raw) is not None
        and t.discnumber_raw.strip() != _disc_numeric(t.discnumber_raw)
    })
    if slash_form:
        reasons.append(
            f"DISCNUMBER carries a '/total' suffix ({', '.join(slash_form)}); "
            f"the '/total' will be dropped"
        )

    by_folder = {}
    for track in tracks:
        if track.disc_folder in disc_like:
            by_folder.setdefault(track.disc_folder, []).append(track)

    if not multi_disc:
        if present:
            _check_single_disc_discnumber(tracks, present, total, reasons, plan)
        return by_folder

    missing = [t for t in tracks if not (t.discnumber_raw or '').strip()]
    loose = sorted(t.file_basename for t in tracks if t.disc_folder not in disc_like)
    if missing and len(missing) == total and not loose:
        # No track has a DISCNUMBER and every track sits in a disc folder: the
        # folder name says which disc each track is on, so write it.
        reasons.append(
            f"DISCNUMBER missing on all {total} track(s) of a multi-disc album; "
            f"it will be set from the disc folder"
        )
        for folder, group in by_folder.items():
            expected_tag = str(disc_like[folder]).zfill(width)
            for track in group:
                _tag_target(plan, track.full_path, 'discnumber', expected_tag)
    elif missing:
        reasons.append(
            f"DISCNUMBER missing on {len(missing)} of {total} track(s) of a multi-disc album"
        )
        plan.blocked = True

    if loose:
        reasons.append(
            f"{len(loose)} track(s) are not inside a disc folder on a multi-disc "
            f"album: {', '.join(loose)}"
        )
        plan.blocked = True

    for folder, group in sorted(by_folder.items()):
        present_in_group = [t for t in group if (t.discnumber_raw or '').strip()]
        if not present_in_group:
            continue
        denoted = {_disc_numeric(t.discnumber_raw) for t in present_in_group}
        if None in denoted:
            continue  # non-numeric on some track: already flagged and blocked
        if len(denoted) > 1:
            raw_values = sorted({t.discnumber_raw.strip() for t in present_in_group})
            reasons.append(
                f"disc folder '{folder}': tracks disagree on DISCNUMBER: {', '.join(raw_values)}"
            )
            plan.blocked = True
            continue
        expected_tag = str(disc_like[folder]).zfill(width)
        raw_forms = sorted({t.discnumber_raw.strip() for t in present_in_group})
        if raw_forms != [expected_tag]:
            if renumbered:
                reasons.append(
                    f"disc folder '{folder}': DISCNUMBER {' | '.join(raw_forms)} will be "
                    f"set to '{expected_tag}' to match the renumbered folder"
                )
            else:
                reasons.append(
                    f"disc folder '{folder}': DISCNUMBER {' | '.join(raw_forms)} does not "
                    f"match the folder (expected '{expected_tag}')"
                )
            for track in group:
                _tag_target(plan, track.full_path, 'discnumber', expected_tag)

    return by_folder


def _check_single_disc_discnumber(
    tracks: list[DiscTrackTrack],
    present: list[DiscTrackTrack],
    total: int,
    reasons: list[str],
    plan: DiscTrackPlan,
) -> None:
    """
    An album with no disc folders carries DISCNUMBER on some tracks. Decide
    whether that is a stray tag to strip, or the fingerprint of a
    multi-disc set someone flattened into one folder.

    Genuinely removable (stray tag): every DISCNUMBER value present is disc
    one, and no track number repeats. Then the fix is deterministic --
    strip the tag from every track -- and the plan records it.

    Otherwise (a value denoting disc 2+, or a repeated track number): this
    is a mis-organized multi-disc set. Say so and block -- live mode must
    not touch it, and stripping the tag would destroy the only evidence of
    the original disc layout. A non-numeric value is already flagged and
    blocked by the caller, so it is left out of this decision.
    """
    present_values = sorted({(track.discnumber_raw or '').strip() for track in present})
    if any(_disc_numeric(value) is None for value in present_values):
        return
    all_disc_one = all(_disc_numeric(value) == '1' for value in present_values)

    track_numbers = [
        number for number in (parse_track_number(t.tracknumber_raw) for t in tracks)
        if number is not None
    ]
    has_duplicate_tracks = len(track_numbers) != len(set(track_numbers))

    if all_disc_one and not has_duplicate_tracks:
        reasons.append(
            f"DISCNUMBER present on {len(present)} of {total} track(s) of a "
            f"single-disc album; remove it"
        )
        for track in tracks:
            _tag_target(plan, track.full_path, 'discnumber', None)
        return

    reasons.append(
        f"mis-organized multi-disc set: {len(present)} of {total} track(s) carry "
        f"DISCNUMBER ({', '.join(present_values)}) but there are no disc folders; "
        f"some tracks likely sit loose in the album root"
    )
    plan.blocked = True


def _check_tracknumber(
    tracks: list[DiscTrackTrack],
    by_folder: dict[str, list[DiscTrackTrack]],
    disc_like: dict[str, int],
    multi_disc: bool,
    reasons: list[str],
    plan: DiscTrackPlan,
) -> None:
    """
    Check TRACKNUMBER format, per-disc 1..N contiguity, and padding.

    Discs are walked in disc-number order. For each disc, classify its
    numbers (clean / renumber / broken) and record a per-track "final
    number" -- the number that track should end up with. A disc is
    renumbered only when its numbers form a contiguous run that starts
    exactly one past the previous disc's highest number (the fingerprint
    of numbering that ran on across discs instead of restarting at 1);
    any other non-1..N sequence is a gap and blocks the album. Then take
    the pad width from those final numbers and emit targets:

      - pad_targets (Tier 1): every bare number whose width is wrong,
        padded to the final width. Recorded even for a blocked album.
      - tag_targets (Tier 3): the renumbered value for a continued disc,
        and the bare padded numerator for an "N/total" value ("5/12"),
        whose "/total" is dropped without blocking the album.
    """
    total = len(tracks)
    present = [t for t in tracks if (t.tracknumber_raw or '').strip()]

    # A "N/total" TRACKNUMBER ("5/12") reads as track N; the "/total" is
    # dropped as a Tier 2/3 fix, the same as a "1/2" DISCNUMBER -- it does
    # not block. Any other non-numeric value ("3.0", "A5") is still a block,
    # caught here with the unchanged message.
    slash_paths = set()
    slash_forms = set()
    other_bad = []
    for track in present:
        raw = track.tracknumber_raw.strip()
        if raw.isdigit():
            continue
        if '/' in raw and parse_track_number(raw) is not None:
            slash_paths.add(track.full_path)
            slash_forms.add(raw)
        else:
            other_bad.append(track)
    if slash_forms:
        reasons.append(
            f"TRACKNUMBER carries a '/total' suffix ({', '.join(sorted(slash_forms))}); "
            f"the '/total' will be dropped"
        )
    if other_bad:
        seen = sorted({t.tracknumber_raw.strip() for t in other_bad})
        reasons.append(
            f"TRACKNUMBER is not a bare number on {len(other_bad)} track(s): {', '.join(seen)}"
        )
        plan.blocked = True

    if multi_disc:
        groups = sorted(by_folder.items(), key=lambda kv: disc_like.get(kv[0], 0))
    else:
        groups = [(None, list(tracks))]

    final_number = {}      # full_path -> int (what the track should become)
    renumber_paths = set()
    prev_max = 0           # highest final track number on the previous disc

    for key, group in groups:
        label = f"disc folder '{key}'" if key else "album"
        numbers = [parse_track_number(t.tracknumber_raw) for t in group]

        if all(n is None for n in numbers):
            reasons.append(f"{label}: no track carries a TRACKNUMBER tag")
            plan.blocked = True
            continue

        # Record raw numbers up front so Tier 1 padding still applies even
        # if this disc turns out to be broken.
        for track, number in zip(group, numbers):
            if number is not None:
                final_number[track.full_path] = number

        if any(n is None for n in numbers):
            unparseable = sum(1 for n in numbers if n is None)
            reasons.append(
                f"{label}: TRACKNUMBER missing or unparseable on {unparseable} of "
                f"{len(group)} track(s)"
            )
            plan.blocked = True
            prev_max = max(numbers, key=lambda n: n or 0) or prev_max
            continue

        ordered = sorted(numbers)
        if len(set(ordered)) != len(ordered):
            duplicates = sorted({n for n in ordered if ordered.count(n) > 1})
            reasons.append(f"{label}: duplicate TRACKNUMBER(s): {duplicates}")
            plan.blocked = True
            prev_max = ordered[-1]
            continue

        if ordered == list(range(1, len(ordered) + 1)):
            prev_max = ordered[-1]
            continue

        contiguous_run = ordered[-1] - ordered[0] + 1 == len(ordered)
        continues_previous = multi_disc and contiguous_run and ordered[0] == prev_max + 1
        if continues_previous:
            offset = ordered[0] - 1
            reasons.append(
                f"{label}: TRACKNUMBER is {ordered[0]}..{ordered[-1]}, continuing "
                f"across discs instead of restarting at 1"
            )
            for track, number in zip(group, numbers):
                final_number[track.full_path] = number - offset
                renumber_paths.add(track.full_path)
            prev_max = ordered[-1] - offset
        else:
            reasons.append(
                f"{label}: TRACKNUMBER sequence is not 1..{len(ordered)}: {ordered}"
            )
            plan.blocked = True
            prev_max = ordered[-1]

    if not final_number:
        return

    pad = track_pad_width(final_number.values())

    for path in renumber_paths:
        _tag_target(plan, path, 'tracknumber', str(final_number[path]).zfill(pad))

    # Drop the "/total" from a "N/total" value: write the bare numerator,
    # zero-padded, as a Tier 2/3 tag target. Skip any path the cross-disc
    # renumber branch already handled above.
    for path in slash_paths - renumber_paths:
        if path in final_number:
            _tag_target(plan, path, 'tracknumber', str(final_number[path]).zfill(pad))

    bad_pad = [
        track for track in present
        if track.full_path in final_number
        and track.full_path not in renumber_paths
        and track.full_path not in slash_paths
        and len(track.tracknumber_raw.strip()) != pad
    ]
    if bad_pad:
        reasons.append(
            f"{_UNPADDED_REASON_PREFIX}{pad} digit(s) on {len(bad_pad)} of {total} track(s)"
        )
        for track in bad_pad:
            plan.pad_targets[track.full_path] = str(final_number[track.full_path]).zfill(pad)

################################################################################
### Apply (the only filesystem-touching part of this module)
################################################################################

def apply_disc_folder_renames(album_path: str, plan: DiscTrackPlan) -> list[str]:
    """
    Rename disc folders to canonical "Disc N" (two-phase, so a "Disc 01"
    <-> "Disc 1" swap, or a shift such as 14 -> 13 and 15 -> 14, works).
    Opens no audio file. The renames are plan.folder_renames_to_apply():
    the renumbering when the album is not blocked and has one, else
    plan.disc_folder_renames. When the album is not blocked, call
    apply_subfolder_deletions first, so a folder that is about to be
    deleted does not occupy a target name.

    Safe even on a blocked album: plan.disc_folder_renames only ever holds
    a folder whose target name is unambiguous -- padding fixed, or a
    trailing subtitle/date-range/annotation removed. A folder whose
    trailing text might itself be another disc number ("Disc 1 - 2",
    "Disc 1 Disc 2") is routed to plan.manual_subfolders instead and never
    appears here, so this never depends on resolving whatever else is
    blocking the album (a duplicate disc number, a DISCNUMBER that
    doesn't match its folder, a lone disc folder). The renumbering is not
    safe on a blocked album (the DISCNUMBER tags are not rewritten), so it
    is not applied there.

    Args:
        album_path: The album folder.
        plan: The album's DiscTrackPlan.

    Returns:
        Error message strings (empty on full success).
    """
    return _apply_disc_folder_renames(album_path, plan.folder_renames_to_apply())


def apply_subfolder_deletions(album_path: str, plan: DiscTrackPlan) -> list[str]:
    """
    Delete the subfolders in plan.subfolder_deletions: non-disc subfolders
    and disc folders that hold no audio (already confirmed to hold no file
    to keep; a disc folder may still hold .cue and .log files, which are
    logged at WARNING before the folder goes). Not called for a blocked
    album. Call it before apply_disc_folder_renames.

    Args:
        album_path: The album folder.
        plan: The album's DiscTrackPlan.

    Returns:
        Error message strings (empty on full success).
    """
    errors = []
    for name in plan.subfolder_deletions:
        target = os.path.join(album_path, name)
        deleted_files = []
        for _dirpath, dirnames, filenames in os.walk(target):
            prune_excluded_dirs(dirnames)
            deleted_files.extend(filenames)
        deleted_files.sort()
        if deleted_files:
            logger.warning(f"{target}: deleting folder with files: {', '.join(deleted_files)}")
        try:
            shutil.rmtree(target)
        except OSError as e:
            errors.append(f"{target}: failed to delete ({e})")
    return errors


def stage_disc_number(audio: AudioFile, target: Optional[str]) -> bool:
    """
    Force an open file's DiscNumber tag to `target` in place, or strip it
    when `target` is None. Does not save.

    Args:
        audio: An open FLAC or MP3.
        target: Zero-padded disc number to write, or None to remove the tag.

    Returns:
        True if the tag was changed.
    """
    current = get_tag(audio, 'DiscNumber')
    if target is None:
        if current is None:
            return False
        for key in [k for k in audio.tags.keys() if k.lower() == 'discnumber']:
            del audio.tags[key]
        return True
    if current == target:
        return False
    audio['DiscNumber'] = target
    return True


def stage_track_number(audio: AudioFile, target: Optional[str]) -> bool:
    """
    Force an open file's TrackNumber tag to `target` in place. Does not save.

    Args:
        audio: An open FLAC or MP3.
        target: Zero-padded track number to write, or None to leave the tag
            untouched (track number missing or unparseable).

    Returns:
        True if the tag was changed.
    """
    if target is None:
        return False
    current = get_tag(audio, 'TrackNumber', 'tracknumber')
    if current == target:
        return False
    audio['TrackNumber'] = target
    return True


def renumbered_track_file_name(name: str, number: str) -> Optional[str]:
    """
    Give a track file name a new leading number ("07 - Title.flac" with
    "007" gives "007 - Title.flac"). Only the digits before the first " - "
    are changed.

    Args:
        name: The track file's own name (no folder).
        number: The number the name should start with.

    Returns:
        The new name, or None when the name is not "<digits> - ...".
    """
    match = _TRACK_FILE_RE.match(name)
    if not match:
        return None
    return f"{number}{match.group(2)}"


def rename_track_file(path: str, padded_number: str) -> Optional[str]:
    """
    Rename a track file so its leading number matches the padded
    TrackNumber tag ("07 - Title.flac" -> "007 - Title.flac"). Only the
    digits before the first " - " are changed; a file whose name is not
    "<digits> - ..." is left alone.

    Args:
        path: Current path to the track file.
        padded_number: Zero-padded track number to use as the prefix.

    Returns:
        An error message, or None on success / nothing to do.
    """
    directory, name = os.path.split(path)
    new_name = renumbered_track_file_name(name, padded_number)
    if new_name is None:
        return None
    if filenames_match(name, new_name):
        return None
    dest = os.path.join(directory, new_name)
    # real_path: the new name can be NFC text while the mount lists an
    # existing entry as NFD, so test every form before os.rename.
    if real_path(dest) is not None:
        return f"cannot rename track file, target already exists: {dest}"
    try:
        os.rename(path, dest)
    except OSError as e:
        return f"{path} -> {dest}: {e}"
    return None


def _apply_disc_folder_renames(album_path: str, renames: list[tuple[str, str]]) -> list[str]:
    """
    Two-phase rename of disc folders that share album_path as their parent,
    via temporary names, so "Disc 01" -> "Disc 1" and "Disc 02" -> "Disc 2"
    can swap past each other. Mirrors standardize._apply_renames_in_parent.

    Args:
        album_path: The album folder.
        renames: (old_name, new_name) per disc folder.

    Returns:
        Error message strings (empty on full success).
    """
    renames = [(old, new) for old, new in renames if old != new]
    if not renames:
        return []

    targets = [new for _old, new in renames]
    if len(targets) != len(set(targets)):
        return [f"{album_path}: multiple disc folders map to the same name"]

    moving = {old for old, _new in renames}
    for old, new in renames:
        dest = os.path.join(album_path, new)
        existing_dest = real_path(dest)
        if existing_dest is None or new in moving:
            continue
        # On a case-insensitive share, dest can "exist" only because it
        # resolves back to this row's own source (e.g. "DIsc 1" -> "Disc
        # 1") -- that's a case-only rename, not a real collision.
        src = real_path(os.path.join(album_path, old)) or os.path.join(album_path, old)
        if same_fs_object(src, existing_dest):
            continue
        return [f"{album_path}: disc rename target already exists: {dest}"]

    errors = []
    staged = []
    for old, new in renames:
        src = real_path(os.path.join(album_path, old)) or os.path.join(album_path, old)
        if not os.path.isdir(src):
            errors.append(f"missing disc folder: {src}")
            continue
        temp = os.path.join(album_path, f".disc_track_{uuid.uuid4().hex}")
        try:
            os.rename(src, temp)
            staged.append((temp, old, new))
        except OSError as e:
            errors.append(f"{src}: {e}")

    for temp, old, new in staged:
        dest = os.path.join(album_path, new)
        try:
            os.rename(temp, dest)
        except OSError as e:
            try:
                os.rename(temp, os.path.join(album_path, old))
            except OSError:
                pass
            errors.append(f"{old} -> {new}: {e}")

    return errors
