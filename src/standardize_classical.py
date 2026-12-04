################################################################################
### standardize_classical.py
### Copyright (c) 2026, Joshua J Hamilton
### Classical-library standardize: normalizes disc folders to "Disc N" and
### album folders to "[YYYY] Album (performance information)" from FLAC
### tags. Every report row is one album (path is always the album folder);
### disc/track and CUE/LOG problems that can't be auto-fixed are folded
### into that album's flag_reason instead of their own rows.
################################################################################

################################################################################
### Import packages
################################################################################

import argparse
import logging
import os
from collections import Counter
from typing import Any, NamedTuple, Optional, Sequence


from cue_log import apply_cue_log, plan_cue_log
# NFCFLAC is a mutagen FLAC that writes every tag value as NFC; the name FLAC
# is kept so the rest of this module and its tests read as before.
from audio_backend import AudioFile, NFCFLAC as FLAC
from disc_track import (
    DiscTrackPlan,
    DiscTrackResult,
    analyze_disc_track,
    apply_disc_folder_renames,
    apply_subfolder_deletions,
    build_disc_track_input,
    rename_track_file,
    renumbered_track_file_name,
    stage_disc_number,
    stage_track_number,
)
from retag import RetagGroup, RetagKind
import retag
from schema import get_schema, resolve_library_format
from standardize import (
    SHARED_FIELDNAMES,
    read_report_file_list,
    report_path,
    resolve_album_list,
    write_report_csv,
)
from tag_normalize import (
    collapse_multivalue_tags,
    normalize_name_list_field,
    stage_normalized_field,
    trim_tags,
)
from utils import (
    ALBUM_MILESTONE_INTERVAL,
    MAX_TRACK_NAME_BYTES,
    album_subfolder_keepmap,
    earliest_year,
    filenames_match,
    get_tag,
    has_untrimmed_whitespace,
    map_albums,
    prune_excluded_dirs,
    rename_within,
    shortened_track_file_name,
    sanitize_path_component,
)

logger = logging.getLogger(__name__)

################################################################################
### Constants
################################################################################

CLASSICAL_EXTRA_FIELDNAMES = [
    'year', 'album', 'orchestra', 'conductor', 'soloist',
    'new_year', 'new_album', 'new_orchestra', 'new_conductor', 'new_soloist',
    'new_performance_info',
]

CLASSICAL_FIELDNAMES = SHARED_FIELDNAMES + CLASSICAL_EXTRA_FIELDNAMES

# The classical library is lossless only (config/library-schema.yml): FLAC
# files, and the lossless list of files that keep a subfolder.
CLASSICAL_FORMAT = resolve_library_format('classical', None)

# Minimum columns that identify a --file-list CSV as the main report
# (as opposed to one of the bulk-retag companion CSVs).
REPORT_REQUIRED_COLS = {'path', 'type', 'status'}

# Every classical tag except DISCNUMBER/TRACKNUMBER -- disc_track.py
# already checks those two for whitespace on its own.
_CLASSICAL_SCHEMA = get_schema('classical')
CLASSICAL_TRIM_KEYS = [
    key for key in _CLASSICAL_SCHEMA.allowed_tags
    if key.lower() not in ('discnumber', 'tracknumber')
]

# What a live standardize pass produces besides its on-disk changes:
#   errors      - messages from failed tag writes / renames
#   review_rows - the rows a --dry-run over the same albums would still
#                 flag (nothing the live run managed to fix)
#   uniques     - unique Album/Orchestra/Conductor/Soloist sets for the
#                 companion CSVs written next to the review report
class LiveResult(NamedTuple):
    """What a live standardize pass returns; see the comment above."""
    errors: list[str]
    review_rows: list[dict[str, str]]
    uniques: dict[str, set[str]]

################################################################################
### Tag helpers
################################################################################

