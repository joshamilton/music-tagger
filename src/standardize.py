################################################################################
### standardize.py
### Copyright (c) 2026, Joshua J Hamilton
### Normalize disc folders to "Disc N" and album folders to
###   [YYYY] Album (performance information)
### from FLAC tags. Dry-run writes a CSV; --file-list applies planned rows.
################################################################################

################################################################################
### Import packages
################################################################################

import csv
import logging
import os
import re
import uuid
from collections import Counter, defaultdict, namedtuple

from mutagen.flac import FLAC
from tqdm import tqdm

from cue_log import plan_cue_log
from disc_track import (
    analyze_disc_track,
    apply_disc_folder_renames,
    apply_subfolder_deletions,
    build_disc_track_input,
)
from utils import (
    ALBUM_MILESTONE_INTERVAL,
    TRACK_MILESTONE_INTERVAL,
    album_folder_for_file,
    filenames_match,
    find_flac_files,
    get_tag,
    has_untrimmed_whitespace,
    load_album_list,
    map_albums,
    parse_disc_number,
    rename_within,
    same_fs_object,
    sanitize_path_component,
    walk_with_progress,
    write_album_list,
)

logger = logging.getLogger(__name__)

################################################################################
### Constants
################################################################################

AUDIO_EXTENSIONS = {'.flac', '.ape', '.wv', '.wav', '.iso', '.m4a'}
CUE_LOG_EXTENSIONS = {'.cue', '.log'}
YEAR_PATTERN = re.compile(r'\d{4}')
TRACK_FILE_PATTERN = re.compile(r'^(\d+)( - .*)$')

CSV_FIELDNAMES = [
    'path',
    'original_name',
    'new_name',
    'type',
    'status',
    'flag_reason',
    'years_observed',
    'albums_observed',
    'orchestras_observed',
    'conductors_observed',
    'soloists_observed',
    'year_chosen',
    'album_chosen',
    'orchestra_chosen',
    'conductor_chosen',
    'soloist_chosen',
    'performance_info',
]

EMPTY_OBSERVED = {
    'years_observed': '',
    'albums_observed': '',
    'orchestras_observed': '',
    'conductors_observed': '',
    'soloists_observed': '',
    'year_chosen': '',
    'album_chosen': '',
    'orchestra_chosen': '',
    'conductor_chosen': '',
    'soloist_chosen': '',
    'performance_info': '',
    'flag_reason': '',
}

# What a live standardize pass produces besides its on-disk changes:
#   errors      - messages from failed tag writes / renames
#   review_rows - the rows a --dry-run over the same albums would still flag
#                 (nothing the live run managed to fix), in write_rename_csv
#                 format so the file feeds straight back into --file-list
#   uniques     - unique Album/Orchestra/Conductor/Soloist sets for the
#                 companion CSVs written next to the review report
LiveResult = namedtuple('LiveResult', ['errors', 'review_rows', 'uniques'])

################################################################################
### Discovery helpers
################################################################################

def has_audio_files(directory):
    """Return True if directory directly contains at least one audio file."""
    try:
        for entry in os.listdir(directory):
            if os.path.splitext(entry)[1].lower() in AUDIO_EXTENSIONS:
                return True
    except OSError:
        return False
    return False


def has_flac_files(directory):
    """Return True if directory directly contains at least one .flac file."""
    try:
        for entry in os.listdir(directory):
            if entry.lower().endswith('.flac'):
                return True
    except OSError:
        return False
    return False


def find_disc_children(album_path):
    """
    Return list of (folder_name, disc_number) for disc-like children with audio.

    Args:
        album_path (str): Path to an album directory.

    Returns:
        list: Sorted by disc_number, then folder_name.
    """
    children = []
    try:
        entries = os.listdir(album_path)
    except OSError:
        return children

    for entry in entries:
        child_path = os.path.join(album_path, entry)
        if not os.path.isdir(child_path):
            continue
        disc_number = parse_disc_number(entry)
        if disc_number is None:
            continue
        if not has_audio_files(child_path):
            continue
        children.append((entry, disc_number))

    children.sort(key=lambda x: (x[1], x[0]))
    return children


def is_album_folder(directory, filenames=None, dirnames=None):
    """
    Album if it has FLACs directly or disc children with audio; never a
    disc folder.

    filenames / dirnames: when the caller already has the directory's own
    listing (from os.walk), pass it -- the direct-FLAC test then costs no
    I/O, and find_disc_children (which does listdirs) is only reached when
    there are no direct FLACs and a subfolder name looks disc-like.
    Passing neither keeps the old always-listdir behavior.
    """
    name = os.path.basename(directory.rstrip(os.sep))
    if parse_disc_number(name) is not None:
        return False

    if filenames is None:
        return has_flac_files(directory) or bool(find_disc_children(directory))

    if any(f.lower().endswith('.flac') for f in filenames):
        return True
    if dirnames and any(parse_disc_number(d) is not None for d in dirnames):
        return bool(find_disc_children(directory))
    return False


def find_album_folders(root_dir):
    """
    Walk root_dir and return album folder paths (with or without disc children).

    Deduplicated: a directory walk should never yield the same path twice,
    but a network share can (a bind mount, an alias, a listing glitch), and
    every downstream consumer -- the dry-run report, a live rename --
    assumes one row per unique album folder. A dirpath repeated in the walk
    would otherwise become a duplicate row and, in a live rename, a second
    attempt on an already-moved source ("missing source").
    """
    albums = []
    for dirpath, dirnames, filenames in walk_with_progress(
        root_dir, desc="Finding albums", unit="folder"
    ):
        if is_album_folder(dirpath, filenames, dirnames):
            albums.append(dirpath)
            if len(albums) % ALBUM_MILESTONE_INTERVAL == 0:
                logger.info(f"Found {len(albums)} album folders so far...")
            dirnames[:] = [d for d in dirnames if parse_disc_number(d) is None]
    return sorted(set(albums))


def find_album_folders_quiet(root_dir):
    """
    Same walk as find_album_folders, but with no progress bar or milestone
    logging of its own -- for a caller (standardize_popular.
    find_album_folders_under_paths) that calls this once per scoped path
    and reports progress itself, over that list of paths, rather than
    showing one tiny, spammy "Finding albums" bar per call.
    """
    albums = []
    for dirpath, dirnames, filenames in os.walk(root_dir):
        if is_album_folder(dirpath, filenames, dirnames):
            albums.append(dirpath)
            dirnames[:] = [d for d in dirnames if parse_disc_number(d) is None]
    return sorted(set(albums))


