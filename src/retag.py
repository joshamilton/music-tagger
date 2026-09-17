################################################################################
### retag.py
### Copyright (c) 2026, Joshua J Hamilton
### Shared bulk-retag engine for standardize: exporting the distinct
### values of a set of tags for review, and applying a hand-edited
### original -> new mapping back across every FLAC under a directory.
###
### A RetagKind describes one bulk-retaggable field (e.g. classical's
### Soloist, or popular's Artist). standardize_classical.py and
### standardize_popular.py each register their own tuple of RetagKinds;
### everything else here is generic over that list.
################################################################################

################################################################################
### Import packages
################################################################################

import csv
import logging
import os
from dataclasses import dataclass

from mutagen.flac import FLAC
from tqdm import tqdm

from utils import (
    TRACK_MILESTONE_INTERVAL,
    album_folder_for_file,
    find_flac_files,
    get_tag,
)

logger = logging.getLogger(__name__)

################################################################################
### Data classes
################################################################################

@dataclass(frozen=True)
class RetagGroup:
    """
    One Vorbis tag group a RetagKind pools distinct values from and
    remaps on apply.

    Every tag holds at most one raw Vorbis value; a multi-valued tag is
    that one string holding a ';'-joined list (see tag_normalize.py). A
    file that hasn't been through standardize yet may still have more
    than one raw value under a key -- read_keys is only ever read via
    get_tag, which takes the first one, so a not-yet-collapsed value is
    only partially seen here. Run standardize --library-type <type> on a
    directory before generating or applying its bulk-retag CSVs to avoid
    that.

    Attributes:
        record_key (str): Key in a caller's already-collected per-track
            tag dict (e.g. 'soloists', 'artist') -- add_track_to_uniques
            reads from this dict rather than re-opening a FLAC.
        read_keys (tuple): Vorbis key aliases to re-read from an open
            FLAC on apply (get_tag semantics: first non-empty wins
            across aliases).
        write_key (str): The canonical Vorbis key written back.
        split_semicolon (bool): True when this group's one string value
            is itself a ';'-joined token list (e.g. Soloists, or
            popular's Artist group within its Artist/AlbumArtist kind --
            AlbumArtist is always a single filing name, so it stays
            False even though it shares a kind with Artist).
    """
    record_key: str
    read_keys: tuple
    write_key: str
    split_semicolon: bool = False


@dataclass(frozen=True)
class RetagKind:
    """
    One registered bulk-retag kind.

    Attributes:
        key (str): Map key in load_retag_mappings' return and
            compute_retag_updates' lookup; also names the companion CSV
            ("{stem}_{key}s.csv").
        original_col (str): CSV column holding the value as observed.
        new_col (str): CSV column the reviewer fills in with a replacement.
        groups (tuple): One or more RetagGroup entries this kind pools
            values from and remaps. Most kinds have exactly one; a kind
            that pools more than one Vorbis tag into one distinct-value
            list (e.g. popular's Artist, pooling ARTIST and ALBUMARTIST)
            has more than one.
        normalize (callable | None): Optional post-remap normalization
            applied to the whole field before it is compared/written
            (classical's Soloist kind uses normalize_soloists_field).
    """
    key: str
    original_col: str
    new_col: str
    groups: tuple
    normalize: object = None

################################################################################
### Distinct-value collection and export
################################################################################

def empty_unique_sets(kinds):
    """Return {kind.key: set()} for every registered kind."""
    return {kind.key: set() for kind in kinds}


def add_track_to_uniques(track_record, uniques, kinds):
    """
    Fold one already-collected track's tag values into the running
    per-kind unique-value sets.

    Args:
        track_record (dict): One track's tag values, keyed by each
            group's record_key (e.g. {'album': ..., 'soloists': ...}).
        uniques (dict): kind.key -> set(), as returned by empty_unique_sets.
        kinds (iterable): Registered RetagKind instances.
    """
    for kind in kinds:
        bucket = uniques[kind.key]
        for group in kind.groups:
            value = track_record.get(group.record_key)
            if not value:
                continue
            if group.split_semicolon:
                for part in value.split(';'):
                    part = part.strip()
                    if part:
                        bucket.add(part)
            else:
                bucket.add(value)