def _read_naming_tags(audio: AudioFile) -> dict[str, Optional[str]]:
    """
    Read the tags analyze_one_album, CUE/LOG naming, and bulk retagging
    need from one FLAC.

    Args:
        audio: An open FLAC.

    Returns:
        Keys year, album, orchestra, conductor, soloists, composer,
        arranger, genre.
    """
    return {
        'year': get_tag(audio, 'Year Recorded'),
        'album': get_tag(audio, 'Album', 'album'),
        'orchestra': get_tag(audio, 'Orchestra', 'orchestra'),
        'conductor': get_tag(audio, 'Conductor', 'conductor'),
        'soloists': get_tag(audio, 'Soloists'),
        'composer': get_tag(audio, 'Composer', 'composer'),
        'arranger': get_tag(audio, 'Arranger', 'arranger'),
        'genre': get_tag(audio, 'Genre', 'genre'),
    }


def collect_track_tags(album_path: str) -> list[dict[str, Optional[str]]]:
    """
    Collect tag dicts for every FLAC under album_path (including disc children).

    Args:
        album_path: The album folder.

    Returns:
        Dicts with keys year, album, orchestra, conductor, soloists.
    """
    tracks = []
    for dirpath, dirnames, filenames in os.walk(album_path):
        prune_excluded_dirs(dirnames)
        for name in sorted(filenames):
            if not name.lower().endswith('.flac'):
                continue
            path = os.path.join(dirpath, name)
            try:
                audio = FLAC(path)
            except Exception:
                continue
            tracks.append(_read_naming_tags(audio))
    return tracks


def collect_track_tags_and_disc_records(
    album_path: str,
) -> tuple[list[dict[str, Optional[str]]], list[dict[str, Any]]]:
    """
    One read-only walk of album_path returning both:
      - track_tags: the dicts collect_track_tags returns
      - disc_records: per-track dicts (full_path, disc_folder, discnumber,
        tracknumber, file_basename) for disc_track.build_disc_track_input

    Args:
        album_path: The album folder.

    Returns:
        (track_tags, disc_records).
    """
    track_tags = []
    disc_records = []
    for dirpath, dirnames, filenames in os.walk(album_path):
        prune_excluded_dirs(dirnames)
        rel = os.path.relpath(dirpath, album_path)
        disc_folder = None if rel == os.curdir else rel.split(os.sep)[0]
        for name in sorted(filenames):
            if not name.lower().endswith('.flac'):
                continue
            path = os.path.join(dirpath, name)
            try:
                audio = FLAC(path)
            except Exception:
                continue
            track_tags.append(_read_naming_tags(audio))
            disc_records.append({
                'full_path': path,
                'disc_folder': disc_folder,
                'discnumber': get_tag(audio, 'DiscNumber') or '',
                'tracknumber': get_tag(audio, 'TrackNumber', 'tracknumber') or '',
                'file_basename': name,
                'title': get_tag(audio, 'Title') or '',
            })
    return track_tags, disc_records

################################################################################
### Name formatting (Soloists / Conductor / performance info)
################################################################################

def most_common_or_tie(values: Sequence[Optional[str]]) -> tuple[Optional[str], bool]:
    """
    Return (chosen, tied) for non-empty values.
    tied is True if the top two counts are equal.

    Args:
        values: Observed values; empty ones are ignored.

    Returns:
        (chosen, tied); chosen is None when there are no values.
    """
    cleaned = [v for v in values if v]
    if not cleaned:
        return None, False
    counts = Counter(cleaned)
    ranked = counts.most_common()
    if len(ranked) >= 2 and ranked[0][1] == ranked[1][1]:
        return ranked[0][0], True
    return ranked[0][0], False


def resolve_album_title(
    track_tags: Sequence[dict[str, Optional[str]]],
) -> tuple[Optional[str], Optional[str]]:
    """
    Resolve an album's Album tag to a single title.

    Args:
        track_tags: One tag dict per track.

    Returns:
        (title, reason). title is the most common non-empty Album value;
        it is None when the tag cannot be resolved, and reason then says
        why ("missing Album", "conflicting Album titles across tracks",
        or "tie for most common Album").
    """
    albums = [t.get('album') for t in track_tags]
    album_chosen, album_tie = most_common_or_tie(albums)
    distinct = {a for a in albums if a}
    if not album_chosen:
        return None, "missing Album"
    if len(distinct) > 1:
        return None, "conflicting Album titles across tracks"
    if album_tie:
        return None, "tie for most common Album"
    return album_chosen, None


