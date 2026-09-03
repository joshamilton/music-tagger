################################################################################
### catalog.py
### Copyright (c) 2026, Joshua J Hamilton
### This utility program builds and maintains a persistent database of every
### FLAC track in a music library, keyed on a hash of the track's audio
### stream (not its file path, which this codebase routinely renames). It
### reads canonical tags directly off already-tagged files and writes both a
### SQLite database and an XLSX export on every run.
################################################################################

################################################################################
### Import packages
################################################################################
import csv
import logging
import os
import sqlite3
from datetime import datetime

import pandas as pd
from mutagen.flac import FLAC
from tqdm import tqdm

from schema import get_schema, to_snake_case
from standardize import get_tag
from utils import (
    TRACK_MILESTONE_INTERVAL,
    find_flac_files,
    get_audio_md5,
    is_missing_checksum,
    normalize_nfc,
    repair_missing_checksum,
)

logger = logging.getLogger(__name__)

################################################################################
### Schema constants
################################################################################

# The catalog schema is per-library and lives in config/library-schema.yml,
# loaded via src/schema.py. Every function below also takes an explicit `schema`
# argument that defaults to the classical schema; the module-level names here
# are the classical schema, kept for callers and tests that import them directly.
# `to_snake_case` is re-exported from src/schema.py for the same reason.
CLASSICAL_SCHEMA = get_schema('classical')

CATALOG_FIELDS = list(CLASSICAL_SCHEMA.catalog_field_names)
UNIQUE_WORK_FIELDS = list(CLASSICAL_SCHEMA.unique_tabs['Unique Works'].fields)

# Shown in a single-column unique-value list (a one-field or 'combine' tab)
# for the tracks whose tag is missing or empty, so an untagged file stays
# visible instead of turning into a blank row.
NONE_PLACEHOLDER = '(none)'

MISSING_CHECKSUM_REPORT_FILENAME = 'missing_checksums.csv'
MISSING_CHECKSUM_REPORT_HEADER = ['Path', 'Status', 'New Audio MD5', 'Reason']

DUPLICATE_REPORT_FILENAME = 'duplicates.csv'
DUPLICATE_REPORT_HEADER = ['Audio MD5', 'Path', 'Status']

# meta table key that records which library type a database was built for.
LIBRARY_TYPE_META_KEY = 'library_type'

################################################################################
### Define functions
################################################################################

def get_all_tag_values(audio, *keys):
    """
    Return every value of the first present tag among keys, joined with '; '.

    Each value is stripped and NFC-normalized; empties are dropped. Returns
    None if none of the keys are present with a non-empty value.
    """
    if audio.tags is None:
        return None
    lower_map = {key.lower(): key for key in audio.tags.keys()}
    for key in keys:
        actual = lower_map.get(key.lower())
        if actual is None:
            continue
        values = [
            normalize_nfc(str(value).strip())
            for value in (audio.tags.get(actual) or [])
            if str(value).strip()
        ]
        if values:
            return '; '.join(values)
    return None

def build_track_row(path, schema=CLASSICAL_SCHEMA):
    """
    Read a track's audio checksum and canonical tags directly off the file.

    Args:
        path (str): Path to a FLAC file.
        schema (LibrarySchema): Which library's fields to read.

    Returns:
        dict: Keys are schema.track_columns minus 'last_seen' (added later, per run).

    Raises:
        Exception: If the file cannot be opened as a FLAC file.
    """
    audio = FLAC(path)
    row = {
        'audio_md5': get_audio_md5(audio),
        'path': path,
    }
    for display_name in schema.catalog_field_names:
        column = schema.field_column_map[display_name]
        keys = schema.catalog_read_keys[display_name]
        if display_name in schema.multivalue_fields:
            row[column] = get_all_tag_values(audio, *keys)
        else:
            row[column] = get_tag(audio, *keys)
    return row