def write_unique_tag_lists(uniques, output_file, kinds):
    """
    Write sorted unique tag values as companion CSV files next to the
    main report.

    For output_file "plan.csv" and a kind with key "soloist", writes
    "plan_soloists.csv" with header original_col,new_col (new_col left
    blank for review).
    """
    base, _ = os.path.splitext(output_file)
    for kind in kinds:
        values = uniques.get(kind.key, set())
        path = f"{base}_{kind.key}s.csv"
        with open(path, 'w', newline='', encoding='utf-8-sig') as handle:
            writer = csv.writer(handle)
            writer.writerow([kind.original_col, kind.new_col])
            for value in sorted(values, key=lambda s: s.casefold()):
                writer.writerow([value, ''])
        logger.info(f"Wrote {len(values)} unique {kind.key} values to {path}")

################################################################################
### --file-list kind detection and mapping load
################################################################################

def detect_file_list_kind(file_list_path, kinds, rename_required_cols):
    """
    Detect whether a --file-list CSV is a rename plan or a retag map.

    Args:
        file_list_path (str): Path to the CSV to inspect.
        kinds (iterable): Registered RetagKind instances.
        rename_required_cols (iterable): Column names that must all be
            present for the CSV to count as a rename plan (e.g.
            {'path', 'type', 'status'}).

    Returns:
        str: 'rename' or 'retag'.

    Raises:
        ValueError: If the CSV matches neither shape.
    """
    with open(file_list_path, 'r', encoding='utf-8-sig') as csvfile:
        reader = csv.DictReader(csvfile)
        fieldnames = {name.strip() for name in (reader.fieldnames or []) if name}

    if set(rename_required_cols).issubset(fieldnames):
        return 'rename'

    for kind in kinds:
        if kind.original_col in fieldnames and kind.new_col in fieldnames:
            return 'retag'

    retag_cols = ', '.join(f"{k.original_col}/{k.new_col}" for k in kinds)
    raise ValueError(
        "Unrecognized --file-list CSV: expected rename columns "
        f"({', '.join(sorted(rename_required_cols))}) or retag columns "
        f"({retag_cols})."
    )


def load_retag_mappings(file_list_path, kinds):
    """
    Load original -> new maps from a retag CSV.

    Only rows with a non-empty new_* value that differs from original_*
    are included.

    Returns:
        dict: kind.key -> {original: new}, for each kind present with at
            least one real mapping.
    """
    mappings = {}
    with open(file_list_path, 'r', encoding='utf-8-sig') as csvfile:
        reader = csv.DictReader(csvfile)
        fieldnames = {name.strip() for name in (reader.fieldnames or []) if name}
        rows = list(reader)

    for kind in kinds:
        if kind.original_col not in fieldnames or kind.new_col not in fieldnames:
            continue
        kind_map = {}
        for row in rows:
            original = (row.get(kind.original_col) or '').strip()
            new = (row.get(kind.new_col) or '').strip()
            if not original or not new or new == original:
                continue
            kind_map[original] = new
        if kind_map:
            mappings[kind.key] = kind_map
    return mappings

################################################################################
### Apply
################################################################################

def _remap_joined(value, value_map):
    """Split value on ';', replace tokens present in value_map, rejoin with '; '."""
    parts = []
    for part in value.split(';'):
        part = part.strip()
        if not part:
            continue
        parts.append(value_map.get(part, part))
    return '; '.join(parts)


def compute_retag_updates(audio, mappings, kinds):
    """
    Compute FLAC tag updates for one open file from loaded retag mappings.

    Args:
        audio (FLAC): An already-open mutagen FLAC handle.
        mappings (dict): kind.key -> {original: new}, as returned by
            load_retag_mappings.
        kinds (iterable): Registered RetagKind instances.

    Returns:
        dict: canonical write key -> new value (only fields that changed).
    """
    updates = {}
    for kind in kinds:
        kind_map = mappings.get(kind.key)
        if not kind_map:
            continue
        for group in kind.groups:
            current = get_tag(audio, *group.read_keys)
            if not current:
                continue
            if group.split_semicolon:
                remapped = _remap_joined(current, kind_map)
                if kind.normalize:
                    remapped = kind.normalize(remapped)
                if remapped != current:
                    updates[group.write_key] = remapped
            elif current in kind_map:
                new_value = kind_map[current]
                if kind.normalize:
                    new_value = kind.normalize(new_value)
                updates[group.write_key] = new_value
    return updates


def apply_retag_mappings(root_dir, mappings, kinds):
    """
    Walk FLACs under root_dir and apply retag mappings in place.

    Discovers files first (progress bar), then retags with a known-total bar.

    Returns:
        tuple: (errors, touched_albums) -- error messages (empty on full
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
            updates = compute_retag_updates(audio, mappings, kinds)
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