def find_album_folders_with_discs(root_dir):
    """Return album paths that have at least one disc-like child with audio."""
    return [
        path for path in find_album_folders(root_dir)
        if find_disc_children(path)
    ]


################################################################################
### Disc mapping
################################################################################

def disc_pad_width(album_path):
    """
    Zero-pad width for this album's disc numbers, i.e. the width used for
    its "Disc NN" folders: len(str(highest disc number)), minimum 1.

    Args:
        album_path (str): Path to an album directory.

    Returns:
        int: Number of digits to pad disc numbers to (1 when single-disc).
    """
    children = find_disc_children(album_path)
    if not children:
        return 1
    return len(str(max(number for _, number in children)))


def build_disc_mappings(album_path):
    """
    Build rename mappings for disc children of an album.

    Preserves each disc's existing number; pads to disc_pad_width().

    Returns:
        list: Dicts with path, original_name, new_name (basenames), type, needs_rename.
    """
    children = find_disc_children(album_path)
    if not children:
        return []

    digit_padding = disc_pad_width(album_path)

    mappings = []
    for original_basename, number in children:
        new_basename = f"Disc {str(number).zfill(digit_padding)}"
        mappings.append({
            'path': album_path,
            'original_name': original_basename,
            'new_name': new_basename,
            'type': 'disc',
            'needs_rename': original_basename != new_basename,
        })
    return mappings


def row_src(row):
    """Full path of the folder to rename."""
    return os.path.join(row['path'], row['original_name'])


def row_dest(row):
    """Full path of the rename destination."""
    return os.path.join(row['path'], row['new_name'])

################################################################################
### Tag helpers
################################################################################

def _read_naming_tags(audio):
    """
    Read the tags analyze_album and cue_log_plan_rows need from one FLAC.

    Returns:
        dict: keys year, album, orchestra, conductor, soloists.
    """
    return {
        'year': get_tag(audio, 'Year Recorded'),
        'album': get_tag(audio, 'Album', 'album'),
        'orchestra': get_tag(audio, 'Orchestra', 'orchestra'),
        'conductor': get_tag(audio, 'Conductor', 'conductor'),
        'soloists': get_tag(audio, 'Soloists'),
    }


def collect_track_tags(album_path):
    """
    Collect tag dicts for every FLAC under album_path (including disc children).

    Read-only; used by the dry-run plan. The live path uses
    _collect_and_normalize_album instead, which reads the same tags and
    normalizes Soloists/DiscNumber in the same open.

    Returns:
        list: Dicts with keys year, album, orchestra, conductor, soloists.
    """
    tracks = []
    for dirpath, _dirnames, filenames in os.walk(album_path):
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


def collect_track_tags_and_disc_records(album_path):
    """
    One read-only walk of album_path returning both:
      - track_tags: the dicts collect_track_tags returns
      - disc_records: per-track dicts (full_path, disc_folder, discnumber,
        tracknumber, file_basename) for disc_track.build_disc_track_input

    Used by build_plan_from_dir so the dry-run opens each FLAC once.
    """
    track_tags = []
    disc_records = []
    for dirpath, _dirnames, filenames in os.walk(album_path):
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
            })
    return track_tags, disc_records


def empty_unique_tag_sets():
    """Empty sets for unique Album / Orchestra / Conductor / Soloist values."""
    return {
        'albums': set(),
        'orchestras': set(),
        'conductors': set(),
        'soloists': set(),
    }


def add_track_tags_to_uniques(track_tags, uniques):
    """
    Add non-empty tag values from track_tags into unique sets.

    Soloists fields are split on ';' so each person is a separate entry.
    """
    for tags in track_tags:
        album = tags.get('album')
        if album:
            uniques['albums'].add(album)
        orchestra = tags.get('orchestra')
        if orchestra:
            uniques['orchestras'].add(orchestra)
        conductor = tags.get('conductor')
        if conductor:
            uniques['conductors'].add(conductor)
        soloists = tags.get('soloists')
        if not soloists:
            continue
        for part in soloists.split(';'):
            part = part.strip()
            if part:
                uniques['soloists'].add(part)


def write_unique_tag_lists(uniques, output_file):
    """
    Write sorted unique tag values as companion CSV files next to the dry-run CSV.

    For output-file plan.csv, writes plan_albums.csv, plan_orchestras.csv,
    plan_conductors.csv, and plan_soloists.csv with original_*/new_* columns
    (new_* left blank for review).
    """
    base, _ = os.path.splitext(output_file)
    for kind, original_col, new_col, values in (
        ('albums', 'original_album', 'new_album', uniques['albums']),
        ('orchestras', 'original_orchestra', 'new_orchestra', uniques['orchestras']),
        ('conductors', 'original_conductor', 'new_conductor', uniques['conductors']),
        ('soloists', 'original_soloist', 'new_soloist', uniques['soloists']),
    ):
        path = f"{base}_{kind}.csv"
        with open(path, 'w', newline='', encoding='utf-8-sig') as handle:
            writer = csv.writer(handle)
            writer.writerow([original_col, new_col])
            for value in sorted(values, key=lambda s: s.casefold()):
                writer.writerow([value, ''])
        logger.info(f"Wrote {len(values)} unique {kind} to {path}")


# Tag kinds for retag mapping CSVs: (map_key, original_col, new_col, flac_keys_to_read..., write_key)
RETAG_KINDS = (
    ('album', 'original_album', 'new_album', ('Album', 'album'), 'Album'),
    ('orchestra', 'original_orchestra', 'new_orchestra', ('Orchestra', 'orchestra'), 'Orchestra'),
    ('conductor', 'original_conductor', 'new_conductor', ('Conductor', 'conductor'), 'Conductor'),
    ('soloist', 'original_soloist', 'new_soloist', ('Soloists',), 'Soloists'),
)


def earliest_year(year_values):
    """Return the earliest 4-digit year string from a list of year tag values."""
    years = []
    for value in year_values:
        if not value:
            continue
        years.extend(YEAR_PATTERN.findall(value))
    if not years:
        return None
    return min(years)


def most_common_or_tie(values):
    """
    Return (chosen, tied) for non-empty values.
    tied is True if the top two counts are equal.
    """
    cleaned = [v for v in values if v]
    if not cleaned:
        return None, False
    counts = Counter(cleaned)
    ranked = counts.most_common()
    if len(ranked) >= 2 and ranked[0][1] == ranked[1][1]:
        return ranked[0][0], True
    return ranked[0][0], False