def join_observed(values: Sequence[Optional[str]]) -> str:
    """
    Pipe-join unique non-empty observed values (sorted).

    Args:
        values: Observed values.

    Returns:
        The unique non-empty values, sorted and joined with '|'.
    """
    unique = sorted({v for v in values if v})
    return '|'.join(unique)


def flip_to_first_last(name: str) -> str:
    """
    Convert 'Last, First' to 'First Last' when there is a single comma.

    Args:
        name: A personal name.

    Returns:
        The name in 'First Last' form, or unchanged.
    """
    name = name.strip()
    if name.count(',') == 1:
        last, first = [p.strip() for p in name.split(',', 1)]
        if last and first:
            return f"{first} {last}"
    return name


def last_name_key(display_name: str) -> str:
    """
    Sort key: last whitespace token, case-insensitive.

    Args:
        display_name: A name in 'First Last' form.

    Returns:
        The casefolded last word.
    """
    parts = display_name.strip().split()
    if not parts:
        return ''
    return parts[-1].casefold()


def format_soloists(soloists_raw: Optional[str]) -> Optional[str]:
    """
    Format a Soloists field:
    - Split on ';'
    - Flip Last, First -> First Last
    - Sort alphabetically by last name
    - Join: A | A and B | A, B, and C

    Args:
        soloists_raw: The raw Soloists tag value.

    Returns:
        The formatted names, or None if there are none.
    """
    if not soloists_raw:
        return None
    people = []
    for part in soloists_raw.split(';'):
        part = part.strip()
        if not part:
            continue
        people.append(flip_to_first_last(part))
    if not people:
        return None
    people = sorted(set(people), key=last_name_key)
    if len(people) == 1:
        return people[0]
    if len(people) == 2:
        return f"{people[0]} and {people[1]}"
    return f"{', '.join(people[:-1])}, and {people[-1]}"


def format_conductor(conductor_raw: Optional[str]) -> Optional[str]:
    """
    Format Conductor as First Last when stored as Last, First.

    Args:
        conductor_raw: The raw Conductor tag value.

    Returns:
        The formatted name, or None if there is none.
    """
    if not conductor_raw:
        return None
    return flip_to_first_last(conductor_raw)


def build_performance_info(
    orchestra: Optional[str], conductor: Optional[str], soloist: Optional[str]
) -> tuple[Optional[str], Optional[str]]:
    """
    Build parenthetical performance info, or (None, flag_reason).

    Args:
        orchestra: Formatted orchestra.
        conductor: Formatted conductor.
        soloist: Formatted soloists.

    Returns:
        (performance_info_without_parens or None, flag_reason or None)
    """
    has_o = bool(orchestra)
    has_c = bool(conductor)
    has_s = bool(soloist)

    if has_o and not has_c and not has_s:
        return orchestra, None
    if has_o and has_c and not has_s:
        return f"{orchestra} with {conductor}", None
    if has_o and not has_c and has_s:
        return f"{orchestra} with {soloist}", None
    if not has_o and not has_c and has_s:
        return soloist, None
    if has_o and has_c and has_s:
        return f"{orchestra} with {conductor} and {soloist}", None
    if not has_o and has_c and has_s:
        return f"{conductor} with {soloist}", None

    if not has_o and not has_c and not has_s:
        return None, "no Orchestra/Conductor/Soloists tags"
    if not has_o and has_c and not has_s:
        return None, "Conductor only without Orchestra"
    return None, "unsupported Orchestra/Conductor/Soloists combination"

