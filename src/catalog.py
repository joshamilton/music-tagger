################################################################################
### catalog.py
### Copyright (c) 2026, Joshua J Hamilton
### This utility program builds and maintains a persistent database of every
### track in a music library -- FLAC files in a lossless library, MP3 files in
### a lossy one (--library-format) -- keyed on a hash of the track's audio
### (not its file path, which this codebase routinely renames). A FLAC's hash
### is the checksum stored in the file; an MP3's is computed from its audio
### bytes and kept in the database, so a file that has not changed is not
### hashed again. It reads canonical tags directly off already-tagged files
### and writes both a SQLite database and an XLSX export on every run.
################################################################################

################################################################################
### Import packages
################################################################################
import argparse
import csv
import logging
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Optional

import pandas as pd
import xlsxwriter
from mutagen.flac import FLAC
from tqdm import tqdm

from audio_backend import MP3_FORMAT, MP3Audio, format_for_path, mp3_audio_md5
from popular import find_library_root
from schema import (
    LibraryFormat,
    LibrarySchema,
    UniqueTab,
    get_schema,
    resolve_library_format,
    to_snake_case,
)
from utils import (
    TRACK_MILESTONE_INTERVAL,
    find_audio_files,
    get_all_tag_values,
    get_audio_md5,
    get_tag,
    is_missing_checksum,
    normalize_nfc,
    repair_missing_checksum,
    run_in_pool,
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

# Report file names, written to --output-dir. Each starts with the tool's
# name, so several tools can write reports to the same library root.
MISSING_CHECKSUM_REPORT_FILENAME = 'catalog_missing_checksums.csv'
MISSING_CHECKSUM_REPORT_HEADER = ['Path', 'Status', 'New Audio MD5', 'Reason']

MISSING_VALUE_REPORT_FILENAME = 'catalog_missing_values.csv'
MISSING_VALUE_REPORT_HEADER = ['Path', 'Field', 'Problem']

# meta table keys that record which library type, and which copy of the
# library (--library-format), a database was built for.
LIBRARY_TYPE_META_KEY = 'library_type'
LIBRARY_FORMAT_META_KEY = 'library_format'

# How many MP3 checksums to collect before saving them to the database, so
# an interrupted first run over a large library keeps most of its work.
IDENTITY_CACHE_SAVE_EVERY = 1000

################################################################################
### Define types
################################################################################

@dataclass(frozen=True)
class FileIdentity:
    """
    What catalog knows about an MP3 file between runs: its size and
    modification time when its audio was hashed, and the hash. A file whose
    size and modification time are unchanged is not hashed again.

    Attributes:
        size: File size in bytes.
        mtime_ns: Modification time, in nanoseconds.
        audio_md5: mp3_audio_md5 of the file.
    """
    size: int
    mtime_ns: int
    audio_md5: str


@dataclass
class ScanResult:
    """
    What scan_tracks found.

    Attributes:
        rows: One catalog row per readable file, sorted by path.
        missing_checksum_count: How many rows have the all-zero FLAC
            checksum.
        skipped_unreadable: Paths that could not be read.
        identities: MP3 only: path -> FileIdentity for every MP3 read.
        hashed_count: MP3 only: how many files had their audio hashed this
            run (the rest reused a stored checksum).
    """
    rows: list[dict[str, Any]]
    missing_checksum_count: int
    skipped_unreadable: list[str]
    identities: dict[str, FileIdentity]
    hashed_count: int

################################################################################
### Define functions
################################################################################

def build_track_row(
    path: str, schema: LibrarySchema = CLASSICAL_SCHEMA, audio_md5: Optional[str] = None
) -> dict[str, Any]:
    """
    Read a track's audio checksum and canonical tags directly off the file.
    A FLAC's checksum is the one stored in the file. An MP3's is audio_md5
    when given (a stored checksum for an unchanged file), else computed from
    its audio bytes with mp3_audio_md5.

    Args:
        path: Path to a FLAC or MP3 file.
        schema: Which library's fields to read.
        audio_md5: MP3 only: a known checksum, so the audio is not hashed.

    Returns:
        Keys are schema.track_columns minus 'last_seen' (added later, per run).

    Raises:
        Exception: If the file cannot be opened.
    """
    if format_for_path(path) == MP3_FORMAT:
        audio = MP3Audio(path)
        checksum = audio_md5 or mp3_audio_md5(path)
    else:
        audio = FLAC(path)
        checksum = get_audio_md5(audio)
    row = {
        'audio_md5': checksum,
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

def _read_track(
    path: str, schema: LibrarySchema, identity_cache: dict[str, FileIdentity]
) -> tuple[str, Optional[dict[str, Any]], Optional[FileIdentity], bool]:
    """
    Read one track for scan_tracks. Never raises. Self-describing (carries
    its own path), since threaded results come back in completion order.

    Args:
        path: Path to a FLAC or MP3 file.
        schema: Which library's fields to read.
        identity_cache: MP3 only: stored identities by path. A file whose
            size and modification time match its entry reuses the stored
            checksum.

    Returns:
        (path, row, identity, hashed): row is None if the file could not be
        read; identity is the MP3's FileIdentity (None for FLAC); hashed is
        True if the MP3's audio was hashed this run.
    """
    try:
        if format_for_path(path) != MP3_FORMAT:
            return path, build_track_row(path, schema), None, False
        stat = os.stat(path)
        # The cache holds NFC paths (see save_identities); a path walked on the
        # macOS view of the share can be NFD.
        cached = identity_cache.get(normalize_nfc(path))
        known_md5 = None
        if cached is not None and (cached.size, cached.mtime_ns) == (stat.st_size, stat.st_mtime_ns):
            known_md5 = cached.audio_md5
        row = build_track_row(path, schema, audio_md5=known_md5)
        identity = FileIdentity(stat.st_size, stat.st_mtime_ns, row['audio_md5'])
        return path, row, identity, known_md5 is None
    except Exception:
        return path, None, None, False


def scan_tracks(
    track_paths: list[str],
    schema: LibrarySchema = CLASSICAL_SCHEMA,
    jobs: int = 1,
    identity_cache: Optional[dict[str, FileIdentity]] = None,
    on_identity: Optional[Callable[[str, FileIdentity], None]] = None,
) -> ScanResult:
    """
    Build a catalog row for every track, tallying missing checksums and
    unreadable files. Files are read on a thread pool (jobs).

    Args:
        track_paths: Paths to FLAC or MP3 files to scan.
        schema: Which library's fields to read.
        jobs: Worker threads; see utils.run_in_pool.
        identity_cache: MP3 only: stored identities by path (see
            _read_track). None or empty hashes every MP3.
        on_identity: MP3 only: called in the calling thread with each
            MP3's path and FileIdentity as soon as it is read, so the
            caller can save them as the scan goes.

    Returns:
        The rows (sorted by path), counts, unreadable paths, and MP3 identities.
    """
    cache = identity_cache or {}

    def _on_result(result: tuple[str, Optional[dict[str, Any]], Optional[FileIdentity], bool]) -> None:
        """Hand each MP3's identity to on_identity as it completes."""
        path, row, identity, _hashed = result
        if on_identity is not None and row is not None and identity is not None:
            on_identity(path, identity)

    results = run_in_pool(
        track_paths, lambda path: _read_track(path, schema, cache),
        jobs=jobs, desc="Cataloging tracks", unit="file",
        milestone_every=TRACK_MILESTONE_INTERVAL, milestone_logger=logger,
        on_result=_on_result,
    )

    rows = []
    skipped_unreadable = []
    identities = {}
    hashed_count = 0
    for path, row, identity, hashed in sorted(results, key=lambda result: result[0]):
        if row is None:
            skipped_unreadable.append(path)
            continue
        rows.append(row)
        if identity is not None:
            identities[path] = identity
            hashed_count += int(hashed)
    missing_checksum_count = sum(1 for row in rows if is_missing_checksum(row['audio_md5']))
    return ScanResult(rows, missing_checksum_count, skipped_unreadable, identities, hashed_count)

def repair_missing_checksum_tracks(rows: list[dict[str, Any]]) -> list[dict[str, str]]:
    """
    Attempt to repair every row whose audio checksum is missing.

    Repaired rows have their 'audio_md5' updated in place (rows holds the
    same dicts later passed to upsert_tracks). Rows that fail to repair are
    left untouched and keep the all-zero checksum.

    Args:
        rows: Rows from scan_tracks.

    Returns:
        One report dict per missing-checksum row encountered, with keys
        'path', 'status' ('repaired' or 'failed'), 'new_audio_md5', and
        'reason'.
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

def write_missing_checksum_report(report: list[dict[str, str]], csv_path: str) -> None:
    """
    Write one row per missing-checksum file encountered, with repair status.

    Args:
        report: Entries from repair_missing_checksum_tracks.
        csv_path: Where to write the CSV.
    """
    with open(csv_path, 'w', newline='', encoding='utf-8-sig') as csvfile:
        writer = csv.writer(csvfile)
        writer.writerow(MISSING_CHECKSUM_REPORT_HEADER)
        for entry in report:
            writer.writerow([entry['path'], entry['status'], entry['new_audio_md5'], entry['reason']])

def find_missing_values(
    rows: list[dict[str, Any]], schema: LibrarySchema = CLASSICAL_SCHEMA
) -> list[dict[str, str]]:
    """
    Find tracks with a missing or blank value in a field that a single-field
    summary tab lists (for popular: Genre, Date, Album, Title). Such a track
    shows as NONE_PLACEHOLDER in its tab. Fields of multi-field and 'combine'
    tabs are skipped, because a blank there is expected.

    Args:
        rows: Rows from scan_tracks.
        schema: Which library's tabs and columns to check.

    Returns:
        One dict per track and field, with keys 'path', 'field', and 'problem'.
    """
    fields = [
        tab.fields[0] for tab in schema.unique_tabs.values()
        if not tab.combine and len(tab.fields) == 1
    ]
    report = []
    for row in rows:
        for field in fields:
            value = row[schema.field_column_map[field]]
            parts = value if isinstance(value, (list, tuple)) else [value]
            if not any(part is not None and str(part).strip() for part in parts):
                report.append({'path': row['path'], 'field': field, 'problem': 'missing'})
    return report

def write_missing_value_report(report: list[dict[str, str]], csv_path: str) -> None:
    """
    Write one row per track and field with a missing or blank value.

    Args:
        report: Entries from find_missing_values.
        csv_path: Where to write the CSV.
    """
    with open(csv_path, 'w', newline='', encoding='utf-8-sig') as csvfile:
        writer = csv.writer(csvfile)
        writer.writerow(MISSING_VALUE_REPORT_HEADER)
        for entry in report:
            writer.writerow([entry['path'], entry['field'], entry['problem']])

def existing_table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    """
    Return the column names of an existing table, or [] if it does not exist.

    Args:
        conn: Open connection to the catalog database.
        table: Table name.

    Returns:
        The table's column names.
    """
    cursor = conn.execute(f"PRAGMA table_info({table})")
    return [row[1] for row in cursor.fetchall()]

def ensure_library_type(conn: sqlite3.Connection, schema: LibrarySchema = CLASSICAL_SCHEMA) -> None:
    """
    Guard against pointing one library's catalog at another library's database.

    Records the library type in a small `meta` table on first use. Raises
    ValueError if the database was already built for a different library type,
    detected either from the recorded meta value or from a tracks-table column
    set that does not match this schema.

    Args:
        conn: Open connection to the catalog database.
        schema: The schema for this run's --library-type.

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

def ensure_library_format(conn: sqlite3.Connection, library_format: LibraryFormat) -> None:
    """
    Guard against pointing a Lossy catalog at a Lossless database, or the
    reverse. Records the copy of the library (--library-format) in the
    `meta` table on first use, and refuses a run with the other value.

    A database made before this was recorded has no value yet. If it
    already holds tracks, the extension of one track's path must match
    this copy's audio files (.flac or .mp3) before the value is recorded.

    Args:
        conn: Open connection to the catalog database; the meta table
            must exist (ensure_library_type creates it).
        library_format: The copy of the library this run catalogs.

    Raises:
        ValueError: If the database belongs to the other copy.
    """
    row = conn.execute(
        "SELECT value FROM meta WHERE key = ?", (LIBRARY_FORMAT_META_KEY,)
    ).fetchone()
    if row is not None:
        if row[0] != library_format.name:
            raise ValueError(
                f"This database was built for --library-format {row[0]}, not "
                f"{library_format.name}. Use a separate --db file for each copy of the library."
            )
        return

    if existing_table_columns(conn, 'tracks'):
        sample = conn.execute("SELECT path FROM tracks LIMIT 1").fetchone()
        if sample is not None and not sample[0].lower().endswith(library_format.audio_extension):
            raise ValueError(
                f"This database holds tracks such as {sample[0]}, not "
                f"{library_format.audio_extension} files, so it is not a "
                f"--library-format {library_format.name} database. Use a separate --db "
                "file for each copy of the library."
            )
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?)",
        (LIBRARY_FORMAT_META_KEY, library_format.name),
    )
    conn.commit()