def resolve_album_title(track_tags):
    """
    Resolve an album's Album tag to a single title.

    Args:
        track_tags (list): Tag dicts from collect_track_tags.

    Returns:
        tuple: (title, reason). title is the most common non-empty Album
            value; it is None when the tag cannot be resolved, and reason
            then says why ("missing Album", "conflicting Album titles
            across tracks", or "tie for most common Album").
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


def join_observed(values):
    """Pipe-join unique non-empty observed values (sorted)."""
    unique = sorted({v for v in values if v})
    return '|'.join(unique)


def flip_to_first_last(name):
    """Convert 'Last, First' to 'First Last' when there is a single comma."""
    name = name.strip()
    if name.count(',') == 1:
        last, first = [p.strip() for p in name.split(',', 1)]
        if last and first:
            return f"{first} {last}"
    return name


def flip_to_last_first(name):
    """Convert 'First Last' to 'Last, First'; leave names already containing a comma as-is."""
    name = name.strip()
    if ',' in name:
        return name
    parts = name.split()
    if len(parts) < 2:
        return name
    return f"{parts[-1]}, {' '.join(parts[:-1])}"


def last_name_key(display_name):
    """Sort key: last whitespace token, case-insensitive."""
    parts = display_name.strip().split()
    if not parts:
        return ''
    return parts[-1].casefold()


def stored_last_name_key(display_name):
    """Sort key for a 'Last, First' formatted name: the text before the first comma."""
    display_name = display_name.strip()
    if ',' in display_name:
        return display_name.split(',', 1)[0].strip().casefold()
    return display_name.casefold()


def format_soloists(soloists_raw):
    """
    Format a Soloists field:
    - Split on ';'
    - Flip Last, First → First Last
    - Sort alphabetically by last name
    - Join: A | A and B | A, B, and C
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


def normalize_soloists_field(soloists_raw):
    """
    Normalize a raw Soloists tag value for storage:
    - Split on ';'
    - Flip each person to 'Last, First'
    - Drop exact duplicates (post-flip)
    - Sort alphabetically by last name
    - Rejoin with '; '
    """
    if not soloists_raw:
        return soloists_raw
    people = []
    seen = set()
    for part in soloists_raw.split(';'):
        part = part.strip()
        if not part:
            continue
        flipped = flip_to_last_first(part)
        if flipped not in seen:
            seen.add(flipped)
            people.append(flipped)
    if not people:
        return soloists_raw
    people.sort(key=stored_last_name_key)
    return '; '.join(people)


def format_conductor(conductor_raw):
    """Format Conductor as First Last when stored as Last, First."""
    if not conductor_raw:
        return None
    return flip_to_first_last(conductor_raw)