CLASSICAL_RETAG_KINDS = (
    RetagKind(
        key='album', original_col='original_album', new_col='new_album',
        groups=(RetagGroup('album', ('Album', 'album'), 'Album'),),
    ),
    RetagKind(
        key='orchestra', original_col='original_orchestra', new_col='new_orchestra',
        groups=(RetagGroup('orchestra', ('Orchestra', 'orchestra'), 'Orchestra'),),
    ),
    RetagKind(
        key='conductor', original_col='original_conductor', new_col='new_conductor',
        groups=(RetagGroup('conductor', ('Conductor', 'conductor'), 'Conductor'),),
    ),
    RetagKind(
        key='soloist', original_col='original_soloist', new_col='new_soloist',
        groups=(RetagGroup('soloists', ('Soloists',), 'Soloists', split_semicolon=True),),
        normalize=normalize_name_list_field,
    ),
    RetagKind(
        key='composer', original_col='original_composer', new_col='new_composer',
        groups=(RetagGroup('composer', ('Composer', 'composer'), 'Composer', split_semicolon=True),),
        normalize=normalize_name_list_field,
    ),
    RetagKind(
        key='arranger', original_col='original_arranger', new_col='new_arranger',
        groups=(RetagGroup('arranger', ('Arranger', 'arranger'), 'Arranger'),),
    ),
    RetagKind(
        key='genre', original_col='original_genre', new_col='new_genre',
        groups=(RetagGroup('genre', ('Genre', 'genre'), 'Genre'),),
    ),
)

################################################################################
### Album analysis (dry-run and the final post-fix row)
################################################################################

def _disc_labels_for(
    album_path: str, disc_result: DiscTrackResult, plan: DiscTrackPlan
) -> dict[str, str]:
    """
    {current_disc_subfolder: label} for cue_log.plan_cue_log: the
    post-rename "Disc N" name normally, or the current name when the
    album is disc/track-blocked (a pending rename might not be safe/known).

    Args:
        album_path: The album folder.
        disc_result: The album's disc/track analysis.
        plan: disc_result's plan.

    Returns:
        {current disc subfolder name: label}.
    """
    if not plan.blocked:
        return disc_result.disc_labels
    rename_map = dict(plan.disc_folder_renames)
    return {name: rename_map.get(name, name) for name in disc_result.disc_labels}


def analyze_one_album(
    album_path: str,
    track_tags: Optional[list[dict[str, Optional[str]]]] = None,
    disc_records: Optional[list[dict[str, Any]]] = None,
) -> dict[str, str]:
    """
    Analyze an album folder and return its one report row.

    Disc/track and CUE/LOG problems are folded into flag_reason instead of
    their own rows -- an unambiguous disc-folder or CUE/LOG rename is
    silently handled by live mode and never appears here; a blocked
    disc/track state or an unresolvable CUE/LOG naming shows up as extra
    flag_reason text on this one row.

    Leading/trailing whitespace (utils.has_untrimmed_whitespace) on any
    track's Album, Orchestra, Conductor, or Soloists value is its own flag
    reason -- an album with one is 'flagged', never 'planned', so a stray
    space in a tag can't reach apply_one_album and get written into a real
    folder name.

    Args:
        album_path: Path to the album directory.
        track_tags: Optional preloaded tag dicts (for tests).
        disc_records: Optional preloaded disc/track records
            (for tests); required alongside track_tags to skip the walk.

    Returns:
        Report row for this album (planned, flagged, or skipped).
    """
    if track_tags is None or disc_records is None:
        track_tags, disc_records = collect_track_tags_and_disc_records(album_path)

    years = [t.get('year') for t in track_tags]
    albums = [t.get('album') for t in track_tags]
    orchestras = [t.get('orchestra') for t in track_tags]
    conductors = [t.get('conductor') for t in track_tags]
    soloists_list = [t.get('soloists') for t in track_tags]

    year_chosen = earliest_year(years)
    album_chosen, _ = most_common_or_tie(albums)
    orchestra_chosen, orch_tie = most_common_or_tie(orchestras)
    conductor_raw, cond_tie = most_common_or_tie(conductors)
    soloists_raw, solo_tie = most_common_or_tie(soloists_list)

    album_title, album_flag = resolve_album_title(track_tags)
    flag_reasons = []

    if not track_tags:
        flag_reasons.append("no readable FLAC tags")
    if not year_chosen:
        flag_reasons.append("missing Year Recorded")
    if album_flag:
        flag_reasons.append(album_flag)
    if orch_tie:
        flag_reasons.append("tie for most common Orchestra")
    if cond_tie:
        flag_reasons.append("tie for most common Conductor")
    if solo_tie:
        flag_reasons.append("tie for most common Soloists")

    for label, values in (
        ('Album', albums), ('Orchestra', orchestras),
        ('Conductor', conductors), ('Soloists', soloists_list),
    ):
        bad = sum(1 for value in values if has_untrimmed_whitespace(value))
        if bad:
            flag_reasons.append(
                f"{label} has leading/trailing whitespace on {bad} of {len(track_tags)} track(s)"
            )

    conductor_chosen = format_conductor(conductor_raw)
    soloist_chosen = format_soloists(soloists_raw) if soloists_raw else None
    perf, perf_flag = build_performance_info(orchestra_chosen, conductor_chosen, soloist_chosen)
    if perf_flag:
        flag_reasons.append(perf_flag)

    disc_result = analyze_disc_track(build_disc_track_input(
        album_path, disc_records, album_subfolder_keepmap(album_path, CLASSICAL_FORMAT),
    ))
    if disc_result.flag_reasons:
        flag_reasons.extend(disc_result.flag_reasons)

    cue_result = plan_cue_log(
        album_path, album_title,
        _disc_labels_for(album_path, disc_result, disc_result.plan),
        unresolved_reason=album_flag or "Album tag cannot be resolved",
    )
    if cue_result.flag_reasons:
        flag_reasons.extend(cue_result.flag_reasons)

    row = {
        'path': album_path,
        'type': 'album',
        'status': '',
        'flag_reason': '',
        'new_path': '',
        'year': join_observed(years),
        'album': join_observed(albums),
        'orchestra': join_observed(orchestras),
        'conductor': join_observed(conductors),
        'soloist': join_observed(soloists_list),
        'new_year': year_chosen or '',
        'new_album': album_chosen or '',
        'new_orchestra': orchestra_chosen or '',
        'new_conductor': conductor_chosen or '',
        'new_soloist': soloist_chosen or '',
        'new_performance_info': perf or '',
    }

    if flag_reasons:
        row['status'] = 'flagged'
        row['flag_reason'] = '; '.join(flag_reasons)
        return row

    new_basename = (
        f"[{sanitize_path_component(year_chosen)}] "
        f"{sanitize_path_component(album_chosen)} "
        f"({sanitize_path_component(perf)})"
    )
    parent = os.path.dirname(album_path)
    original_basename = os.path.basename(album_path)

    if filenames_match(original_basename, new_basename):
        row['status'] = 'skipped'
        return row

    row['status'] = 'planned'
    row['new_path'] = os.path.join(parent, new_basename)
    return row

