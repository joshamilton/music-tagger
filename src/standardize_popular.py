################################################################################
### standardize_popular.py
### Copyright (c) 2026, Joshua J Hamilton
### Popular-library standardize (standardize --library-type popular):
###   --dry-run  walks the tree and writes one combined report --
###              structural genre-folder rows, one row per album
###              reconciling its GENRE tag against config/library-schema.yml's
###              popular.genres, and one row per Grouping folder not in
###              popular.groupings.
###   --file-list applies every 'planned' row from that report: every
###              album (genre) move first, then every Grouping-folder
###              rename/merge. There is no live mode -- every change is
###              reviewed via --dry-run before --file-list applies it.
###
### Convention for this and future --check-style work: one walk per album
### (collect_album_tracks), not one walk per tag a check needs -- add to
### that single walk rather than giving a new check its own pass over the
### same album. Long per-album loops report progress via tqdm plus a
### periodic logger.info milestone (ALBUM_MILESTONE_INTERVAL), the same as
### every other per-album loop in standardize.py.
################################################################################

################################################################################
### Import packages
################################################################################

import csv
import logging
import os

from mutagen.flac import FLAC
from tqdm import tqdm

from popular import decompose_popular_track_path, library_scope_depth, resolve_library_root
from schema import get_schema
from standardize import ALBUM_MILESTONE_INTERVAL, find_album_folders, get_tag, rename_case_only, same_fs_object

logger = logging.getLogger(__name__)

################################################################################
### Constants
################################################################################

DS_STORE = '.DS_Store'

POPULAR_REPORT_FIELDNAMES = [
    'type',
    'path',
    'super_genre',
    'genre_folder',
    'genre_tag',
    'artist',
    'grouping',
    'status',
    'flag_reason',
    'new_super_genre',
    'new_genre_folder',
    'new_grouping',
    'new_path',
]

################################################################################
### Genre-folder rows (structural, no tags read)
################################################################################

def find_genre_folder_problems(scan_dir, root_dir, schema):
    """
    Flag folders that do not belong, scoped to wherever scan_dir sits in
    the library:

    - scan_dir is the library root: check every top-level folder against
      the ten Super-Genres, then each Super-Genre's children against its
      allowed Genres (today's full check).
    - scan_dir is itself one Super-Genre folder: check only its own
      children against its allowed Genres (nothing to say about the other
      nine Super-Genres you didn't ask about).
    - scan_dir is a Genre folder or deeper: nothing structural to check at
      that level; no rows.

    Reads no tags. There is no auto-fix for a folder name that doesn't
    belong -- it disappears on its own, via cleanup_empty_ancestors, once
    every album under it has moved out to its correct location.

    Args:
        scan_dir (str): The directory being checked (--dir).
        root_dir (str): The library root (see resolve_library_root).
        schema (LibrarySchema): The popular schema (needs super_genres, genres).

    Returns:
        list: Report row dicts (see POPULAR_REPORT_FIELDNAMES), type 'genre-folder'.
    """
    depth = library_scope_depth(scan_dir, root_dir)
    if depth == 0:
        return _check_all_super_genres(scan_dir, schema)
    if depth == 1:
        super_genre = os.path.basename(os.path.abspath(scan_dir))
        return _check_super_genre_children(scan_dir, super_genre, schema)
    return []


def _check_all_super_genres(root_dir, schema):
    """Check every top-level folder under root_dir against the ten Super-Genres."""
    rows = []
    try:
        top_entries = sorted(
            entry for entry in os.listdir(root_dir)
            if os.path.isdir(os.path.join(root_dir, entry))
        )
    except OSError:
        return rows

    for super_genre in top_entries:
        super_genre_path = os.path.join(root_dir, super_genre)
        if super_genre not in schema.super_genres:
            rows.append(_genre_folder_row(
                super_genre_path, super_genre, '',
                f"'{super_genre}' is not one of the ten Super-Genre folders",
            ))
            continue
        rows.extend(_check_super_genre_children(super_genre_path, super_genre, schema))
    return rows