def build_performance_info(orchestra, conductor, soloist):
    """
    Build parenthetical performance info, or (None, flag_reason).

    Returns:
        tuple: (performance_info_without_parens or None, flag_reason or None)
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


def sanitize_component(text):
    """Replace path-unsafe characters in a folder name component (alias for utils.sanitize_path_component)."""
    return sanitize_path_component(text)


def empty_row(album_path, status, flag_reason='', **chosen):
    row = {
        'path': os.path.dirname(album_path),
        'original_name': os.path.basename(album_path),
        'new_name': '',
        'type': 'album',
        'status': status,
        **EMPTY_OBSERVED,
    }
    row['flag_reason'] = flag_reason
    row.update(chosen)
    return row


def analyze_album(album_path, track_tags=None):
    """
    Analyze an album folder and return an album plan row.

    Leading/trailing whitespace (utils.has_untrimmed_whitespace) on any
    track's Album, Orchestra, Conductor, or Soloists value is its own flag
    reason, checked alongside the existing missing/tie checks -- an album
    with one is 'flagged', never 'planned', so a stray space in a tag
    can't reach apply_plan_live and get written into a real folder name.

    Args:
        album_path (str): Path to the album directory.
        track_tags (list|None): Optional preloaded tag dicts (for tests).

    Returns:
        dict: CSV row for this album (planned, flagged, or skipped).
    """
    if track_tags is None:
        track_tags = collect_track_tags(album_path)

    years = [t.get('year') for t in track_tags]
    albums = [t.get('album') for t in track_tags]
    orchestras = [t.get('orchestra') for t in track_tags]
    conductors = [t.get('conductor') for t in track_tags]
    soloists_list = [t.get('soloists') for t in track_tags]

    observed = {
        'years_observed': join_observed(years),
        'albums_observed': join_observed(albums),
        'orchestras_observed': join_observed(orchestras),
        'conductors_observed': join_observed(conductors),
        'soloists_observed': join_observed(soloists_list),
    }

    year_chosen = earliest_year(years)
    album_chosen, _ = most_common_or_tie(albums)
    orchestra_chosen, orch_tie = most_common_or_tie(orchestras)
    conductor_raw, cond_tie = most_common_or_tie(conductors)
    soloists_raw, solo_tie = most_common_or_tie(soloists_list)

    _album_title, album_flag = resolve_album_title(track_tags)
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
    perf, perf_flag = build_performance_info(
        orchestra_chosen, conductor_chosen, soloist_chosen
    )
    if perf_flag:
        flag_reasons.append(perf_flag)

    parent = os.path.dirname(album_path)
    original_basename = os.path.basename(album_path)
    base = {
        'path': parent,
        'original_name': original_basename,
        'new_name': '',
        'type': 'album',
        **observed,
        'year_chosen': year_chosen or '',
        'album_chosen': album_chosen or '',
        'orchestra_chosen': orchestra_chosen or '',
        'conductor_chosen': conductor_chosen or '',
        'soloist_chosen': soloist_chosen or '',
        'performance_info': perf or '',
        'flag_reason': '',
    }

    if flag_reasons:
        base['status'] = 'flagged'
        base['flag_reason'] = '; '.join(flag_reasons)
        return base

    new_basename = (
        f"[{sanitize_component(year_chosen)}] "
        f"{sanitize_component(album_chosen)} "
        f"({sanitize_component(perf)})"
    )
    base['new_name'] = new_basename

    if filenames_match(original_basename, new_basename):
        base['status'] = 'skipped'
        return base

    base['status'] = 'planned'
    return base


def disc_plan_rows(album_path):
    """Return CSV rows for disc renames that are needed under album_path."""
    rows = []
    for mapping in build_disc_mappings(album_path):
        if not mapping['needs_rename']:
            continue
        row = {
            'path': mapping['path'],
            'original_name': mapping['original_name'],
            'new_name': mapping['new_name'],
            'type': 'disc',
            'status': 'planned',
            **EMPTY_OBSERVED,
        }
        rows.append(row)
    return rows


def _file_row(directory, original_name, new_name, status, flag_reason):
    """Build a type='file' plan row for a CUE/LOG rename."""
    row = {
        'path': directory,
        'original_name': original_name,
        'new_name': new_name,
        'type': 'file',
        'status': status,
        **EMPTY_OBSERVED,
    }
    row['flag_reason'] = flag_reason
    return row


def cue_log_plan_rows(album_path, track_tags=None, disc_labels=None):
    """
    Plan rows (type='file') for renaming an album's CUE/LOG files to match
    its Album tag. Thin adapter over cue_log.plan_cue_log.

    Target names:
      - a file in the album folder itself -> "<Album>.cue" / "<Album>.log"
      - a file inside a "Disc N" folder -> "<Album> - Disc N.cue" ...,
        where "Disc N" is that disc folder's canonical name (disc number
        zero-padded to disc_pad_width()).
    "<Album>" is the Album tag run through utils.sanitize_path_component.

    A folder holding more than one .cue (or more than one .log) is flagged
    and its CUE/LOG files are left untouched. If the Album tag cannot be
    resolved, every CUE/LOG under the album is flagged.

    Args:
        album_path (str): Path to the album directory.
        track_tags (list|None): Optional preloaded tag dicts (for tests).
        disc_labels (dict|None): {current_disc_subfolder: label} override.
            None (dry-run) computes canonical "Disc N" from
            disc_pad_width. standardize_album passes a map that uses each
            disc folder's current name when the album is blocked.

    Returns:
        list: CSV rows (planned, skipped, or flagged).
    """
    if track_tags is None:
        track_tags = collect_track_tags(album_path)

    title, title_reason = resolve_album_title(track_tags)
    if disc_labels is None:
        width = disc_pad_width(album_path)
        disc_labels = {
            child_name: f"Disc {str(disc_number).zfill(width)}"
            for child_name, disc_number in find_disc_children(album_path)
        }

    result = plan_cue_log(
        album_path, title, disc_labels,
        unresolved_reason=title_reason or "Album tag cannot be resolved",
    )

    rows = []
    for directory, name, reason in result.flags:
        rows.append(_file_row(directory, name, '', 'flagged', reason))
    for directory, old_name, new_name in result.renames:
        rows.append(_file_row(directory, old_name, new_name, 'planned', ''))
    for directory, old_name, new_name in result.already_correct:
        rows.append(_file_row(directory, old_name, new_name, 'skipped', ''))
    return rows


def _plan_one_album(album_path):
    """
    Analyze one album for the dry-run plan. Returns (rows, track_tags) --
    the caller reduces track_tags into the unique-value sets. Never raises.
    """
    track_tags, disc_records = collect_track_tags_and_disc_records(album_path)

    disc_result = analyze_disc_track(build_disc_track_input(album_path, disc_records))
    album_row = analyze_album(album_path, track_tags=track_tags)
    if disc_result.flag_reasons:
        album_row['status'] = 'flagged'
        album_row['flag_reason'] = '; '.join(
            part for part in [album_row.get('flag_reason', ''), *disc_result.flag_reasons] if part
        )

    rows = [album_row]
    rows.extend(cue_log_plan_rows(album_path, track_tags=track_tags))
    if not disc_result.plan.blocked:
        for old_name, new_name in disc_result.plan.disc_folder_renames:
            rows.append({
                'path': album_path, 'original_name': old_name, 'new_name': new_name,
                'type': 'disc', 'status': 'planned', **EMPTY_OBSERVED,
            })
    return rows, track_tags


def build_plan_from_dir(root_dir, jobs=1, albums=None):
    """
    Build full dry-run plan: disc planned rows + album planned/flagged/skipped.

    Discovers albums (unless a list is given), then analyzes each on a
    thread pool when jobs > 1.

    Returns:
        tuple: (rows, unique_tag_sets) where unique_tag_sets has albums,
        orchestras, conductors, and soloists (soloists split on ';').
    """
    if albums is None:
        albums = find_album_folders(root_dir)

    results = map_albums(
        albums, _plan_one_album, jobs=jobs, desc="Analyzing albums",
        milestone_every=ALBUM_MILESTONE_INTERVAL, milestone_logger=logger,
    )

    rows = []
    uniques = empty_unique_tag_sets()
    counts = {'planned': 0, 'skipped': 0, 'flagged': 0}
    for album_rows, track_tags in results:
        rows.extend(album_rows)
        add_track_tags_to_uniques(track_tags, uniques)
        counts[album_rows[0]['status']] = counts.get(album_rows[0]['status'], 0) + 1
    logger.info(
        f"Analyzed {len(albums)} album(s): {counts['planned']} would need renaming, "
        f"{counts['skipped']} already correct, {counts['flagged']} flagged."
    )
    return rows, uniques


def planned_renames_from_dir(root_dir):
    """
    Backward-compatible helper: planned disc renames only (minimal keys).
    Prefer build_plan_from_dir for full reports.
    """
    rows, _ = build_plan_from_dir(root_dir)
    return [
        {
            'path': r['path'],
            'original_name': r['original_name'],
            'new_name': r['new_name'],
            'type': r['type'],
        }
        for r in rows
        if r['type'] == 'disc' and r['status'] == 'planned'
    ]

################################################################################
### CSV I/O
################################################################################

def write_rename_csv(rows, output_path):
    """Write plan/report CSV with full schema."""
    with open(output_path, 'w', newline='', encoding='utf-8-sig') as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=CSV_FIELDNAMES, extrasaction='ignore')
        writer.writeheader()
        for row in rows:
            out = {key: row.get(key, '') for key in CSV_FIELDNAMES}
            writer.writerow(out)


def read_rename_list(file_list_path):
    """
    Read a dry-run CSV and return rows eligible for apply (status=planned only).

    original_name and new_name are folder basenames; path is the parent directory.
    """
    rows = []
    with open(file_list_path, 'r', encoding='utf-8-sig') as csvfile:
        reader = csv.DictReader(csvfile)
        for row in reader:
            path = (row.get('path') or '').strip()
            original_name = (row.get('original_name') or '').strip()
            new_name = (row.get('new_name') or '').strip()
            rename_type = (row.get('type') or '').strip()
            status = (row.get('status') or '').strip()
            if status != 'planned':
                continue
            if not path or not original_name or not new_name or not rename_type:
                continue
            rows.append({
                'path': path,
                'original_name': original_name,
                'new_name': new_name,
                'type': rename_type,
                'status': 'planned',
            })
    return rows


def detect_file_list_kind(file_list_path):
    """
    Detect whether a --file-list CSV is a folder-rename plan or a retag map.

    Returns:
        str: 'rename' or 'retag'

    Raises:
        ValueError: If the CSV is neither kind.
    """
    with open(file_list_path, 'r', encoding='utf-8-sig') as csvfile:
        reader = csv.DictReader(csvfile)
        fieldnames = {name.strip() for name in (reader.fieldnames or []) if name}

    rename_required = {'path', 'original_name', 'new_name'}
    if rename_required.issubset(fieldnames):
        return 'rename'

    for _, original_col, new_col, _, _ in RETAG_KINDS:
        if original_col in fieldnames and new_col in fieldnames:
            return 'retag'

    raise ValueError(
        "Unrecognized --file-list CSV: expected rename columns "
        "(path, original_name, new_name) or retag columns "
        "(original_album/new_album, original_orchestra/new_orchestra, "
        "original_conductor/new_conductor, and/or original_soloist/new_soloist)."
    )


def load_retag_mappings(file_list_path):
    """
    Load original -> new maps from a retag CSV.

    Only rows with non-empty new_* that differ from original_* are included.

    Returns:
        dict: map_key -> {original: new} for each kind present with at least one mapping.
    """
    mappings = {}
    with open(file_list_path, 'r', encoding='utf-8-sig') as csvfile:
        reader = csv.DictReader(csvfile)
        fieldnames = {name.strip() for name in (reader.fieldnames or []) if name}
        rows = list(reader)

    for map_key, original_col, new_col, _, _ in RETAG_KINDS:
        if original_col not in fieldnames or new_col not in fieldnames:
            continue
        kind_map = {}
        for row in rows:
            original = (row.get(original_col) or '').strip()
            new = (row.get(new_col) or '').strip()
            if not original or not new or new == original:
                continue
            kind_map[original] = new
        if kind_map:
            mappings[map_key] = kind_map
    return mappings


def remap_soloists_field(soloists_raw, soloist_map):
    """
    Split Soloists on ';', replace tokens present in soloist_map, rejoin with '; '.

    Returns:
        str: Remapped field (may equal the original if nothing matched).
    """
    parts = []
    for part in soloists_raw.split(';'):
        part = part.strip()
        if not part:
            continue
        parts.append(soloist_map.get(part, part))
    return '; '.join(parts)


def compute_retag_updates(audio, mappings):
    """
    Compute FLAC tag updates for one file from loaded retag mappings.

    Returns:
        dict: canonical write key -> new value (only changed fields).
    """
    updates = {}
    for map_key, _, _, read_keys, write_key in RETAG_KINDS:
        kind_map = mappings.get(map_key)
        if not kind_map:
            continue
        current = get_tag(audio, *read_keys)
        if not current:
            continue
        if map_key == 'soloist':
            remapped = remap_soloists_field(current, kind_map)
            normalized = normalize_soloists_field(remapped)
            if normalized != current:
                updates[write_key] = normalized
        elif current in kind_map:
            updates[write_key] = kind_map[current]
    return updates


def apply_retag_mappings(root_dir, mappings):
    """
    Walk FLACs under root_dir and apply retag mappings in place.

    Discovers files first (progress bar), then retags with a known-total bar.

    Returns:
        tuple: (errors, touched_albums) - error messages (empty on full
        success), and the set of album folder paths containing at least
        one file that was actually updated.
    """
    errors = []
    touched_albums = set()
    if not mappings:
        return errors, touched_albums

    flac_paths = find_flac_files(root_dir)
    updated = 0
    for index, path in enumerate(tqdm(flac_paths, desc="Retagging files", unit="file"), start=1):
        # The milestone check lives in `finally` so it still runs on every
        # iteration even though most take an early `continue` below (no
        # update needed) -- a check placed after the continues would only
        # ever see the rare "updated" case, not overall progress.
        try:
            try:
                audio = FLAC(path)
            except Exception as e:
                errors.append(f"{path}: failed to open ({e})")
                continue
            updates = compute_retag_updates(audio, mappings)
            if not updates:
                continue
            try:
                for key, value in updates.items():
                    audio[key] = value
                audio.save()
                updated += 1
                touched_albums.add(album_folder_for_file(path))
            except Exception as e:
                errors.append(f"{path}: failed to save ({e})")
        finally:
            if index % TRACK_MILESTONE_INTERVAL == 0:
                logger.info(f"Retagged {index} of {len(flac_paths)} files so far ({updated} updated)...")
    logger.info(f"Retagged {updated} of {len(flac_paths)} FLAC files.")
    return errors, touched_albums


def _stage_soloists_normalization(audio):
    """
    Reorder an open FLAC's Soloists tag in place if it is not already
    canonical (each person 'Last, First', exact duplicates dropped, sorted
    by last name). Does not save.

    Returns:
        bool: True if the tag was changed.
    """
    current = get_tag(audio, 'Soloists')
    if not current:
        return False
    normalized = normalize_soloists_field(current)
    if normalized == current:
        return False
    audio['Soloists'] = normalized
    return True


def _stage_disc_number(audio, target):
    """
    Force an open FLAC's DiscNumber tag to `target` in place, or strip it
    when `target` is None. Does not save.

    Args:
        audio: An open mutagen FLAC.
        target (str|None): Zero-padded disc number to write, or None to
            remove the tag.

    Returns:
        bool: True if the tag was changed.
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