def scan_tracks(track_paths, schema=CLASSICAL_SCHEMA):
    """
    Build a catalog row for every track, tallying missing checksums and unreadable files.

    Args:
        track_paths (list): Paths to FLAC files to scan.
        schema (LibrarySchema): Which library's fields to read.

    Returns:
        tuple: (rows, missing_checksum_count, skipped_unreadable)
            rows (list): One dict per readable file, including missing-checksum files.
            missing_checksum_count (int): How many of rows have a missing checksum.
            skipped_unreadable (list): Paths that could not be opened as FLAC files.
    """
    rows = []
    missing_checksum_count = 0
    skipped_unreadable = []
    for index, path in enumerate(tqdm(track_paths, desc="Cataloging tracks"), start=1):
        # The milestone check lives in `finally` so it still runs even when
        # an unreadable file takes the `continue` below.
        try:
            try:
                row = build_track_row(path, schema)
            except Exception:
                skipped_unreadable.append(path)
                continue
            if is_missing_checksum(row['audio_md5']):
                missing_checksum_count += 1
            rows.append(row)
        finally:
            if index % TRACK_MILESTONE_INTERVAL == 0:
                logger.info(f"Scanned {index} of {len(track_paths)} tracks...")
    return rows, missing_checksum_count, skipped_unreadable

def repair_missing_checksum_tracks(rows):
    """
    Attempt to repair every row whose audio checksum is missing.

    Repaired rows have their 'audio_md5' updated in place (rows holds the
    same dicts later passed to upsert_tracks), so a repaired track gets its
    own catalog row instead of collapsing onto the shared missing-checksum
    key. Rows that fail to repair are left untouched, falling back to
    today's collapsing behavior.

    Args:
        rows (list): Rows from scan_tracks.

    Returns:
        list: One report dict per missing-checksum row encountered, with
            keys 'path', 'status' ('repaired' or 'failed'), 'new_audio_md5',
            and 'reason'.
    """
    missing_checksum_rows = [row for row in rows if is_missing_checksum(row['audio_md5'])]
    if not missing_checksum_rows:
        return []

    report = []
    repaired_count = 0
    failed_count = 0
    total = len(missing_checksum_rows)
    for index, row in enumerate(tqdm(missing_checksum_rows, desc="Repairing missing checksums"), start=1):
        new_md5, error = repair_missing_checksum(row['path'])
        if new_md5:
            row['audio_md5'] = new_md5
            report.append({
                'path': row['path'], 'status': 'repaired',
                'new_audio_md5': new_md5, 'reason': '',
            })
            repaired_count += 1
        else:
            report.append({
                'path': row['path'], 'status': 'failed',
                'new_audio_md5': '', 'reason': error,
            })
            failed_count += 1
        if index % TRACK_MILESTONE_INTERVAL == 0:
            logger.info(f"Repaired {index} of {total} so far ({repaired_count} repaired, {failed_count} failed)...")
    return report

def write_missing_checksum_report(report, csv_path):
    """Write one row per missing-checksum file encountered, with repair status."""
    with open(csv_path, 'w', newline='', encoding='utf-8-sig') as csvfile:
        writer = csv.writer(csvfile)
        writer.writerow(MISSING_CHECKSUM_REPORT_HEADER)
        for entry in report:
            writer.writerow([entry['path'], entry['status'], entry['new_audio_md5'], entry['reason']])

def find_duplicate_tracks(rows):
    """
    Group rows by audio_md5 and report any group with more than one path:
    tracks whose audio content is identical, which upsert_tracks collapses
    onto a single catalog row (the last path scanned in each group, since
    that's the order rows are applied in via ON CONFLICT DO UPDATE).

    Rows still on the missing-checksum key are excluded here -- that
    collision is a different, already-reported situation (repair failed),
    not genuine duplicate audio content.

    Args:
        rows (list): Rows from scan_tracks/repair_missing_checksum_tracks.

    Returns:
        list: One report dict per path involved in a duplicate-audio group,
            with keys 'audio_md5', 'path', and 'status' ('kept' for the
            path that survives in the catalog, 'shadowed' for the rest).
    """
    by_md5 = {}
    for row in rows:
        if is_missing_checksum(row['audio_md5']):
            continue
        by_md5.setdefault(row['audio_md5'], []).append(row['path'])

    report = []
    for audio_md5, paths in by_md5.items():
        if len(paths) < 2:
            continue
        for path in paths[:-1]:
            report.append({'audio_md5': audio_md5, 'path': path, 'status': 'shadowed'})
        report.append({'audio_md5': audio_md5, 'path': paths[-1], 'status': 'kept'})
    return report

def write_duplicate_report(report, csv_path):
    """Write one row per path involved in a duplicate-audio group, with its status."""
    with open(csv_path, 'w', newline='', encoding='utf-8-sig') as csvfile:
        writer = csv.writer(csvfile)
        writer.writerow(DUPLICATE_REPORT_HEADER)
        for entry in report:
            writer.writerow([entry['audio_md5'], entry['path'], entry['status']])