def _check_super_genre_children(super_genre_path, super_genre, schema):
    """Check one known Super-Genre folder's immediate children against its allowed Genres."""
    rows = []
    allowed = schema.genres.get(super_genre, frozenset())
    try:
        children = sorted(
            entry for entry in os.listdir(super_genre_path)
            if os.path.isdir(os.path.join(super_genre_path, entry))
        )
    except OSError:
        return rows
    for genre_folder in children:
        if genre_folder in allowed:
            continue
        rows.append(_genre_folder_row(
            os.path.join(super_genre_path, genre_folder), super_genre, genre_folder,
            f"genre folder '{genre_folder}' is not an allowed genre for '{super_genre}'",
        ))
    return rows


def _genre_folder_row(path, super_genre, genre_folder, flag_reason):
    return {
        'type': 'genre-folder',
        'path': path,
        'super_genre': super_genre,
        'genre_folder': genre_folder,
        'genre_tag': '',
        'artist': '',
        'grouping': '',
        'status': 'flagged',
        'flag_reason': flag_reason,
        'new_super_genre': '',
        'new_genre_folder': '',
        'new_grouping': '',
        'new_path': '',
    }

################################################################################
### Album rows
################################################################################

def collect_album_tracks(album_path):
    """
    Walk album_path once, opening every FLAC directly under it.

    One walk per album, not one per thing-we-need-from-the-album: a track
    path (for decompose_popular_track_path, which needs a file path, not an
    album/directory path -- it strips the filename itself) and the GENRE tag
    of every track. On a slow network share, walking the same album folder
    and reopening the same files a second time for each additional thing a
    check needs adds up fast. As more tags are needed from the same tracks,
    add to this walk (or split it into a shared per-track reader other
    checks call from here) instead of giving each check its own separate
    walk over the same album.

    Args:
        album_path (str): Path to the album directory.

    Returns:
        tuple: (sample_path, genre_values).
            sample_path (str or None): Path of the first FLAC found (by walk
                order, sorted by name within each directory); None if the
                album has no FLAC files.
            genre_values (list): GENRE tag value (or '' if missing) for
                every FLAC that could be opened; a file that fails to open
                is skipped, not counted.
    """
    sample_path = None
    genre_values = []
    for dirpath, _dirnames, filenames in os.walk(album_path):
        for name in sorted(filenames):
            if not name.lower().endswith('.flac'):
                continue
            path = os.path.join(dirpath, name)
            if sample_path is None:
                sample_path = path
            try:
                audio = FLAC(path)
            except Exception:
                continue
            genre_values.append(get_tag(audio, 'GENRE') or '')
    return sample_path, genre_values


def new_album_path(root_dir, popular_path, new_super_genre, new_genre_folder):
    """Target path for a planned move: same artist and grouping, correct Super-Genre/Genre."""
    parts = [root_dir, new_super_genre, new_genre_folder, popular_path.artist]
    if popular_path.grouping:
        parts.append(popular_path.grouping)
    parts.append(popular_path.album_basename)
    return os.path.join(*parts)


def classify_album(root_dir, popular_path, genre_values, schema):
    """
    Classify one album for the popular report.

    Args:
        root_dir (str): The library root.
        popular_path (PopularPath): decompose_popular_track_path(album_path, root_dir).
        genre_values (list): GENRE tag value (or '') per track in the album.
        schema (LibrarySchema): The popular schema.

    Returns:
        dict: Report row (see POPULAR_REPORT_FIELDNAMES), type 'album'.
    """
    flag_reasons = []
    missing = sum(1 for value in genre_values if not value)
    if missing:
        flag_reasons.append(f"missing GENRE tag on {missing} of {len(genre_values)} tracks")

    distinct = sorted({value for value in genre_values if value})
    if len(distinct) > 1:
        flag_reasons.append(f"mixed GENRE across tracks: {' | '.join(distinct)}")

    single_genre = distinct[0] if len(distinct) == 1 else None
    if single_genre is not None and single_genre not in schema.allowed_genres:
        flag_reasons.append(f"GENRE tag '{single_genre}' is not an allowed genre")

    if popular_path.artist is None:
        flag_reasons.append("album is not inside an artist folder")

    genre_folder = '/'.join(popular_path.genre_segments)

    if flag_reasons:
        return {
            'type': 'album', 'path': popular_path.album_path,
            'super_genre': popular_path.super_genre, 'genre_folder': genre_folder,
            'genre_tag': ' | '.join(distinct), 'artist': popular_path.artist or '',
            'grouping': popular_path.grouping or '',
            'status': 'flagged', 'flag_reason': '; '.join(flag_reasons),
            'new_super_genre': '', 'new_genre_folder': '', 'new_grouping': '', 'new_path': '',
        }

    new_super_genre = schema.genre_to_super_genre[single_genre]
    filed_correctly = (
        popular_path.super_genre == new_super_genre
        and genre_folder == single_genre
    )
    status = 'skipped' if filed_correctly else 'planned'
    return {
        'type': 'album', 'path': popular_path.album_path,
        'super_genre': popular_path.super_genre, 'genre_folder': genre_folder,
        'genre_tag': single_genre, 'artist': popular_path.artist or '',
        'grouping': popular_path.grouping or '',
        'status': status, 'flag_reason': '',
        'new_super_genre': new_super_genre,
        'new_genre_folder': single_genre,
        'new_grouping': '',
        'new_path': (
            new_album_path(root_dir, popular_path, new_super_genre, single_genre)
            if status == 'planned' else ''
        ),
    }