def _stage_track_number(audio, target):
    """
    Force an open FLAC's TrackNumber tag to `target` in place. Does not save.

    Args:
        audio: An open mutagen FLAC.
        target (str|None): Zero-padded track number to write, or None to
            leave the tag untouched (track number missing or unparseable).

    Returns:
        bool: True if the tag was changed.
    """
    if target is None:
        return False
    current = get_tag(audio, 'TrackNumber', 'tracknumber')
    if current == target:
        return False
    audio['TrackNumber'] = target
    return True


def _rename_track_file(path, padded_number):
    """
    Rename a track file so its leading number matches the padded TrackNumber
    tag ("07 - Title.flac" -> "007 - Title.flac"). Only the digits before the
    first " - " are changed; a file whose name is not "<digits> - ..." is
    left alone.

    Args:
        path (str): Current path to the track file.
        padded_number (str): Zero-padded track number to use as the prefix.

    Returns:
        str or None: An error message, or None on success / nothing to do.
    """
    directory, name = os.path.split(path)
    match = TRACK_FILE_PATTERN.match(name)
    if not match:
        return None
    new_name = f"{padded_number}{match.group(2)}"
    if filenames_match(name, new_name):
        return None
    dest = os.path.join(directory, new_name)
    if os.path.exists(dest):
        return f"cannot rename track file, target already exists: {dest}"
    try:
        os.rename(path, dest)
    except OSError as e:
        return f"{path} -> {dest}: {e}"
    return None