def existing_table_columns(conn, table):
    """Return the column names of an existing table, or [] if it does not exist."""
    cursor = conn.execute(f"PRAGMA table_info({table})")
    return [row[1] for row in cursor.fetchall()]

def ensure_library_type(conn, schema=CLASSICAL_SCHEMA):
    """
    Guard against pointing one library's catalog at another library's database.

    Records the library type in a small `meta` table on first use. Raises
    ValueError if the database was already built for a different library type,
    detected either from the recorded meta value or from a tracks-table column
    set that does not match this schema.

    Args:
        conn (sqlite3.Connection): Open connection to the catalog database.
        schema (LibrarySchema): The schema for this run's --library-type.

    Raises:
        ValueError: If the database belongs to a different library type.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL)"
    )

    existing_columns = existing_table_columns(conn, 'tracks')
    if existing_columns and existing_columns != list(schema.track_columns):
        raise ValueError(
            f"This database's tracks table does not match the '{schema.library_type}' "
            "schema; it was built for a different --library-type. Use a separate --db file "
            "per library."
        )

    row = conn.execute(
        "SELECT value FROM meta WHERE key = ?", (LIBRARY_TYPE_META_KEY,)
    ).fetchone()
    if row is not None and row[0] != schema.library_type:
        raise ValueError(
            f"This database was built for --library-type {row[0]}, not "
            f"{schema.library_type}. Use a separate --db file per library."
        )
    if row is None:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?)",
            (LIBRARY_TYPE_META_KEY, schema.library_type),
        )
    conn.commit()

def create_tracks_table(conn, schema=CLASSICAL_SCHEMA):
    """Create the tracks table for this library's schema if it doesn't already exist."""
    columns_sql = ',\n            '.join(f"{column} TEXT" for column in schema.track_columns[3:])
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS tracks (
            audio_md5 TEXT PRIMARY KEY NOT NULL,
            path TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            {columns_sql}
        )
    """)
    conn.commit()

def upsert_tracks(conn, rows, run_timestamp, schema=CLASSICAL_SCHEMA):
    """
    Insert or update one row per track, stamping last_seen with the current run's timestamp.

    Args:
        conn (sqlite3.Connection): Open connection to the catalog database.
        rows (list): Dicts from build_track_row/scan_tracks (without 'last_seen').
        run_timestamp (str): ISO 8601 timestamp for this run, stamped onto every row.
        schema (LibrarySchema): Which library's columns the rows carry.
    """
    if not rows:
        return
    for row in rows:
        row['last_seen'] = run_timestamp
    track_columns = list(schema.track_columns)
    placeholders = ', '.join(f":{column}" for column in track_columns)
    update_clause = ', '.join(
        f"{column} = excluded.{column}" for column in track_columns if column != 'audio_md5'
    )
    conn.executemany(f"""
        INSERT INTO tracks ({', '.join(track_columns)})
        VALUES ({placeholders})
        ON CONFLICT(audio_md5) DO UPDATE SET {update_clause}
    """, rows)
    conn.commit()

def prune_stale_tracks(conn, run_timestamp):
    """
    Remove rows not touched by the current run (i.e. not found in this scan).

    Args:
        conn (sqlite3.Connection): Open connection to the catalog database.
        run_timestamp (str): The current run's timestamp; rows with any other
            last_seen value were not seen in this scan.

    Returns:
        int: Number of rows removed.
    """
    cursor = conn.execute("DELETE FROM tracks WHERE last_seen != ?", (run_timestamp,))
    conn.commit()
    return cursor.rowcount

def normalize_db_path(db_path):
    """Ensure a catalog database path ends in .db, appending it if the caller gave a bare filename."""
    return db_path if db_path.lower().endswith('.db') else db_path + '.db'

def xlsx_path_for_db(db_path):
    """Derive the XLSX catalog export path that sits alongside a given database path."""
    return os.path.splitext(db_path)[0] + '.xlsx'

def build_tracks_dataframe(conn, schema=CLASSICAL_SCHEMA):
    """Return the full contents of the tracks table as a DataFrame, using display-style headers."""
    header = ['Audio MD5', 'Path', 'Last Seen'] + list(schema.catalog_field_names)
    cursor = conn.execute(f"SELECT {', '.join(schema.track_columns)} FROM tracks ORDER BY path")
    return pd.DataFrame(cursor.fetchall(), columns=header)