################################################################################
### Grouping-folder rows (structural, no tags read)
################################################################################

def find_disallowed_groupings(scan_dir, root_dir, schema):
    """
    Flag every Grouping folder (whatever sits between Artist and the album)
    whose name is not in schema.allowed_groupings. An album with no
    Grouping folder at all (sitting directly under Artist) isn't flagged --
    that's a valid, ungrouped artist. A compliant Grouping folder isn't
    flagged either, so this only reports what needs a decision.

    Reads no tags: Grouping is purely structural, so this walks album
    folders (find_album_folders never opens a FLAC) rather than every
    track. Multiple albums under the same offending Grouping folder collapse
    into a single row, since the fix is one folder rename, not one per
    album.

    There is no automatic target for a disallowed Grouping name -- unlike a
    genre move, whoever reviews the report has to decide and fill in
    new_grouping by hand before applying.

    Args:
        scan_dir (str): The directory being checked (--dir).
        root_dir (str): The library root (see resolve_library_root).
        schema (LibrarySchema): The popular schema (needs allowed_groupings).

    Returns:
        list: Report row dicts (see POPULAR_REPORT_FIELDNAMES), one per
            unique disallowed Grouping folder found, type 'grouping-folder',
            sorted by path.
    """
    albums = find_album_folders(scan_dir)
    by_folder = {}
    for album_path in albums:
        # decompose_popular_track_path always strips the path's last segment
        # as a filename, so it needs a path *inside* the album folder, not
        # the album folder itself.
        popular_path = decompose_popular_track_path(os.path.join(album_path, '_'), root_dir)
        if popular_path is None or popular_path.artist is None or not popular_path.grouping:
            continue
        if popular_path.grouping in schema.allowed_groupings:
            continue
        grouping_path = os.path.join(
            root_dir, popular_path.super_genre, *popular_path.genre_segments,
            popular_path.artist, *popular_path.grouping.split('/'),
        )
        if grouping_path in by_folder:
            continue
        by_folder[grouping_path] = {
            'type': 'grouping-folder',
            'path': grouping_path,
            'super_genre': popular_path.super_genre,
            'genre_folder': '/'.join(popular_path.genre_segments),
            'genre_tag': '',
            'artist': popular_path.artist,
            'grouping': popular_path.grouping,
            'status': 'flagged',
            'flag_reason': f"grouping '{popular_path.grouping}' is not an allowed grouping",
            'new_super_genre': '',
            'new_genre_folder': '',
            'new_grouping': '',
            'new_path': '',
        }
    return sorted(by_folder.values(), key=lambda row: row['path'])

################################################################################
### Report
################################################################################

def build_popular_report(scan_dir, root_dir, schema):
    """
    Build the full popular dry-run report: structural genre-folder rows,
    one row per album (genre check), then one row per disallowed Grouping
    folder. Reads only the GENRE tag (for the per-album rows); the
    structural and Grouping checks read no tags.

    scan_dir is only where the check looks (so pointing --dir at a
    subfolder scopes it to that subtree); every path in the report is
    still resolved relative to root_dir, the true library root, so a
    scoped run reports the same values a root-level run would.

    Args:
        scan_dir (str): The directory being checked (--dir).
        root_dir (str): The library root (see resolve_library_root).
        schema (LibrarySchema): The popular schema.

    Returns:
        list: Report row dicts, keyed by POPULAR_REPORT_FIELDNAMES.
    """
    rows = find_genre_folder_problems(scan_dir, root_dir, schema)

    albums = find_album_folders(scan_dir)
    logger.info(f"Found {len(albums)} album(s); reading their GENRE tags...")
    for index, album_path in enumerate(tqdm(albums, desc="Checking album genres", unit="album"), start=1):
        sample_path, genre_values = collect_album_tracks(album_path)
        if sample_path is None:
            continue
        popular_path = decompose_popular_track_path(sample_path, root_dir)
        if popular_path is None:
            continue
        rows.append(classify_album(root_dir, popular_path, genre_values, schema))
        if index % ALBUM_MILESTONE_INTERVAL == 0:
            logger.info(f"Checked {index} of {len(albums)} albums so far...")

    rows.extend(find_disallowed_groupings(scan_dir, root_dir, schema))
    return rows