def _collect_and_normalize_album(album_path):
    """
    Handle every FLAC under album_path with a single open per file. In one
    walk, open each file, read its naming tags and its disc/track numbers,
    and keep the open handle. Then run disc_track.analyze_disc_track over
    the collected structure and apply its plan to each open file:
    normalize the Soloists tag, apply the TRACKNUMBER padding (always) and,
    when the album is not blocked, the DISCNUMBER set/strip and any
    per-disc renumber; save once if anything changed; rename the track
    file to match its final TRACKNUMBER.

    A "blocked" album -- a gap or duplicate in a track sequence, a
    flattened multi-disc set, loose audio on a multi-disc album, mixed
    DISCNUMBER within a disc, a non-numeric DISCNUMBER, a non-disc
    subfolder that holds files to keep -- gets only the TRACKNUMBER
    padding; a WARNING lists the reasons and the disc folders / DISCNUMBER
    tags are left for a human (and show in the next --dry-run).

    Args:
        album_path (str): Path to the album directory.

    Returns:
        tuple: (track_tags, errors, disc_result). track_tags is the list
            of dicts collect_track_tags returns; errors is a list of
            message strings (empty on full success); disc_result is the
            disc_track.DiscTrackResult, so standardize_album can apply its
            folder-level part and surface its flag reasons.
    """
    opened = []          # (path, audio)
    track_tags = []
    records = []         # normalized per-track dicts for build_disc_track_input
    errors = []
    for dirpath, _dirnames, filenames in os.walk(album_path):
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
            records.append({
                'full_path': path,
                'disc_folder': disc_folder,
                'discnumber': get_tag(audio, 'DiscNumber') or '',
                'tracknumber': get_tag(audio, 'TrackNumber', 'tracknumber') or '',
                'file_basename': name,
            })
            opened.append((path, audio))

    disc_result = analyze_disc_track(build_disc_track_input(album_path, records))
    plan = disc_result.plan
    if plan.blocked and disc_result.flag_reasons:
        logger.warning(
            f"{album_path}: disc/track normalization limited to TRACKNUMBER "
            f"padding -- {'; '.join(disc_result.flag_reasons)}"
        )

    for path, audio in opened:
        changed = _stage_soloists_normalization(audio)

        file_tags = {} if plan.blocked else dict(plan.tag_targets.get(path, {}))
        track_target = plan.pad_targets.get(path) or file_tags.get('tracknumber')

        if 'discnumber' in file_tags and _stage_disc_number(audio, file_tags['discnumber']):
            changed = True
        if track_target and _stage_track_number(audio, track_target):
            changed = True

        if changed:
            try:
                audio.save()
            except Exception as e:
                errors.append(f"{path}: failed to save ({e})")
                continue

        if track_target is not None:
            rename_error = _rename_track_file(path, track_target)
            if rename_error:
                errors.append(rename_error)

    return track_tags, errors, disc_result


def standardize_album(album_path):
    """
    Standardize one album with a single open per FLAC file:

      1. open each FLAC once: read naming tags, normalize the Soloists tag
         and (via disc_track.analyze_disc_track) the DiscNumber /
         TrackNumber tags, and rename each track file so its leading
         number matches its TrackNumber
      2. rename CUE/LOG files to match the Album tag
      3. rename disc folders to "Disc N" and delete a non-disc subfolder
         with no FLAC/CUE/LOG/PDF -- unless the album is blocked (step 1
         WARNING), in which case they wait for a human
      4. rename the album folder to "[YYYY] Album (performance info)" --
         unless the album has a disc/track flag, which makes its row
         'flagged' and holds the rename too

    Steps 2-4 use only the tags read in step 1 (no re-open) and run
    inner-to-outer, so every path stays valid until its own rename.

    Args:
        album_path (str): Path to the album directory.

    Returns:
        tuple: (errors, review_rows, track_tags)
            errors (list): Error messages (empty on full success).
            review_rows (list): The rows a --dry-run would still flag for
                this album after the live run -- the flagged album row (it
                already carries any disc/track blocked reason) and any
                flagged CUE/LOG row. Empty when the album came out clean.
            track_tags (list): The album's naming tags, for the caller's
                unique-value reduction.
    """
    track_tags, errors, disc_result = _collect_and_normalize_album(album_path)
    plan = disc_result.plan
    review_rows = []

    # A blocked album's disc folders still get their own safe rename below
    # (padding / trailing-text fixes -- never the ambiguous "combined
    # disc" case), so the CUE name should use each folder's *post-rename*
    # name, not its current one.
    rename_map = dict(plan.disc_folder_renames)
    cue_labels = (
        {name: rename_map.get(name, name) for name in disc_result.disc_labels}
        if plan.blocked else disc_result.disc_labels
    )
    for row in cue_log_plan_rows(album_path, track_tags=track_tags, disc_labels=cue_labels):
        if row['status'] == 'planned':
            errors.extend(apply_file_rename(row))
        elif row['status'] == 'flagged':
            review_rows.append(row)

    # Disc-folder renames (padding, or a subtitle/date-range/annotation
    # stripped) are safe even on a blocked album: plan.disc_folder_renames
    # never includes a folder whose trailing text might itself be another
    # disc number ("Disc 1 - 2") -- that sits in plan.manual_subfolders,
    # untouched either way. Only the non-disc subfolder deletion waits for
    # whatever else is blocking the album.
    if plan.disc_folder_renames:
        for old_name, dropped in plan.removed_disc_text:
            logger.warning(
                f"{album_path}: renamed disc folder '{old_name}', dropped text '{dropped}'"
            )
        errors.extend(apply_disc_folder_renames(album_path, plan))
    if not plan.blocked:
        errors.extend(apply_subfolder_deletions(album_path, plan))

    album_row = analyze_album(album_path, track_tags=track_tags)
    if disc_result.flag_reasons:
        album_row['status'] = 'flagged'
        album_row['flag_reason'] = '; '.join(
            part for part in [album_row.get('flag_reason', ''), *disc_result.flag_reasons] if part
        )
    if album_row['status'] == 'planned':
        errors.extend(apply_album_rename(album_row))
    elif album_row['status'] == 'flagged':
        review_rows.append(album_row)

    return errors, review_rows, track_tags