def create_identity_cache_table(conn: sqlite3.Connection) -> None:
    """
    Create the identity_cache table if it doesn't already exist: one row per
    MP3 path with its size, modification time, audio checksum, and the last
    run that saw it. It is a separate table, so the tracks table's columns
    never change.

    Args:
        conn: Open connection to the catalog database.
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS identity_cache (
            path TEXT PRIMARY KEY NOT NULL,
            size INTEGER NOT NULL,
            mtime_ns INTEGER NOT NULL,
            audio_md5 TEXT NOT NULL,
            last_seen TEXT NOT NULL
        )
    """)
    conn.commit()

def load_identity_cache(conn: sqlite3.Connection) -> dict[str, FileIdentity]:
    """
    Read every stored MP3 identity.

    Args:
        conn: Open connection to the catalog database.

    Returns:
        Path -> FileIdentity.
    """
    return {
        path: FileIdentity(size, mtime_ns, audio_md5)
        for path, size, mtime_ns, audio_md5 in conn.execute(
            "SELECT path, size, mtime_ns, audio_md5 FROM identity_cache"
        )
    }

def save_identities(
    conn: sqlite3.Connection, entries: list[tuple[str, FileIdentity]], run_timestamp: str
) -> None:
    """
    Insert or update stored MP3 identities, stamping each with this run.

    Args:
        conn: Open connection to the catalog database.
        entries: (path, FileIdentity) pairs.
        run_timestamp: This run's timestamp.
    """
    if not entries:
        return
    conn.executemany("""
        INSERT INTO identity_cache (path, size, mtime_ns, audio_md5, last_seen)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(path) DO UPDATE SET
            size = excluded.size, mtime_ns = excluded.mtime_ns,
            audio_md5 = excluded.audio_md5, last_seen = excluded.last_seen
    """, [
        (normalize_nfc(path), identity.size, identity.mtime_ns, identity.audio_md5, run_timestamp)
        for path, identity in entries
    ])
    conn.commit()