def write_popular_report(rows, output_path):
    """Write the combined popular dry-run report CSV."""
    with open(output_path, 'w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.DictWriter(handle, fieldnames=POPULAR_REPORT_FIELDNAMES, extrasaction='ignore')
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, '') for key in POPULAR_REPORT_FIELDNAMES})

################################################################################
### Apply
################################################################################

def read_popular_file_list(file_list_path):
    """
    Read a popular report CSV back and return the rows eligible for apply
    (status == 'planned' only), with every column intact.

    Unlike standardize.read_rename_list, this keeps the full row rather
    than a bare rename pair: applying a genre move or a Grouping rename
    needs super_genre/genre_folder/artist/new_grouping/new_path, not just
    path/original_name/new_name.

    Args:
        file_list_path (str): Path to a popular report CSV.

    Returns:
        list: Full-column row dicts for every 'planned' row.
    """
    rows = []
    with open(file_list_path, 'r', encoding='utf-8-sig') as csvfile:
        reader = csv.DictReader(csvfile)
        for row in reader:
            status = (row.get('status') or '').strip()
            if status != 'planned':
                continue
            path = (row.get('path') or '').strip()
            row_type = (row.get('type') or '').strip()
            if not path or not row_type:
                continue
            rows.append({key: (row.get(key) or '').strip() for key in POPULAR_REPORT_FIELDNAMES})
    return rows


def cleanup_empty_ancestors(start_dir, root_dir):
    """
    Walk upward from start_dir, removing a folder that is empty (a lone
    .DS_Store counts as empty: delete the file, then the directory), until
    hitting a non-empty folder, root_dir itself, or a Super-Genre-level
    folder (library_scope_depth <= 1) -- a Super-Genre folder is never
    removed, even when empty.

    Called after a genre move (from the vacated album's old parent
    directory) and after a Grouping-folder merge (from the now-possibly-
    empty source folder), so a structural flagged folder like an invalid
    genre name disappears on its own once every album under it has moved
    out, with no special-cased "delete this row's folder" logic needed.

    Args:
        start_dir (str): Folder to start checking from.
        root_dir (str): The library root (see resolve_library_root).
    """
    current = os.path.abspath(start_dir)
    root_dir = os.path.abspath(root_dir)
    while True:
        if not os.path.isdir(current) or current == root_dir:
            return
        if library_scope_depth(current, root_dir) <= 1:
            return
        try:
            entries = os.listdir(current)
        except OSError:
            return
        if [e for e in entries if e != DS_STORE]:
            return
        if DS_STORE in entries:
            try:
                os.remove(os.path.join(current, DS_STORE))
            except OSError:
                return
        parent = os.path.dirname(current)
        try:
            os.rmdir(current)
        except OSError:
            return
        current = parent


def apply_genre_move(row, root_dir):
    """
    Apply one 'album' planned row: move row['path'] to row['new_path'],
    creating the destination's parent chain, then clean up any folder left
    empty behind it.

    A destination that already exists is refused unless it is the same
    filesystem object as the source (a case-only difference on a
    case-insensitive share), in which case the move goes through
    standardize.rename_case_only instead.

    Args:
        row (dict): A planned type='album' row (needs path, new_path).
        root_dir (str): The library root, passed through to
            cleanup_empty_ancestors as its Super-Genre boundary.

    Returns:
        list: Error messages (empty on full success).
    """
    src = row['path']
    dest = row.get('new_path') or ''
    if not dest:
        return [f"{src}: no new_path to apply"]
    if not os.path.isdir(src):
        return [f"missing source: {src}"]
    if os.path.abspath(src) == os.path.abspath(dest):
        return []

    if os.path.exists(dest):
        if not same_fs_object(src, dest):
            return [f"destination already exists: {dest}"]
        errors = rename_case_only(src, dest)
    else:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        try:
            os.rename(src, dest)
        except OSError as e:
            return [f"{src} -> {dest}: {e}"]
        errors = []

    if not errors:
        cleanup_empty_ancestors(os.path.dirname(src), root_dir)
    return errors