################################################################################
### Apply renames
################################################################################

def _apply_renames_in_parent(parent, renames):
    """
    Two-phase rename of folders that share the same parent directory.

    Each rename dict has path, original_name, new_name (basenames).

    Returns:
        list: Error messages (empty on full success).
    """
    errors = []
    renames = [r for r in renames if not filenames_match(r['original_name'], r['new_name'])]
    if not renames:
        return errors

    moving_away = {r['original_name'] for r in renames}
    targets = [r['new_name'] for r in renames]
    if len(targets) != len(set(targets)):
        return ['multiple folders map to the same target name']

    for r in renames:
        target_path = os.path.join(parent, r['new_name'])
        if not os.path.exists(target_path) or r['new_name'] in moving_away:
            continue
        # On a case-insensitive share, target_path can "exist" only because
        # it resolves back to this row's own source (e.g. "DIsc 1" -> "Disc
        # 1") -- that's a case-only rename, not a real collision.
        if same_fs_object(row_src(r), target_path):
            continue
        return [f"target already exists and is not moving: {target_path}"]

    temp_mappings = []
    for r in renames:
        original_path = row_src(r)
        if not os.path.isdir(original_path):
            errors.append(f"missing source: {original_path}")
            continue
        temp_name = f".std_rename_{uuid.uuid4().hex}"
        temp_path = os.path.join(parent, temp_name)
        try:
            os.rename(original_path, temp_path)
            temp_mappings.append((temp_path, r))
        except OSError as e:
            errors.append(f"{original_path}: {e}")

    for temp_path, r in temp_mappings:
        final_path = row_dest(r)
        try:
            os.rename(temp_path, final_path)
        except OSError as e:
            try:
                os.rename(temp_path, row_src(r))
            except OSError:
                pass
            errors.append(f"{row_src(r)} -> {final_path}: {e}")

    return errors


def apply_album_rename(row):
    """Apply a single album folder rename."""
    return rename_within(row['path'], row['original_name'], row['new_name'], is_file=False)


def apply_file_rename(row):
    """Apply a single CUE/LOG file rename (row['type'] == 'file')."""
    return rename_within(row['path'], row['original_name'], row['new_name'], is_file=True)


def apply_rename_rows(rows):
    """
    Apply planned rename rows: CUE/LOG files first, then disc folders
    (grouped by path), then album folders.

    Files go first so a later disc-folder rename simply carries the
    already-renamed file along, and every recorded path stays valid until
    its phase runs.
    """
    errors = []
    file_rows = [r for r in rows if r['type'] == 'file']
    disc_rows = [r for r in rows if r['type'] == 'disc']
    album_rows = [r for r in rows if r['type'] == 'album']

    by_parent = defaultdict(list)
    for row in disc_rows:
        by_parent[row['path']].append(row)

    total = len(file_rows) + len(disc_rows) + len(album_rows)
    processed = 0
    last_milestone = 0
    with tqdm(total=total, desc="Applying renames", unit="item") as pbar:
        for row in file_rows:
            errors.extend(apply_file_rename(row))
            pbar.update(1)
            processed += 1
            if processed % ALBUM_MILESTONE_INTERVAL == 0:
                logger.info(f"Applied {processed} of {total} renames so far ({len(errors)} errors)...")

        for parent, renames in sorted(by_parent.items()):
            errors.extend(_apply_renames_in_parent(parent, renames))
            pbar.update(len(renames))
            # Disc renames are applied in variable-sized batches (one parent
            # folder at a time), so check via floor division rather than
            # modulo -- a batch can otherwise jump straight past a milestone.
            processed += len(renames)
            milestone = processed // ALBUM_MILESTONE_INTERVAL
            if milestone > last_milestone:
                last_milestone = milestone
                logger.info(f"Applied {processed} of {total} renames so far ({len(errors)} errors)...")

        for row in album_rows:
            errors.extend(apply_album_rename(row))
            pbar.update(1)
            processed += 1
            if processed % ALBUM_MILESTONE_INTERVAL == 0:
                logger.info(f"Applied {processed} of {total} renames so far ({len(errors)} errors)...")

    unknown = [r for r in rows if r['type'] not in ('file', 'disc', 'album')]
    for row in unknown:
        errors.append(f"unknown type {row['type']!r}: {row_src(row)}")

    return errors


def apply_disc_renames_for_album(album_path):
    """
    Apply needed disc renames for a single album (live scan path).

    Returns:
        tuple: (errors, renamed) - error messages (empty on full success),
            and whether this album had at least one disc folder renamed
            (False if every disc folder was already named correctly).
    """
    mappings = build_disc_mappings(album_path)
    to_rename = [m for m in mappings if m['needs_rename']]
    if not to_rename:
        return [], False
    return _apply_renames_in_parent(album_path, to_rename), True


def _standardize_albums(albums, jobs=1):
    """
    Run standardize_album over a list of album paths with progress logging,
    on a thread pool when jobs > 1.

    Each album is an independent unit: standardize_album renames names
    inside one album and the album folder itself (parent unchanged),
    never a nested album. Distinct albums in distinct threads do not
    contend. If two albums resolve to the same album-folder name, whichever
    rename loses the race is reported as an error, the same outcome the
    serial run gives whichever comes second.

    Returns:
        LiveResult: errors, the review rows every album still needs a human
            for (sorted for a stable file), and the unique tag-value sets.
    """
    results = map_albums(
        albums, standardize_album, jobs=jobs, desc="Standardizing albums",
        milestone_every=ALBUM_MILESTONE_INTERVAL, milestone_logger=logger,
    )
    errors = []
    review_rows = []
    uniques = empty_unique_tag_sets()
    for album_errors, album_review_rows, track_tags in results:
        errors.extend(album_errors)
        review_rows.extend(album_review_rows)
        add_track_tags_to_uniques(track_tags, uniques)
    review_rows.sort(key=lambda r: (r['path'], r['type'], r['original_name']))
    return LiveResult(errors, review_rows, uniques)


def apply_plan_live(root_dir, jobs=1, albums=None):
    """
    One-pass live standardize for every album under root_dir (or the given
    albums list). Each album is handled by standardize_album: one open per
    FLAC to normalize the Soloists / DiscNumber / TrackNumber tags, then
    CUE/LOG, disc-folder, and album-folder renames.

    Returns:
        LiveResult: see _standardize_albums.
    """
    if albums is None:
        albums = find_album_folders(root_dir)
    return _standardize_albums(albums, jobs=jobs)