################################################################################
### Live per-album processing
################################################################################

def _open_and_read_album(album_path: str) -> tuple[
    list[dict[str, Optional[str]]], list[dict[str, Any]], list[tuple[str, FLAC]], list[str]
]:
    """One walk of album_path: open every FLAC, read its naming tags and
    disc/track fields, and keep the open handle for staging.

    Args:
        album_path: The album folder.

    Returns:
        (track_tags, disc_records, opened, errors). opened is a list of
        (path, audio) for files that opened successfully.
    """
    opened = []
    track_tags = []
    disc_records = []
    errors = []
    for dirpath, dirnames, filenames in os.walk(album_path):
        prune_excluded_dirs(dirnames)
        rel = os.path.relpath(dirpath, album_path)
        disc_folder = None if rel == os.curdir else rel.split(os.sep)[0]
        for name in sorted(filenames):
            if not name.lower().endswith('.flac'):
                continue
            path = os.path.join(dirpath, name)
            try:
                audio = FLAC(path)
            except Exception as e:
                errors.append(f"{path}: failed to open ({e})")
                continue
            track_tags.append(_read_naming_tags(audio))
            disc_records.append({
                'full_path': path,
                'disc_folder': disc_folder,
                'discnumber': get_tag(audio, 'DiscNumber') or '',
                'tracknumber': get_tag(audio, 'TrackNumber', 'tracknumber') or '',
                'file_basename': name,
                'title': get_tag(audio, 'Title') or '',
            })
            opened.append((path, audio))
    return track_tags, disc_records, opened, errors