def apply_grouping_rename(row, root_dir, schema):
    """
    Apply one 'grouping-folder' planned row: rename the Grouping folder at
    row['path'] to new_grouping, or, if that name already exists as a
    sibling, merge its albums into the existing folder.

    The destination's parent (the Artist folder) is reconstructed from the
    row's own super_genre/genre_folder/artist columns
    (root_dir/super_genre/genre_folder/artist), not
    os.path.dirname(row['path']) -- a nested Grouping (e.g. "Live/1960s")
    sits two folder levels below Artist, so dirname(path) would land
    inside "Live" instead of at the Artist folder.

    - Destination doesn't exist: plain rename (also collapses a nested
      source into one flat folder in a single move).
    - Destination is the same filesystem object (a case-only difference on
      a case-insensitive share): standardize.rename_case_only.
    - Destination exists as a different real folder: merge -- move every
      child of the source into it one at a time. A child whose name
      already exists at the destination is left in place and reported,
      without aborting the rest. A stray .DS_Store in the source is
      deleted rather than moved. The emptied source is then removed by
      cleanup_empty_ancestors.

    Args:
        row (dict): A planned type='grouping-folder' row (needs path,
            super_genre, genre_folder, artist, and new_grouping and/or
            new_path).
        root_dir (str): The library root.
        schema (LibrarySchema): The popular schema, to reject a
            new_grouping that isn't on the allowed list.

    Returns:
        list: Error messages (empty on full success).
    """
    src = row['path']
    new_grouping = (row.get('new_grouping') or '').strip()
    new_path = (row.get('new_path') or '').strip()

    if new_grouping and new_grouping not in schema.allowed_groupings:
        return [f"{src}: new_grouping '{new_grouping}' is not an allowed grouping"]
    if not new_path:
        if not new_grouping:
            return [f"{src}: no new_grouping or new_path to apply"]
        artist_path = os.path.join(root_dir, row['super_genre'], row['genre_folder'], row['artist'])
        new_path = os.path.join(artist_path, new_grouping)

    if not os.path.isdir(src):
        return [f"missing source: {src}"]
    if os.path.abspath(src) == os.path.abspath(new_path):
        return []

    if not os.path.exists(new_path):
        try:
            os.rename(src, new_path)
        except OSError as e:
            return [f"{src} -> {new_path}: {e}"]
        # A nested source ("Live/1960s") leaves its now-empty intermediate
        # folder ("Live") behind; a flat source's parent is the Artist
        # folder, which still holds new_path so cleanup no-ops there.
        cleanup_empty_ancestors(os.path.dirname(src), root_dir)
        return []

    if same_fs_object(src, new_path):
        return rename_case_only(src, new_path)

    if not os.path.isdir(new_path):
        return [f"destination already exists and is not a folder: {new_path}"]

    errors = []
    for child in sorted(os.listdir(src)):
        child_src = os.path.join(src, child)
        if child == DS_STORE:
            try:
                os.remove(child_src)
            except OSError as e:
                errors.append(f"{child_src}: {e}")
            continue
        child_dest = os.path.join(new_path, child)
        if os.path.exists(child_dest):
            errors.append(f"cannot merge, already exists at destination: {child_dest}")
            continue
        try:
            os.rename(child_src, child_dest)
        except OSError as e:
            errors.append(f"{child_src} -> {child_dest}: {e}")

    cleanup_empty_ancestors(src, root_dir)
    return errors