def _split_multivalue(value):
    """Split a '; '-joined tag value into its parts; a non-string becomes a one-item list."""
    if not isinstance(value, str):
        return [value]
    parts = [part.strip() for part in value.split(';') if part.strip()]
    return parts or [None]

def build_unique_dataframe(conn, field_names, field_column_map, multivalue_fields=frozenset()):
    """
    Return one row per unique combination of the given display fields in the tracks table.

    A field in multivalue_fields holds a '; '-joined list on disk; it is split
    so each element gets its own row (e.g. a two-artist track contributes one
    row per artist).
    """
    field_names = list(field_names)
    columns = [field_column_map[name] for name in field_names]
    exploding = [name for name in field_names if name in multivalue_fields]

    if not exploding:
        cursor = conn.execute(
            f"SELECT DISTINCT {', '.join(columns)} FROM tracks "
            f"ORDER BY {', '.join(columns)}"
        )
        df = pd.DataFrame(cursor.fetchall(), columns=field_names)
        if len(field_names) == 1:
            # A single-field list reports the distinct values of one tag;
            # a missing/empty tag shows as NONE_PLACEHOLDER rather than a
            # blank row (a multi-field 'Unique Works' tuple keeps blanks).
            column = field_names[0]
            df[column] = df[column].map(
                lambda value: NONE_PLACEHOLDER
                if value is None or str(value).strip() == '' else value
            )
            df = df.drop_duplicates().sort_values(
                by=column, key=lambda col: col.map(str.lower)
            ).reset_index(drop=True)
        return df

    cursor = conn.execute(f"SELECT DISTINCT {', '.join(columns)} FROM tracks")
    df = pd.DataFrame(cursor.fetchall(), columns=field_names)
    for name in exploding:
        df[name] = df[name].map(_split_multivalue)
        df = df.explode(name)
    df = df.drop_duplicates()
    df = df.sort_values(
        by=field_names,
        key=lambda col: col.map(lambda value: '' if value is None else value),
    ).reset_index(drop=True)
    return df

def build_unique_works_dataframe(conn, schema=CLASSICAL_SCHEMA):
    """Return the classical 'Unique Works' tab: one row per unique work tuple."""
    return build_unique_dataframe(
        conn, schema.unique_tabs['Unique Works'].fields, schema.field_column_map,
        schema.multivalue_fields,
    )

def build_combined_unique_dataframe(conn, fields, column_name, field_column_map,
                                    multivalue_fields=frozenset()):
    """
    Return a one-column DataFrame pooling every distinct value across `fields`.

    Each field's column is read; a multi-value field (a '; '-joined list on
    disk) is split so each element counts on its own. The values from every
    field are then unioned, de-duplicated, and sorted case-insensitively. A
    track with no value in any of `fields` contributes NONE_PLACEHOLDER, so
    an untagged file stays visible. Used for a 'combine' summary tab such as
    popular's 'Unique Artists', which pools the ARTIST and ALBUMARTIST tags
    into one list of artist names.
    """
    columns = [field_column_map[name] for name in fields]
    values = set()
    saw_empty = False
    for stored_row in conn.execute(f"SELECT DISTINCT {', '.join(columns)} FROM tracks"):
        row_values = [
            str(part).strip()
            for name, stored in zip(fields, stored_row)
            for part in (_split_multivalue(stored) if name in multivalue_fields else [stored])
            if part is not None and str(part).strip()
        ]
        if row_values:
            values.update(row_values)
        else:
            saw_empty = True
    if saw_empty:
        values.add(NONE_PLACEHOLDER)
    return pd.DataFrame({column_name: sorted(values, key=str.lower)})

def build_unique_tab_dataframe(conn, tab, schema):
    """Build one summary tab's DataFrame from its schema UniqueTab spec."""
    if tab.combine:
        return build_combined_unique_dataframe(
            conn, tab.fields, tab.column, schema.field_column_map,
            schema.multivalue_fields,
        )
    return build_unique_dataframe(
        conn, tab.fields, schema.field_column_map, schema.multivalue_fields,
    )

def write_catalog_workbook(tracks_df, unique_dfs, xlsx_path):
    """
    Write the per-track 'Tracks' tab followed by each summary tab.

    Args:
        tracks_df (pd.DataFrame): The full tracks table.
        unique_dfs (list): (sheet_name, DataFrame) pairs for the summary tabs.
        xlsx_path (str): Output workbook path.
    """
    with pd.ExcelWriter(xlsx_path, engine='xlsxwriter') as writer:
        tracks_df.to_excel(writer, sheet_name='Tracks', index=False)
        for sheet_name, df in unique_dfs:
            df.to_excel(writer, sheet_name=sheet_name, index=False)