def prune_identity_cache(conn: sqlite3.Connection, run_timestamp: str) -> int:
    """
    Remove stored identities for MP3s not seen in this run.

    Args:
        conn: Open connection to the catalog database.
        run_timestamp: This run's timestamp.

    Returns:
        Number of entries removed.
    """
    cursor = conn.execute("DELETE FROM identity_cache WHERE last_seen != ?", (run_timestamp,))
    conn.commit()
    return cursor.rowcount

class IdentityCacheWriter:
    """
    Collects MP3 identities during a scan and saves them in batches, so an
    interrupted run keeps the checksums it already computed. Used from the
    calling thread only (scan_tracks' on_identity), like the connection.
    """

    def __init__(
        self, conn: sqlite3.Connection, run_timestamp: str,
        batch_size: int = IDENTITY_CACHE_SAVE_EVERY,
    ) -> None:
        """
        Args:
            conn: Open connection to the catalog database.
            run_timestamp: This run's timestamp.
            batch_size: How many identities to collect before saving.
        """
        self.conn = conn
        self.run_timestamp = run_timestamp
        self.batch_size = batch_size
        self.pending: list[tuple[str, FileIdentity]] = []

    def add(self, path: str, identity: FileIdentity) -> None:
        """
        Collect one identity, saving the batch when it is full.

        Args:
            path: The MP3's path.
            identity: Its identity.
        """
        self.pending.append((path, identity))
        if len(self.pending) >= self.batch_size:
            self.flush()

    def flush(self) -> None:
        """Save every collected identity."""
        save_identities(self.conn, self.pending, self.run_timestamp)
        self.pending = []