def apply_popular_rows(rows, root_dir, schema):
    """
    Apply planned popular rows: every 'album' row (genre move) first, then
    every 'grouping-folder' row (rename/merge).

    Album rows go first so that if a Grouping-folder row's Artist folder
    also moved as part of a genre fix in this same batch, the rename fails
    cleanly with "missing source" instead of silently landing somewhere
    wrong -- re-run --dry-run to get fresh paths, then apply the Grouping
    fix in a follow-up round.

    Args:
        rows (list): Planned rows from read_popular_file_list.
        root_dir (str): The library root.
        schema (LibrarySchema): The popular schema.

    Returns:
        list: Error messages (empty on full success).
    """
    errors = []
    album_rows = [r for r in rows if r['type'] == 'album']
    grouping_rows = [r for r in rows if r['type'] == 'grouping-folder']

    for index, row in enumerate(tqdm(album_rows, desc="Applying genre moves", unit="album"), start=1):
        errors.extend(apply_genre_move(row, root_dir))
        if index % ALBUM_MILESTONE_INTERVAL == 0:
            logger.info(f"Applied {index} of {len(album_rows)} genre move(s) so far ({len(errors)} error(s))...")

    for index, row in enumerate(tqdm(grouping_rows, desc="Applying grouping renames", unit="folder"), start=1):
        errors.extend(apply_grouping_rename(row, root_dir, schema))
        if index % ALBUM_MILESTONE_INTERVAL == 0:
            logger.info(f"Applied {index} of {len(grouping_rows)} grouping rename(s) so far ({len(errors)} error(s))...")

    unknown = [r for r in rows if r['type'] not in ('album', 'grouping-folder')]
    for row in unknown:
        errors.append(f"unknown type {row['type']!r}: {row['path']}")

    return errors

################################################################################
### Run
################################################################################

def run_dry_run(args):
    """
    Entry point for `standardize --library-type popular --dry-run`.

    Writes the combined report (structural genre-folder rows, per-album
    genre-check rows, and disallowed-Grouping-folder rows) to
    --output-file.

    Args:
        args (argparse.Namespace): Parsed arguments (dir, dry_run,
            output_file, file_list).

    Raises:
        ValueError: If --dry-run/--dir/--output-file are missing, or
            --file-list is also given.
    """
    if getattr(args, 'file_list', None):
        raise ValueError("Do not combine --dry-run with --file-list; dry-run writes the report.")
    if not args.dry_run:
        raise ValueError("standardize --library-type popular requires --dry-run or --file-list.")
    if not args.dir:
        raise ValueError("--dir is required for --dry-run.")
    if not args.output_file:
        raise ValueError("--output-file is required when using --dry-run.")

    schema = get_schema('popular')
    root_dir = resolve_library_root(args.dir, schema)
    if os.path.abspath(args.dir) != root_dir:
        logger.info(f"--dir is inside the library; treating '{root_dir}' as the library root.")
    logger.info(f"Checking {args.dir}...")
    rows = build_popular_report(args.dir, root_dir, schema)
    write_popular_report(rows, args.output_file)

    album_rows = [r for r in rows if r['type'] == 'album']
    skipped = sum(1 for r in album_rows if r['status'] == 'skipped')
    planned = sum(1 for r in album_rows if r['status'] == 'planned')
    flagged = sum(1 for r in rows if r['status'] == 'flagged')
    logger.info(
        f"Check complete: {len(rows)} row(s) written to {args.output_file} "
        f"({skipped} album(s) already correct, {planned} album(s) planned to move, "
        f"{flagged} flagged row(s) across all row types)."
    )


def run_apply(args):
    """
    Entry point for `standardize --library-type popular --file-list`.

    Reads the report CSV's 'planned' rows and applies them: every album
    (genre-move) row first, then every Grouping-folder (rename/merge) row.

    Args:
        args (argparse.Namespace): Parsed arguments (dir, dry_run,
            output_file, file_list).

    Raises:
        ValueError: If --file-list/--dir are missing, or --dry-run is also
            given.
        RuntimeError: If any planned row failed to apply.
    """
    if getattr(args, 'dry_run', False):
        raise ValueError("Do not combine --dry-run with --file-list; dry-run writes the report.")
    if not args.file_list:
        raise ValueError("--file-list is required.")
    if not args.dir:
        raise ValueError("--dir is required so the library root can be resolved.")

    schema = get_schema('popular')
    root_dir = resolve_library_root(args.dir, schema)
    if os.path.abspath(args.dir) != root_dir:
        logger.info(f"--dir is inside the library; treating '{root_dir}' as the library root.")

    rows = read_popular_file_list(args.file_list)
    if not rows:
        logger.info("No planned rows to apply.")
        return

    errors = apply_popular_rows(rows, root_dir, schema)
    if errors:
        for message in errors:
            logger.error(f"Error: {message}")
        raise RuntimeError(f"{len(errors)} popular apply error(s) occurred.")
    logger.info(f"Applied {len(rows)} planned change(s).")