################################################################################
### Define run function
################################################################################

def run(args):
    """
    Scan a music directory and build/update a SQLite database and XLSX catalog of its tracks.

    Args:
        args (argparse.Namespace): Parsed arguments with dir, db, prune, and
            library_type. The XLSX export path is derived from db via
            xlsx_path_for_db.
    """
    schema = get_schema(getattr(args, 'library_type', 'classical'))
    run_timestamp = datetime.now().isoformat()
    track_paths = find_flac_files(args.dir)
    if not track_paths:
        raise ValueError("No FLAC files found in the specified directory.")
    logger.info(f"Found {len(track_paths)} FLAC file(s).")
    rows, missing_checksum_count, skipped_unreadable = scan_tracks(track_paths, schema)

    if missing_checksum_count:
        logger.info(f"{missing_checksum_count} file(s) are missing an audio checksum. Repairing them now...")
    missing_checksum_report = repair_missing_checksum_tracks(rows)

    duplicate_report = find_duplicate_tracks(rows)

    logger.info(f"Writing {len(rows)} track(s) to catalog...")
    db_path = normalize_db_path(args.db)
    xlsx_path = xlsx_path_for_db(db_path)
    conn = sqlite3.connect(db_path)
    ensure_library_type(conn, schema)
    create_tracks_table(conn, schema)
    upsert_tracks(conn, rows, run_timestamp, schema)
    pruned = prune_stale_tracks(conn, run_timestamp) if args.prune else 0
    tracks_df = build_tracks_dataframe(conn, schema)
    unique_dfs = [
        (sheet_name, build_unique_tab_dataframe(conn, tab, schema))
        for sheet_name, tab in schema.unique_tabs.items()
    ]
    total = conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
    conn.close()
    write_catalog_workbook(tracks_df, unique_dfs, xlsx_path)
    logger.info("Catalog written.")

    output_dir = os.path.dirname(db_path) or '.'

    missing_checksum_report_path = os.path.join(output_dir, MISSING_CHECKSUM_REPORT_FILENAME)
    if missing_checksum_report:
        write_missing_checksum_report(missing_checksum_report, missing_checksum_report_path)
    elif os.path.isfile(missing_checksum_report_path):
        os.remove(missing_checksum_report_path)  # clear a stale report from a previous run

    duplicate_report_path = os.path.join(output_dir, DUPLICATE_REPORT_FILENAME)
    if duplicate_report:
        write_duplicate_report(duplicate_report, duplicate_report_path)
    elif os.path.isfile(duplicate_report_path):
        os.remove(duplicate_report_path)  # clear a stale report from a previous run

    logger.info(f"Scanned {len(track_paths)} FLAC file(s); catalogued {len(rows)}.")
    if missing_checksum_report:
        repaired = sum(1 for r in missing_checksum_report if r['status'] == 'repaired')
        failed = sum(1 for r in missing_checksum_report if r['status'] == 'failed')
        logger.info(f"{len(missing_checksum_report)} file(s) were missing an audio checksum.")
        if repaired:
            logger.info(f"  {repaired} were repaired: the real checksum was written into the file and used in the catalog.")
        if failed:
            logger.warning(
                f"  {failed} could not be repaired and are still catalogued under the shared "
                "missing-checksum key, so they may share one row with each other."
            )
        logger.info(f"  Details for every file: {missing_checksum_report_path}")
    if duplicate_report:
        shadowed = sum(1 for r in duplicate_report if r['status'] == 'shadowed')
        groups = len({r['audio_md5'] for r in duplicate_report})
        logger.info(
            f"{shadowed} file(s) have identical audio to another file already in the catalog "
            f"({groups} group(s) of duplicates); only the most recently scanned file in each "
            "group is kept."
        )
        logger.info(f"  Details for every file: {duplicate_report_path}")
    if skipped_unreadable:
        logger.warning(f"{len(skipped_unreadable)} file(s) could not be read and were skipped:")
        for path in skipped_unreadable:
            logger.warning(f"  {path}")
    if args.prune:
        logger.info(f"Pruned {pruned} stale row(s) not seen in this scan.")
    logger.info(f"Catalog now contains {total} track(s). Database: {db_path}  XLSX: {xlsx_path}")