def create_tracks_table(conn: sqlite3.Connection, schema: LibrarySchema = CLASSICAL_SCHEMA) -> None:
    """
    Create the tracks table for this library's schema if it doesn't already exist.
    One row per file, keyed on path; audio_md5 has an index but is not unique.

    Args:
        conn: Open connection to the catalog database.
        schema: Which library's columns the table holds.
    """
    columns_sql = ',\n            '.join(f"{column} TEXT" for column in schema.track_columns[3:])
    conn.execute(f"""
        CREATE TABLE IF NOT EXISTS tracks (
            audio_md5 TEXT NOT NULL,
            path TEXT PRIMARY KEY NOT NULL,
            last_seen TEXT NOT NULL,
            {columns_sql}
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS tracks_audio_md5 ON tracks (audio_md5)")
    conn.commit()

def upsert_tracks(
    conn: sqlite3.Connection,
    rows: list[dict[str, Any]],
    run_timestamp: str,
    schema: LibrarySchema = CLASSICAL_SCHEMA,
) -> None:
    """
    Insert or update one row per file (keyed on path), stamping last_seen with the current run's timestamp.

    Args:
        conn: Open connection to the catalog database.
        rows: Dicts from build_track_row/scan_tracks (without 'last_seen').
        run_timestamp: ISO 8601 timestamp for this run, stamped onto every row.
        schema: Which library's columns the rows carry.
    """
    if not rows:
        return
    for row in rows:
        row['last_seen'] = run_timestamp
    track_columns = list(schema.track_columns)
    placeholders = ', '.join(f":{column}" for column in track_columns)
    update_clause = ', '.join(
        f"{column} = excluded.{column}" for column in track_columns if column != 'path'
    )
    # The database holds NFC paths whichever view of the share built it (the
    # Synology volume stores NFC; macOS shows NFD). The rows keep the path as
    # walked, because later steps open the file by it.
    db_rows = [{**row, 'path': normalize_nfc(row['path'])} for row in rows]
    conn.executemany(f"""
        INSERT INTO tracks ({', '.join(track_columns)})
        VALUES ({placeholders})
        ON CONFLICT(path) DO UPDATE SET {update_clause}
    """, db_rows)
    conn.commit()

def prune_stale_tracks(conn: sqlite3.Connection, run_timestamp: str) -> int:
    """
    Remove rows not touched by the current run (i.e. not found in this scan).

    Args:
        conn: Open connection to the catalog database.
        run_timestamp: The current run's timestamp; rows with any other
            last_seen value were not seen in this scan.

    Returns:
        Number of rows removed.
    """
    cursor = conn.execute("DELETE FROM tracks WHERE last_seen != ?", (run_timestamp,))
    conn.commit()
    return cursor.rowcount

def normalize_db_path(db_path: str) -> str:
    """
    Ensure a catalog database path ends in .db, appending it if the caller gave a bare filename.

    Args:
        db_path: The path the user gave.

    Returns:
        The path, ending in .db.
    """
    return db_path if db_path.lower().endswith('.db') else db_path + '.db'

def xlsx_path_for_db(db_path: str) -> str:
    """
    Derive the XLSX catalog export path that sits alongside a given database path.

    Args:
        db_path: Path to the catalog database.

    Returns:
        The .xlsx path next to it.
    """
    return os.path.splitext(db_path)[0] + '.xlsx'

def build_tracks_dataframe(
    conn: sqlite3.Connection, schema: LibrarySchema = CLASSICAL_SCHEMA
) -> pd.DataFrame:
    """
    Return the full contents of the tracks table as a DataFrame, using display-style headers.

    Args:
        conn: Open connection to the catalog database.
        schema: Which library's columns the table holds.

    Returns:
        One row per track, ordered by path.
    """
    header = ['Audio MD5', 'Path', 'Last Seen'] + list(schema.catalog_field_names)
    cursor = conn.execute(f"SELECT {', '.join(schema.track_columns)} FROM tracks ORDER BY path")
    return pd.DataFrame(cursor.fetchall(), columns=header)

def _split_multivalue(value: Any) -> list[Any]:
    """
    Split a '; '-joined tag value into its parts; a non-string becomes a one-item list.

    Args:
        value: A stored tag value.

    Returns:
        The parts, or [None] if the value held no text.
    """
    if not isinstance(value, str):
        return [value]
    parts = [part.strip() for part in value.split(';') if part.strip()]
    return parts or [None]

def build_unique_dataframe(
    conn: sqlite3.Connection,
    field_names: Iterable[str],
    field_column_map: dict[str, str],
    multivalue_fields: frozenset[str] = frozenset(),
) -> pd.DataFrame:
    """
    Return one row per unique combination of the given display fields in the tracks table.

    A field in multivalue_fields holds a '; '-joined list on disk; it is split
    so each element gets its own row (e.g. a two-artist track contributes one
    row per artist).

    Args:
        conn: Open connection to the catalog database.
        field_names: Display names of the fields to combine.
        field_column_map: Display name -> database column name.
        multivalue_fields: Display names whose stored value is a '; '-joined list.

    Returns:
        One row per unique combination.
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
            # pd.isna also catches NaN, which newer pandas uses for a missing
            # value in a text column.
            df[column] = df[column].map(
                lambda value: NONE_PLACEHOLDER
                if pd.isna(value) or str(value).strip() == '' else str(value)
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

def build_unique_works_dataframe(
    conn: sqlite3.Connection, schema: LibrarySchema = CLASSICAL_SCHEMA
) -> pd.DataFrame:
    """
    Return the classical 'Unique Works' tab: one row per unique work tuple.

    Args:
        conn: Open connection to the catalog database.
        schema: The classical schema.

    Returns:
        The tab's rows.
    """
    return build_unique_dataframe(
        conn, schema.unique_tabs['Unique Works'].fields, schema.field_column_map,
        schema.multivalue_fields,
    )

def build_combined_unique_dataframe(
    conn: sqlite3.Connection,
    fields: list[str],
    column_name: str,
    field_column_map: dict[str, str],
    multivalue_fields: frozenset[str] = frozenset(),
) -> pd.DataFrame:
    """
    Return a one-column DataFrame pooling every distinct value across `fields`.

    Each field's column is read; a multi-value field (a '; '-joined list on
    disk) is split so each element counts on its own. The values from every
    field are then unioned, de-duplicated, and sorted case-insensitively. A
    track with no value in any of `fields` contributes NONE_PLACEHOLDER, so
    an untagged file stays visible. Used for a 'combine' summary tab such as
    popular's 'Unique Artists', which pools the ARTIST and ALBUMARTIST tags
    into one list of artist names.

    Args:
        conn: Open connection to the catalog database.
        fields: Display names of the fields to pool.
        column_name: Header of the single output column.
        field_column_map: Display name -> database column name.
        multivalue_fields: Display names whose stored value is a '; '-joined list.

    Returns:
        A one-column DataFrame of the pooled, sorted values.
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

def build_unique_tab_dataframe(
    conn: sqlite3.Connection, tab: UniqueTab, schema: LibrarySchema
) -> pd.DataFrame:
    """
    Build one summary tab's DataFrame from its schema UniqueTab spec.

    Args:
        conn: Open connection to the catalog database.
        tab: How to build the tab.
        schema: The schema the tab belongs to.

    Returns:
        The tab's rows.
    """
    if tab.combine:
        return build_combined_unique_dataframe(
            conn, tab.fields, tab.column, schema.field_column_map,
            schema.multivalue_fields,
        )
    return build_unique_dataframe(
        conn, tab.fields, schema.field_column_map, schema.multivalue_fields,
    )

def write_catalog_workbook(
    tracks_df: pd.DataFrame, unique_dfs: list[tuple[str, pd.DataFrame]], xlsx_path: str
) -> None:
    """
    Write the per-track 'Tracks' tab followed by each summary tab.

    The workbook is in low-memory mode: each row goes to a temporary file as
    it is written, instead of every cell of a large library waiting in memory
    until the file closes. A NAS with little memory otherwise swaps to disk
    and the export takes hours. This mode needs the cells written one row at
    a time, top to bottom, so the rows are written here and not with
    DataFrame.to_excel, which writes one column at a time and silently loses
    cells in this mode.

    Args:
        tracks_df: The full tracks table.
        unique_dfs: (sheet_name, DataFrame) pairs for the summary tabs.
        xlsx_path: Output workbook path.
    """
    with xlsxwriter.Workbook(xlsx_path, {'constant_memory': True}) as workbook:
        header_format = workbook.add_format({'bold': True})
        for sheet_name, df in [('Tracks', tracks_df), *unique_dfs]:
            write_dataframe_rows(workbook.add_worksheet(sheet_name), df, header_format)

def write_dataframe_rows(worksheet: Any, df: pd.DataFrame, header_format: Any) -> None:
    """
    Write a DataFrame to a worksheet one row at a time, header first. A
    missing value (None or NaN) leaves its cell blank. Text is always written
    as text, so a tag that starts with '=' or looks like a web address does
    not turn into a formula or a link.

    Args:
        worksheet: An xlsxwriter worksheet in a low-memory workbook.
        df: The rows to write.
        header_format: Format for the header row.
    """
    worksheet.write_row(0, 0, [str(column) for column in df.columns], header_format)
    for row_number, values in enumerate(df.itertuples(index=False, name=None), start=1):
        for column_number, value in enumerate(values):
            if isinstance(value, str):
                worksheet.write_string(row_number, column_number, value)
            elif value is not None and not pd.isna(value):
                worksheet.write(row_number, column_number, value)

def export_workbook(conn: sqlite3.Connection, schema: LibrarySchema, xlsx_path: str) -> None:
    """
    Build the whole XLSX catalog from the tracks table: the 'Tracks' tab and every
    summary tab of this schema. The workbook is written to a temporary file next
    to xlsx_path and then moved into place, so a failed run leaves the old
    workbook as it was.

    Args:
        conn: Open connection to the catalog database.
        schema: The schema of the library the database holds.
        xlsx_path: The workbook to write (replaced when it exists).

    Raises:
        RuntimeError: If a summary tab cannot be built.
    """
    tracks_df = build_tracks_dataframe(conn, schema)
    unique_dfs = []
    for sheet_name, tab in schema.unique_tabs.items():
        try:
            unique_dfs.append((sheet_name, build_unique_tab_dataframe(conn, tab, schema)))
        except Exception as error:
            raise RuntimeError(
                f"Could not build the '{sheet_name}' tab (fields: {', '.join(tab.fields)}): {error}"
            ) from error
    temporary_path = xlsx_path + '.tmp'
    try:
        write_catalog_workbook(tracks_df, unique_dfs, temporary_path)
        os.replace(temporary_path, xlsx_path)
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)

################################################################################
### Define run function
################################################################################

def run(args: argparse.Namespace) -> None:
    """
    Scan a music directory and build/update a SQLite database and XLSX catalog of its tracks.

    --library-format picks the files: FLAC (lossless) or MP3 (lossy). Each
    copy of a library needs its own database; the database records which
    one it holds and refuses the other. An MP3's audio checksum is stored
    in the database's identity_cache table and reused while the file's size
    and modification time are unchanged (--rehash hashes every file again).

    Args:
        args: Parsed arguments with dir, db, prune, and library_type, and
            optionally library_format, output_dir, jobs, and rehash. The
            XLSX export path is derived from db via xlsx_path_for_db.
    """
    library_type = getattr(args, 'library_type', 'classical')
    schema = get_schema(library_type)
    library_format = resolve_library_format(library_type, getattr(args, 'library_format', None))
    is_mp3 = library_format.audio_extension == MP3_FORMAT.extension
    label = library_format.audio_extension.lstrip('.').upper()
    jobs = getattr(args, 'jobs', 1) or 1
    rehash = bool(getattr(args, 'rehash', False))
    output_dir = getattr(args, 'output_dir', None) or find_library_root(args.dir, schema)
    # UTC with the offset shown, so last_seen can be compared with file times.
    run_timestamp = datetime.now(timezone.utc).isoformat()

    track_paths = find_audio_files(args.dir, library_format.audio_extension)
    if not track_paths:
        raise ValueError(f"No {label} files found in the specified directory.")
    logger.info(f"Found {len(track_paths)} {label} file(s). Reports go to {output_dir}.")

    db_path = normalize_db_path(args.db)
    xlsx_path = xlsx_path_for_db(db_path)
    conn = sqlite3.connect(db_path)
    try:
        ensure_library_type(conn, schema)
        ensure_library_format(conn, library_format)
        create_tracks_table(conn, schema)

        identity_cache: dict[str, FileIdentity] = {}
        cache_writer = None
        if is_mp3:
            create_identity_cache_table(conn)
            if rehash:
                logger.info("--rehash: hashing the audio of every MP3 file again.")
            else:
                identity_cache = load_identity_cache(conn)
            cache_writer = IdentityCacheWriter(conn, run_timestamp)

        scan = scan_tracks(
            track_paths, schema, jobs=jobs, identity_cache=identity_cache,
            on_identity=cache_writer.add if cache_writer is not None else None,
        )
        if cache_writer is not None:
            cache_writer.flush()
            logger.info(
                f"Hashed the audio of {scan.hashed_count} MP3 file(s); "
                f"{len(scan.identities) - scan.hashed_count} were unchanged and reused their stored checksum."
            )
        rows = scan.rows
        missing_checksum_count = scan.missing_checksum_count
        skipped_unreadable = scan.skipped_unreadable

        if missing_checksum_count:
            logger.info(f"{missing_checksum_count} file(s) are missing an audio checksum. Repairing them now...")
        missing_checksum_report = repair_missing_checksum_tracks(rows)

        missing_value_report = find_missing_values(rows, schema)

        # Both reports are written now, before the database and the XLSX,
        # so they exist even if a later step fails. Each report is a small list
        # that holds its own copy of the data it needs.
        missing_checksum_report_path = os.path.join(output_dir, MISSING_CHECKSUM_REPORT_FILENAME)
        missing_value_report_path = os.path.join(output_dir, MISSING_VALUE_REPORT_FILENAME)
        for report, report_path, write_report in (
            (missing_checksum_report, missing_checksum_report_path, write_missing_checksum_report),
            (missing_value_report, missing_value_report_path, write_missing_value_report),
        ):
            if report:
                write_report(report, report_path)
            elif os.path.isfile(report_path):
                os.remove(report_path)  # clear a stale report from a previous run

        scanned_count = len(track_paths)
        catalogued_count = len(rows)
        logger.info(f"Writing {catalogued_count} track(s) to catalog...")
        upsert_tracks(conn, rows, run_timestamp, schema)
        pruned = prune_stale_tracks(conn, run_timestamp) if args.prune else 0
        if args.prune and is_mp3:
            prune_identity_cache(conn, run_timestamp)
        # The database now holds every track and both reports are written,
        # so release the scan results before the memory-heavy XLSX export.
        # Keep this order: reports, then database, then release.
        del rows, scan, track_paths
        total = conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
        export_workbook(conn, schema, xlsx_path)
    finally:
        conn.close()
    logger.info("Catalog written.")

    logger.info(f"Scanned {scanned_count} {label} file(s); catalogued {catalogued_count}.")
    if missing_checksum_report:
        repaired = sum(1 for r in missing_checksum_report if r['status'] == 'repaired')
        failed = sum(1 for r in missing_checksum_report if r['status'] == 'failed')
        logger.info(f"{len(missing_checksum_report)} file(s) were missing an audio checksum.")
        if repaired:
            logger.info(f"  {repaired} were repaired: the real checksum was written into the file and used in the catalog.")
        if failed:
            logger.warning(
                f"  {failed} could not be repaired and are catalogued with the missing (all-zero) checksum."
            )
        logger.info(f"  Details for every file: {missing_checksum_report_path}")
    if missing_value_report:
        logger.warning(
            f"{len(missing_value_report)} missing value(s) in summary-tab fields "
            f"({len({r['path'] for r in missing_value_report})} track(s)); each shows as "
            f"'{NONE_PLACEHOLDER}' in its tab."
        )
        logger.info(f"  Details for every track: {missing_value_report_path}")
    if skipped_unreadable:
        logger.warning(f"{len(skipped_unreadable)} file(s) could not be read and were skipped:")
        for path in skipped_unreadable:
            logger.warning(f"  {path}")
    if args.prune:
        logger.info(f"Pruned {pruned} stale row(s) not seen in this scan.")
    logger.info(f"Catalog now contains {total} track(s). Database: {db_path}  XLSX: {xlsx_path}")