def apply_plan_live_for_albums(album_paths, jobs=1):
    """
    Live standardize scoped to specific album folders (e.g. retag-touched
    albums). Same per-album work as apply_plan_live.

    Returns:
        LiveResult: see _standardize_albums.
    """
    return _standardize_albums(sorted(album_paths), jobs=jobs)


def resolve_album_list(args):
    """
    The album folder list for a classical --dir run: read from
    --album-list when given (skipping the ~40-minute discovery walk), else
    discovered under --dir. Writes the list to --album-list-out when set,
    so a later run can pass it back as --album-list.
    """
    album_list = getattr(args, 'album_list', None)
    if album_list:
        albums = load_album_list(album_list)
        logger.info(
            f"--album-list {album_list}: {len(albums)} album folder(s); skipping discovery."
        )
    else:
        albums = find_album_folders(args.dir)
    out = getattr(args, 'album_list_out', None)
    if out:
        write_album_list(out, albums)
        logger.info(f"Wrote {len(albums)} album folder path(s) to {out}.")
    return albums

################################################################################
### Run
################################################################################

def run(args):
    """
    Plan or apply disc/album folder renames, or apply retag mapping CSVs
    (--library-type classical); or check/apply genre-folder and
    Grouping-folder placement (--library-type popular).

    Classical:
    Dry-run with --dir writes a rename CSV (disc, album, and CUE/LOG file
    rows) plus unique original_*/new_* lists.
    --file-list with rename columns applies renames (CUE/LOG files, then
    disc folders, then album folders).
    --file-list with retag columns requires --dir and remaps FLAC tags.
    Afterward, any album with at least one retagged file is rescanned and
    standardized the same as a --dir-only run.
    Live run with --dir alone standardizes every album with a single open
    per FLAC file: normalizes the Soloists tag order, pads the DiscNumber
    tag to the "Disc NN" width on multi-disc albums (strips it on
    single-disc albums), pads the TrackNumber tag to the album's widest
    track number and renames each track file to match, renames CUE/LOG
    files to match the Album tag, and renames disc and album folders.

    Popular: most changes go through --dry-run then --file-list, so the
    GENRE tag classification and every folder move is reviewed before
    anything happens. The exceptions are a bare --dir live mode: a
    naming-only album rename, plus trimming leading/trailing whitespace
    from ARTIST/ALBUMARTIST/ALBUM tags and Artist folder names.
    --dry-run walks the tree and writes one combined report: structural
    genre-folder rows, one row per album reconciling its GENRE tag against
    its Super-Genre/Genre folder location, its ARTIST/ALBUMARTIST tags
    against its Artist folder, and its folder name against the derived
    "[earliest DATE] ALBUM", one row per Grouping folder not in
    popular.groupings, one row per non-compliant Artist folder, and one
    row per (artist, "[YYYY] Title") that more than one album folder
    resolves to; see standardize_popular.run_dry_run.
    --file-list applies every 'planned' row: artist retags first, then
    album moves/renames (a genre move, a naming-only rename, or both
    combined), then Grouping-folder renames; see
    standardize_popular.run_apply. A Grouping-folder row's new_grouping is
    filled in by hand -- there is no automatic target for it, unlike a
    genre move. ALBUM-naming findings other than a pure naming-only
    mismatch, Artist-folder rows, and album-collision rows are flag-only.
    A bare --dir (no --dry-run, no --file-list) skips the CSV round trip:
    it trims a stray leading/trailing space from ARTIST/ALBUMARTIST/ALBUM
    tags and Artist folder names where that alone makes the check pass,
    then renames every album whose only remaining problem is a folder
    name that doesn't yet match its derived ALBUM name. Both are
    deterministic and need no review; see standardize_popular.run_live.
    Everything else still requires --dry-run and --file-list.
    """
    if getattr(args, 'library_type', 'classical') == 'popular':
        # Deferred import: standardize_popular imports helpers from this
        # module, so importing it at module load time would be circular.
        from standardize_popular import run_apply, run_dry_run, run_live
        if args.dry_run:
            run_dry_run(args)
            return
        if args.file_list:
            run_apply(args)
            return
        run_live(args)
        return

    dry_run = args.dry_run
    file_list = getattr(args, 'file_list', None)
    output_file = args.output_file

    if dry_run and file_list:
        raise ValueError("Do not combine --dry-run with --file-list; dry-run writes the list.")
    if dry_run and not output_file:
        raise ValueError("--output-file is required when using --dry-run.")
    if not args.dir and not file_list:
        raise ValueError("You must specify either --dir or --file-list.")

    jobs = getattr(args, 'jobs', 1) or 1

    if dry_run:
        rows, uniques = build_plan_from_dir(args.dir, jobs=jobs, albums=resolve_album_list(args))
        write_rename_csv(rows, output_file)
        write_unique_tag_lists(uniques, output_file)
        return

    if file_list:
        kind = detect_file_list_kind(file_list)
        if kind == 'rename':
            if output_file:
                logger.info("--output-file is ignored when applying a rename plan.")
            rows = read_rename_list(file_list)
            errors = apply_rename_rows(rows)
            label = 'rename'
        else:
            if not args.dir:
                raise ValueError("Retag --file-list requires --dir.")
            if not output_file:
                raise ValueError("--output-file is required when applying a retag map.")
            mappings = load_retag_mappings(file_list)
            if not mappings:
                logger.info("No retag mappings to apply (empty or unchanged new_* values).")
                return
            errors, touched_albums = apply_retag_mappings(args.dir, mappings)
            result = apply_plan_live_for_albums(touched_albums, jobs=jobs)
            errors.extend(result.errors)
            write_rename_csv(result.review_rows, output_file)
            write_unique_tag_lists(result.uniques, output_file)
            logger.info(
                f"{len(result.review_rows)} item(s) need manual review -> "
                f"{os.path.abspath(output_file)}"
            )
            label = 'retag'
    else:
        if not output_file:
            raise ValueError("--output-file is required for a live run.")
        result = apply_plan_live(args.dir, jobs=jobs, albums=resolve_album_list(args))
        errors = list(result.errors)
        write_rename_csv(result.review_rows, output_file)
        write_unique_tag_lists(result.uniques, output_file)
        logger.info(
            f"{len(result.review_rows)} item(s) need manual review -> "
            f"{os.path.abspath(output_file)}"
        )
        label = 'rename'

    if errors:
        for message in errors:
            logger.error(f"Error: {message}")
        raise RuntimeError(f"{len(errors)} {label} error(s) occurred.")