def apply_one_album(
    album_path: str,
) -> tuple[list[str], list[dict[str, str]], list[dict[str, Optional[str]]]]:
    """
    Standardize one album with a single open per FLAC file, then compute
    and apply its final report row:

      1. open each FLAC once: collapse any tag holding more than one raw
         value into a single ';'-joined comment, normalize the Soloists
         and Composer tags, trim leading/trailing whitespace on every
         classical tag, and apply the DiscNumber/TrackNumber tiered plan
         (disc_track.py) -- rename each track file to match its final
         TrackNumber.
      2. rename CUE/LOG files to match the Album tag (cue_log.apply_cue_log).
      3. rename disc folders to "Disc N" and delete an empty non-disc
         subfolder -- skipped while the album is disc/track-blocked.
      4. re-derive the album's row from the now-current tags and rename
         the album folder if a rename is still due (never when flagged).

    Args:
        album_path: Path to the album directory.

    Returns:
        (errors, review_rows, track_tags)
            errors (list): Error messages (empty on full success).
            review_rows (list): [row] if this album is still 'flagged'
                after everything above, else [].
            track_tags (list): The album's final naming tags, for the
                caller's unique-value reduction.
    """
    track_tags, disc_records, opened, errors = _open_and_read_album(album_path)
    disc_result = analyze_disc_track(build_disc_track_input(
        album_path, disc_records, album_subfolder_keepmap(album_path, CLASSICAL_FORMAT),
    ))
    plan = disc_result.plan
    if plan.blocked and disc_result.flag_reasons:
        logger.warning(
            f"{album_path}: disc/track normalization limited to TRACKNUMBER "
            f"padding -- {'; '.join(disc_result.flag_reasons)}"
        )

    for path, audio in opened:
        changed = collapse_multivalue_tags(audio, CLASSICAL_TRIM_KEYS)
        if stage_normalized_field(audio, 'Soloists', normalize_name_list_field):
            changed = True
        if stage_normalized_field(audio, 'Composer', normalize_name_list_field):
            changed = True
        if trim_tags(audio, CLASSICAL_TRIM_KEYS):
            changed = True

        file_tags = {} if plan.blocked else dict(plan.tag_targets.get(path, {}))
        track_target = plan.pad_targets.get(path) or file_tags.get('tracknumber')

        if 'discnumber' in file_tags and stage_disc_number(audio, file_tags['discnumber']):
            changed = True
        if track_target and stage_track_number(audio, track_target):
            changed = True

        if changed:
            try:
                audio.save()
            except Exception as e:
                errors.append(f"{path}: failed to save ({e})")
                continue

        # The new name is built in one rename. Padding the number first could push
        # a name at the 255-byte limit over it, and cutting first would count the
        # old number, so a title too long for a file name is cut with the padded
        # number (the tag itself is not changed).
        file_name = os.path.basename(path)
        padded_name = (
            renumbered_track_file_name(file_name, track_target) if track_target is not None else None
        )
        title = get_tag(audio, 'Title')
        cut_name = shortened_track_file_name(padded_name or file_name, title) if title else None
        if cut_name:
            logger.info(f"Cut a track file name to {MAX_TRACK_NAME_BYTES} bytes: {path} -> {cut_name}")
            errors.extend(rename_within(os.path.dirname(path), file_name, cut_name, is_file=True))
        elif track_target is not None:
            rename_error = rename_track_file(path, track_target)
            if rename_error:
                errors.append(rename_error)

    title, title_reason = resolve_album_title(track_tags)
    cue_result = plan_cue_log(
        album_path, title, _disc_labels_for(album_path, disc_result, plan),
        unresolved_reason=title_reason or "Album tag cannot be resolved",
    )
    errors.extend(apply_cue_log(cue_result.renames))

    # Delete first: a disc folder with no audio must not occupy a name that
    # the renumbering renames need.
    if not plan.blocked:
        errors.extend(apply_subfolder_deletions(album_path, plan))
    if plan.folder_renames_to_apply():
        for old_name, dropped in plan.removed_disc_text:
            logger.warning(
                f"{album_path}: renamed disc folder '{old_name}', dropped text '{dropped}'"
            )
        errors.extend(apply_disc_folder_renames(album_path, plan))

    # Re-collect once more so the final row reflects every rename/tag edit
    # made above (track files, CUE/LOG, disc folders).
    final_tags, final_records = collect_track_tags_and_disc_records(album_path)
    row = analyze_one_album(album_path, track_tags=final_tags, disc_records=final_records)

    review_rows = []
    if row['status'] == 'planned':
        errors.extend(rename_within(
            os.path.dirname(album_path), os.path.basename(album_path),
            os.path.basename(row['new_path']), is_file=False,
        ))
    elif row['status'] == 'flagged':
        review_rows.append(row)

    return errors, review_rows, final_tags

################################################################################
### Dry-run / live orchestration
################################################################################

def _plan_one_album(
    album_path: str,
) -> tuple[dict[str, str], list[dict[str, Optional[str]]], int]:
    """Analyze one album for the dry-run plan. Never raises.

    Args:
        album_path: The album folder.

    Returns:
        (row, track_tags, cut_names) -- the caller reduces track_tags into
        the unique-value sets. cut_names is the number of track files whose
        name a live run will cut because the title is too long.
    """
    track_tags, disc_records = collect_track_tags_and_disc_records(album_path)
    row = analyze_one_album(album_path, track_tags=track_tags, disc_records=disc_records)
    cut_names = sum(
        1 for record in disc_records
        if record.get('title') and shortened_track_file_name(record['file_basename'], record['title'])
    )
    return row, track_tags, cut_names


def build_plan_from_dir(
    albums: Sequence[str], jobs: int = 1
) -> tuple[list[dict[str, str]], dict[str, set[str]]]:
    """
    Build the full dry-run plan for a list of album folders.

    Args:
        albums: Album folder paths.
        jobs: Worker threads.

    Returns:
        (rows, unique_tag_sets) where unique_tag_sets has one set per
        CLASSICAL_RETAG_KINDS entry (album/orchestra/conductor/soloist/
        composer/arranger/genre).
    """
    results = map_albums(
        albums, _plan_one_album, jobs=jobs, desc="Analyzing albums",
        milestone_every=ALBUM_MILESTONE_INTERVAL, milestone_logger=logger,
    )

    rows = []
    uniques = retag.empty_unique_sets(CLASSICAL_RETAG_KINDS)
    counts = {'planned': 0, 'skipped': 0, 'flagged': 0}
    cut_names = 0
    for row, track_tags, album_cut_names in results:
        rows.append(row)
        cut_names += album_cut_names
        for tags in track_tags:
            retag.add_track_to_uniques(tags, uniques, CLASSICAL_RETAG_KINDS)
        counts[row['status']] = counts.get(row['status'], 0) + 1
    logger.info(
        f"Analyzed {len(albums)} album(s): {counts['planned']} would need renaming, "
        f"{counts['skipped']} already correct, {counts['flagged']} flagged."
    )
    if cut_names:
        logger.info(
            f"{cut_names} track file name(s) have a title too long for a file name -- not "
            f"written to the report (a live run cuts them)."
        )
    return rows, uniques


def _standardize_albums(albums: Sequence[str], jobs: int = 1) -> LiveResult:
    """
    Run apply_one_album over a list of album paths, on a thread pool when
    jobs > 1.

    Args:
        albums: Album folder paths.
        jobs: Worker threads.

    Returns:
        The errors, the review rows every album still needs a human for
        (sorted for a stable file), and the unique tag-value sets.
    """
    results = map_albums(
        albums, apply_one_album, jobs=jobs, desc="Standardizing albums",
        milestone_every=ALBUM_MILESTONE_INTERVAL, milestone_logger=logger,
    )
    errors = []
    review_rows = []
    uniques = retag.empty_unique_sets(CLASSICAL_RETAG_KINDS)
    for album_errors, album_review_rows, track_tags in results:
        errors.extend(album_errors)
        review_rows.extend(album_review_rows)
        for tags in track_tags:
            retag.add_track_to_uniques(tags, uniques, CLASSICAL_RETAG_KINDS)
    review_rows.sort(key=lambda r: r['path'])
    return LiveResult(errors, review_rows, uniques)


def apply_plan_live(albums: Sequence[str], jobs: int = 1) -> LiveResult:
    """
    Live-standardize every album in albums.

    Args:
        albums: Album folder paths.
        jobs: Worker threads.

    Returns:
        The pass's errors, review rows, and unique tag-value sets.
    """
    return _standardize_albums(albums, jobs=jobs)

################################################################################
### Run
################################################################################

def run_dry_run(args: argparse.Namespace) -> None:
    """
    Write the dry-run report (standardize.csv) plus the bulk-retag companion
    CSVs to --output-dir (default: --dir). Changes nothing.

    Args:
        args: Parsed `standardize` arguments.
    """
    output_file = report_path(args, _CLASSICAL_SCHEMA)
    jobs = getattr(args, 'jobs', 1) or 1
    albums = resolve_album_list(args, CLASSICAL_FORMAT.audio_extension)
    rows, uniques = build_plan_from_dir(albums, jobs=jobs)
    write_report_csv(rows, CLASSICAL_FIELDNAMES, output_file)
    retag.write_unique_tag_lists(uniques, output_file, CLASSICAL_RETAG_KINDS)


def run_live(args: argparse.Namespace) -> None:
    """
    Standardize every resolved album, then report what's left flagged, in
    standardize.csv in --output-dir (default: --dir).

    Args:
        args: Parsed `standardize` arguments.
    """
    output_file = report_path(args, _CLASSICAL_SCHEMA)
    jobs = getattr(args, 'jobs', 1) or 1
    albums = resolve_album_list(args, CLASSICAL_FORMAT.audio_extension)
    result = apply_plan_live(albums, jobs=jobs)
    write_report_csv(result.review_rows, CLASSICAL_FIELDNAMES, output_file)
    retag.write_unique_tag_lists(result.uniques, output_file, CLASSICAL_RETAG_KINDS)
    logger.info(
        f"{len(result.review_rows)} item(s) need manual review -> "
        f"{os.path.abspath(output_file)}"
    )
    if result.errors:
        for message in result.errors:
            logger.error(f"Error: {message}")
        raise RuntimeError(f"{len(result.errors)} error(s) occurred.")


def run_apply(args: argparse.Namespace) -> None:
    """
    Apply a --file-list: either the main report (move/rename each
    'planned' album to its new_path) or a bulk-retag companion CSV
    (remap a tag's value across every FLAC under --dir, then re-run the
    live pipeline on every touched album, and write what still needs
    review to standardize.csv in --output-dir, default --dir).

    Args:
        args: Parsed `standardize` arguments.
    """
    file_list = args.file_list
    jobs = getattr(args, 'jobs', 1) or 1
    kind = retag.detect_file_list_kind(file_list, CLASSICAL_RETAG_KINDS, REPORT_REQUIRED_COLS)

    if kind == 'rename':
        rows = read_report_file_list(file_list, CLASSICAL_FIELDNAMES)
        errors = []
        for row in rows:
            if not row.get('new_path'):
                continue
            errors.extend(rename_within(
                os.path.dirname(row['path']), os.path.basename(row['path']),
                os.path.basename(row['new_path']), is_file=False,
            ))
        label = 'rename'
    else:
        if not args.dir:
            raise ValueError("Retag --file-list requires --dir.")
        output_file = report_path(args, _CLASSICAL_SCHEMA)
        mappings = retag.load_retag_mappings(file_list, CLASSICAL_RETAG_KINDS)
        if not mappings:
            logger.info("No retag mappings to apply (empty or unchanged new_* values).")
            return
        errors, touched_albums = retag.apply_retag_mappings(
            args.dir, mappings, CLASSICAL_RETAG_KINDS, CLASSICAL_FORMAT.audio_extension,
        )
        result = apply_plan_live(sorted(touched_albums), jobs=jobs)
        errors = list(errors) + list(result.errors)
        write_report_csv(result.review_rows, CLASSICAL_FIELDNAMES, output_file)
        retag.write_unique_tag_lists(result.uniques, output_file, CLASSICAL_RETAG_KINDS)
        logger.info(
            f"{len(result.review_rows)} item(s) need manual review -> "
            f"{os.path.abspath(output_file)}"
        )
        label = 'retag'

    if errors:
        for message in errors:
            logger.error(f"Error: {message}")
        raise RuntimeError(f"{len(errors)} {label} error(s) occurred.")
