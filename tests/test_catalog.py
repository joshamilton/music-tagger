################################################################################
### test_catalog.py
### Copyright (c) 2026, Joshua J Hamilton
################################################################################

################################################################################
### Import packages
################################################################################

import csv
import logging
import os
import sqlite3
import unicodedata
from argparse import Namespace

import pandas as pd
import pytest

from src.catalog import (
    export_workbook,
    CATALOG_FIELDS,
    MISSING_CHECKSUM_REPORT_HEADER,
    MISSING_VALUE_REPORT_HEADER,
    UNIQUE_WORK_FIELDS,
    build_track_row,
    build_unique_works_dataframe,
    create_tracks_table,
    find_missing_values,
    normalize_db_path,
    repair_missing_checksum_tracks,
    run,
    scan_tracks,
    to_snake_case,
    upsert_tracks,
    write_catalog_workbook,
    write_missing_checksum_report,
    write_missing_value_report,
    xlsx_path_for_db,
)
from src.utils import MISSING_CHECKSUM_MD5

from tests.conftest import (
    POPULAR_FRAMES,
    FakeAudio,
    FakeCompletedProcess,
    POPULAR_SAMPLE_TAGS,
    make_mp3,
    SAMPLE_TAGS,
    make_flac_side_effect,
    mock_sox_failure,
    mock_sox_success,
)

################################################################################
### to_snake_case
################################################################################

@pytest.mark.parametrize('display_name, expected', [
    ('Composer', 'composer'),
    ('Album', 'album'),
    ('Year Recorded', 'year_recorded'),
    ('Orchestra', 'orchestra'),
    ('Conductor', 'conductor'),
    ('Soloists', 'soloists'),
    ('Arranger', 'arranger'),
    ('Genre', 'genre'),
    ('DiscNumber', 'disc_number'),
    ('TrackNumber', 'track_number'),
    ('Title', 'title'),
    ('TrackTitle', 'track_title'),
    ('Work', 'work'),
    ('Work Number', 'work_number'),
    ('InitialKey', 'initial_key'),
    ('Catalog #', 'catalog_number'),
    ('Opus', 'opus'),
    ('Opus Number', 'opus_number'),
    ('Epithet', 'epithet'),
    ('Movement', 'movement'),
])
def test_to_snake_case(display_name, expected):
    assert to_snake_case(display_name) == expected

################################################################################
### normalize_db_path
################################################################################

@pytest.mark.parametrize('db_path, expected', [
    ('/music/catalog', '/music/catalog.db'),
    ('/music/catalog.db', '/music/catalog.db'),
    ('/music/catalog.DB', '/music/catalog.DB'),
])
def test_normalize_db_path(db_path, expected):
    assert normalize_db_path(db_path) == expected

################################################################################
### xlsx_path_for_db
################################################################################

@pytest.mark.parametrize('db_path, expected', [
    ('/music/catalog.db', '/music/catalog.xlsx'),
    ('/music/catalog.sqlite', '/music/catalog.xlsx'),
    ('/music/catalog', '/music/catalog.xlsx'),
])
def test_xlsx_path_for_db(db_path, expected):
    assert xlsx_path_for_db(db_path) == expected

################################################################################
### build_track_row / scan_tracks
################################################################################

def test_build_track_row_reads_canonical_tags(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio(dict(SAMPLE_TAGS), md5_signature=42)
    mocker.patch('src.catalog.FLAC', return_value=audio)

    row = build_track_row(str(track))

    assert row['audio_md5'] == f"{42:032x}"
    assert row['path'] == str(track)
    assert row['composer'] == 'Ludwig van Beethoven'
    assert row['work_number'] == 'No 5'
    assert row['catalog_number'] is None  # empty tag value

def test_build_track_row_normalizes_tags_to_nfc(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    sample_tags = dict(SAMPLE_TAGS)
    sample_tags['Conductor'] = [unicodedata.normalize('NFD', "Karl Böhm")]
    audio = FakeAudio(sample_tags, md5_signature=42)
    mocker.patch('src.catalog.FLAC', return_value=audio)

    row = build_track_row(str(track))

    assert row['conductor'] == unicodedata.normalize('NFC', "Karl Böhm")

def test_scan_tracks_skips_unreadable_and_counts_missing_checksum(tmp_path, mocker):
    good = tmp_path / "01 - Good.flac"
    good.write_text("dummy")
    missing = tmp_path / "02 - Missing.flac"
    missing.write_text("dummy")
    bad = tmp_path / "03 - Bad.flac"
    bad.write_text("dummy")

    audios = {
        str(good): FakeAudio(dict(SAMPLE_TAGS), md5_signature=1),
        str(missing): FakeAudio(dict(SAMPLE_TAGS), md5_signature=0),
    }

    def fake_flac(path):
        if path == str(bad):
            raise Exception("corrupt file")
        return audios[path]

    mocker.patch('src.catalog.FLAC', side_effect=fake_flac)

    result = scan_tracks([str(good), str(missing), str(bad)])
    rows, missing_checksum_count, skipped = result.rows, result.missing_checksum_count, result.skipped_unreadable

    assert len(rows) == 2
    assert missing_checksum_count == 1
    assert skipped == [str(bad)]

################################################################################
### repair_missing_checksum_tracks
################################################################################

def test_repair_missing_checksum_tracks_mutates_successful_rows_in_place(mocker):
    rows = [
        {'audio_md5': f"{1:032x}", 'path': '/music/a.flac'},
        {'audio_md5': MISSING_CHECKSUM_MD5, 'path': '/music/b.flac'},
        {'audio_md5': MISSING_CHECKSUM_MD5, 'path': '/music/c.flac'},
    ]

    def fake_repair(path):
        if path == '/music/b.flac':
            return f"{555:032x}", None
        return None, "sox exited with code 1"

    mocker.patch('src.catalog.repair_missing_checksum', side_effect=fake_repair)

    report = repair_missing_checksum_tracks(rows)

    assert rows[0]['audio_md5'] == f"{1:032x}"  # untouched, checksum wasn't missing
    assert rows[1]['audio_md5'] == f"{555:032x}"  # repaired in place
    assert rows[2]['audio_md5'] == MISSING_CHECKSUM_MD5  # left missing, repair failed

    assert len(report) == 2
    by_path = {entry['path']: entry for entry in report}
    assert by_path['/music/b.flac'] == {
        'path': '/music/b.flac', 'status': 'repaired',
        'new_audio_md5': f"{555:032x}", 'reason': '',
    }
    assert by_path['/music/c.flac'] == {
        'path': '/music/c.flac', 'status': 'failed',
        'new_audio_md5': '', 'reason': 'sox exited with code 1',
    }

def test_repair_missing_checksum_tracks_none_missing_returns_empty(mocker):
    repair_mock = mocker.patch('src.catalog.repair_missing_checksum')
    rows = [{'audio_md5': f"{1:032x}", 'path': '/music/a.flac'}]

    report = repair_missing_checksum_tracks(rows)

    assert report == []
    repair_mock.assert_not_called()

################################################################################
### write_missing_checksum_report
################################################################################

def test_write_missing_checksum_report_writes_header_and_rows(tmp_path):
    report = [
        {'path': '/music/a.flac', 'status': 'repaired', 'new_audio_md5': f"{555:032x}", 'reason': ''},
        {'path': '/music/b.flac', 'status': 'failed', 'new_audio_md5': '', 'reason': 'sox exited with code 1'},
    ]
    csv_path = tmp_path / "catalog_missing_checksums.csv"

    write_missing_checksum_report(report, str(csv_path))

    with open(csv_path, newline='', encoding='utf-8-sig') as f:
        reader = csv.reader(f)
        rows = list(reader)

    assert rows[0] == MISSING_CHECKSUM_REPORT_HEADER
    assert rows[1] == ['/music/a.flac', 'repaired', f"{555:032x}", '']
    assert rows[2] == ['/music/b.flac', 'failed', '', 'sox exited with code 1']

################################################################################
### find_missing_values, write_missing_value_report
################################################################################

def test_find_missing_values_reports_none_blank_and_empty_list_for_popular():
    schema = get_schema('popular')
    complete = {'path': '/music/ok.flac', 'genre': ['Soul'], 'date': '2008', 'album': 'A', 'title': 'T'}
    bad = {'path': '/music/bad.flac', 'genre': [], 'date': None, 'album': 'A', 'title': '  '}

    report = find_missing_values([complete, bad], schema)

    assert {(r['path'], r['field']) for r in report} == {
        ('/music/bad.flac', 'Genre'), ('/music/bad.flac', 'Date'), ('/music/bad.flac', 'Title'),
    }
    assert all(r['problem'] == 'missing' for r in report)

def test_find_missing_values_ignores_combine_tab_fields():
    schema = get_schema('popular')
    row = {'path': '/music/a.flac', 'genre': ['Soul'], 'date': '2008', 'album': 'A', 'title': 'T',
           'artist': None, 'album_artist': None}

    assert find_missing_values([row], schema) == []

def test_write_missing_value_report_writes_header_and_rows(tmp_path):
    csv_path = tmp_path / "catalog_missing_values.csv"

    write_missing_value_report(
        [{'path': '/music/a.flac', 'field': 'Date', 'problem': 'missing'}], str(csv_path)
    )

    with open(csv_path, newline='', encoding='utf-8-sig') as f:
        rows = list(csv.reader(f))
    assert rows == [MISSING_VALUE_REPORT_HEADER, ['/music/a.flac', 'Date', 'missing']]

################################################################################
### build_unique_works_dataframe
################################################################################

def seed_tracks_db(tmp_path, mocker, tags_by_filename):
    """Scan and upsert one track per (filename, tags) pair; return an open sqlite3.Connection."""
    audios = {}
    for index, (filename, tags) in enumerate(tags_by_filename.items(), start=1):
        path = tmp_path / filename
        path.write_text("dummy")
        audios[str(path)] = FakeAudio(tags, md5_signature=index)
    mocker.patch('src.catalog.FLAC', side_effect=lambda p: audios[p])
    rows = scan_tracks(list(audios.keys())).rows
    conn = sqlite3.connect(':memory:')
    create_tracks_table(conn)
    upsert_tracks(conn, rows, '2026-01-01T00:00:00')
    return conn

def test_build_unique_works_dataframe_dedups_and_orders(tmp_path, mocker):
    conn = seed_tracks_db(tmp_path, mocker, {
        "01 - A.flac": {**SAMPLE_TAGS, 'Movement': ['I. Allegro']},
        "02 - B.flac": {**SAMPLE_TAGS, 'Movement': ['II. Andante']},
        "03 - C.flac": {**SAMPLE_TAGS, 'Movement': ['I. Allegro']},  # duplicate work tuple
    })

    df = build_unique_works_dataframe(conn)
    conn.close()

    assert list(df.columns) == UNIQUE_WORK_FIELDS
    assert len(df) == 2  # the repeated tuple collapses to one row
    assert list(df['Movement']) == ['I. Allegro', 'II. Andante']  # ordered ascending

def test_build_unique_works_dataframe_includes_arranger(tmp_path, mocker):
    conn = seed_tracks_db(tmp_path, mocker, {
        "01 - A.flac": {**SAMPLE_TAGS, 'Arranger': ['Liszt']},
        "02 - B.flac": dict(SAMPLE_TAGS),  # Arranger is blank in SAMPLE_TAGS
    })

    df = build_unique_works_dataframe(conn)
    conn.close()

    assert 'Arranger' in df.columns
    assert len(df) == 2
    assert 'Liszt' in list(df['Arranger'])


def test_build_unique_works_dataframe_explodes_multi_composer_track(tmp_path, mocker):
    conn = seed_tracks_db(tmp_path, mocker, {
        "01 - A.flac": {
            **SAMPLE_TAGS,
            'Composer': ['Strauss, Johann II; Strauss, Josef'],
            'Movement': ['Pizzicato-Polka'],
        },
    })

    df = build_unique_works_dataframe(conn)
    conn.close()

    assert len(df) == 2
    assert list(df['Composer']) == ['Strauss, Johann II', 'Strauss, Josef']
    assert list(df['Movement']) == ['Pizzicato-Polka', 'Pizzicato-Polka']

################################################################################
### run
################################################################################

def test_run_happy_path_writes_db_and_xlsx(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audio = FakeAudio(dict(SAMPLE_TAGS), md5_signature=1)
    mocker.patch('src.catalog.FLAC', return_value=audio)
    db_path = tmp_path / "catalog.db"

    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT audio_md5, path, composer, work_number FROM tracks").fetchall()
    conn.close()
    assert rows == [(f"{1:032x}", str(track), 'Ludwig van Beethoven', 'No 5')]

    # dtype=str avoids pandas' own read-time numeric coercion of digit-only
    # cells (e.g. Audio MD5) -- the xlsx file itself stores them as text.
    xlsx_path = tmp_path / "catalog.xlsx"
    tracks_df = pd.read_excel(xlsx_path, sheet_name='Tracks', dtype=str)
    assert list(tracks_df.columns) == ['Audio MD5', 'Path', 'Last Seen'] + CATALOG_FIELDS
    assert tracks_df.iloc[0]['Audio MD5'] == f"{1:032x}"
    assert tracks_df.iloc[0]['Path'] == str(track)
    assert tracks_df.iloc[0]['Composer'] == 'Ludwig van Beethoven'

    unique_works_df = pd.read_excel(xlsx_path, sheet_name='Unique Works', dtype=str)
    assert list(unique_works_df.columns) == UNIQUE_WORK_FIELDS
    assert len(unique_works_df) == 1
    assert unique_works_df.iloc[0]['Composer'] == 'Ludwig van Beethoven'


def test_run_appends_db_extension_when_omitted(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    mocker.patch('src.catalog.FLAC', return_value=FakeAudio(dict(SAMPLE_TAGS), md5_signature=1))
    bare_db_path = tmp_path / "brandenburg"

    run(Namespace(dir=str(tmp_path), db=str(bare_db_path), prune=False))

    assert (tmp_path / "brandenburg.db").exists()
    assert (tmp_path / "brandenburg.xlsx").exists()
    assert not bare_db_path.exists()


def test_run_upserts_on_second_run(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    db_path = tmp_path / "catalog.db"

    mocker.patch('src.catalog.FLAC', return_value=FakeAudio(
        {**SAMPLE_TAGS, 'Composer': ['Original Composer']}, md5_signature=7))
    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))

    mocker.patch('src.catalog.FLAC', return_value=FakeAudio(
        {**SAMPLE_TAGS, 'Composer': ['Updated Composer']}, md5_signature=7))
    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT composer FROM tracks").fetchall()
    conn.close()
    assert rows == [('Updated Composer',)]


def test_run_prune_removes_stale_rows(tmp_path, mocker):
    track_a = tmp_path / "01 - A.flac"
    track_a.write_text("dummy")
    track_b = tmp_path / "02 - B.flac"
    track_b.write_text("dummy")
    db_path = tmp_path / "catalog.db"

    audios = {
        str(track_a): FakeAudio(dict(SAMPLE_TAGS), md5_signature=1),
        str(track_b): FakeAudio(dict(SAMPLE_TAGS), md5_signature=2),
    }
    mocker.patch('src.catalog.FLAC', side_effect=lambda path: audios[path])
    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))

    track_b.unlink()
    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=True))

    conn = sqlite3.connect(str(db_path))
    remaining = conn.execute("SELECT audio_md5 FROM tracks").fetchall()
    conn.close()
    assert remaining == [(f"{1:032x}",)]


def test_run_without_prune_leaves_stale_rows(tmp_path, mocker):
    track_a = tmp_path / "01 - A.flac"
    track_a.write_text("dummy")
    track_b = tmp_path / "02 - B.flac"
    track_b.write_text("dummy")
    db_path = tmp_path / "catalog.db"

    audios = {
        str(track_a): FakeAudio(dict(SAMPLE_TAGS), md5_signature=1),
        str(track_b): FakeAudio(dict(SAMPLE_TAGS), md5_signature=2),
    }
    mocker.patch('src.catalog.FLAC', side_effect=lambda path: audios[path])
    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))

    conn = sqlite3.connect(str(db_path))
    first_seen = dict(conn.execute("SELECT audio_md5, last_seen FROM tracks").fetchall())
    conn.close()

    track_b.unlink()
    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))

    conn = sqlite3.connect(str(db_path))
    rows = dict(conn.execute("SELECT audio_md5, last_seen FROM tracks").fetchall())
    conn.close()
    assert set(rows.keys()) == {f"{1:032x}", f"{2:032x}"}
    assert rows[f"{2:032x}"] == first_seen[f"{2:032x}"]  # not rescanned, timestamp unchanged
    assert rows[f"{1:032x}"] != first_seen[f"{1:032x}"]  # rescanned, timestamp advanced


def test_run_missing_checksum_repair_fails_keeps_the_row_with_the_zero_checksum(tmp_path, mocker, caplog):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    mocker.patch('src.catalog.FLAC', return_value=FakeAudio(dict(SAMPLE_TAGS), md5_signature=0))
    mock_sox_failure(mocker)  # sox fails before repair ever calls FLAC again, so no utils.FLAC patch needed
    db_path = tmp_path / "catalog.db"

    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT audio_md5 FROM tracks").fetchall()
    conn.close()
    assert rows == [('0' * 32,)]

    with open(tmp_path / "catalog_missing_checksums.csv", newline='', encoding='utf-8-sig') as f:
        reader = csv.reader(f)
        report_rows = list(reader)
    assert report_rows[0] == MISSING_CHECKSUM_REPORT_HEADER
    assert report_rows[1][0] == str(track)
    assert report_rows[1][1] == 'failed'

    out = caplog.text.lower()
    assert "missing" in out
    assert "could not be repaired" in out


def test_run_missing_checksum_repair_succeeds_gets_own_row(tmp_path, mocker, caplog):
    caplog.set_level(logging.INFO)
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    db_path = tmp_path / "catalog.db"

    audios = {str(track): FakeAudio(dict(SAMPLE_TAGS), md5_signature=0)}
    mock_sox_success(mocker)
    fake_flac = make_flac_side_effect(audios, reencoded_md5_by_path={str(track): 555})
    mocker.patch('src.catalog.FLAC', side_effect=fake_flac)  # build_track_row's own read
    mocker.patch('utils.FLAC', side_effect=fake_flac)        # repair_missing_checksum's reads

    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT audio_md5 FROM tracks").fetchall()
    conn.close()
    assert rows == [(f"{555:032x}",)]

    with open(tmp_path / "catalog_missing_checksums.csv", newline='', encoding='utf-8-sig') as f:
        reader = csv.reader(f)
        report_rows = list(reader)
    assert report_rows[1][1] == 'repaired'
    assert report_rows[1][2] == f"{555:032x}"

    assert "repaired" in caplog.text.lower()


def test_run_two_missing_checksum_files_get_separate_rows_after_repair(tmp_path, mocker):
    track_a = tmp_path / "01 - A.flac"
    track_a.write_text("dummy")
    track_b = tmp_path / "02 - B.flac"
    track_b.write_text("dummy")
    db_path = tmp_path / "catalog.db"

    audios = {
        str(track_a): FakeAudio(dict(SAMPLE_TAGS), md5_signature=0),
        str(track_b): FakeAudio(dict(SAMPLE_TAGS), md5_signature=0),
    }
    mock_sox_success(mocker)
    fake_flac = make_flac_side_effect(audios, reencoded_md5_by_path={str(track_a): 111, str(track_b): 222})
    mocker.patch('src.catalog.FLAC', side_effect=fake_flac)
    mocker.patch('utils.FLAC', side_effect=fake_flac)

    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT audio_md5 FROM tracks ORDER BY audio_md5").fetchall()
    conn.close()
    assert rows == [(f"{111:032x}",), (f"{222:032x}",)]


def test_run_two_missing_checksum_files_both_fail_repair_keep_a_row_each(tmp_path, mocker):
    track_a = tmp_path / "01 - A.flac"
    track_a.write_text("dummy")
    track_b = tmp_path / "02 - B.flac"
    track_b.write_text("dummy")
    db_path = tmp_path / "catalog.db"

    audios = {
        str(track_a): FakeAudio(dict(SAMPLE_TAGS), md5_signature=0),
        str(track_b): FakeAudio(dict(SAMPLE_TAGS), md5_signature=0),
    }
    mocker.patch('src.catalog.FLAC', side_effect=lambda path: audios[path])
    mock_sox_failure(mocker)  # sox fails before repair ever calls FLAC again, so no utils.FLAC patch needed

    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT audio_md5 FROM tracks").fetchall()
    conn.close()
    assert rows == [('0' * 32,), ('0' * 32,)]


def test_run_identical_audio_keeps_one_row_per_file(tmp_path, mocker):
    track_a = tmp_path / "01 - A.flac"
    track_a.write_text("dummy")
    track_b = tmp_path / "02 - B.flac"
    track_b.write_text("dummy")
    db_path = tmp_path / "catalog.db"

    audios = {
        str(track_a): FakeAudio(dict(SAMPLE_TAGS), md5_signature=99),
        str(track_b): FakeAudio(dict(SAMPLE_TAGS), md5_signature=99),
    }
    mocker.patch('src.catalog.FLAC', side_effect=lambda path: audios[path])

    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT path, audio_md5 FROM tracks ORDER BY path").fetchall()
    conn.close()
    assert rows == [(str(track_a), f"{99:032x}"), (str(track_b), f"{99:032x}")]
    assert not (tmp_path / "catalog_duplicates.csv").exists()


def test_run_second_run_updates_the_row_of_a_file_whose_audio_changed(tmp_path, mocker):
    track = tmp_path / "01 - A.flac"
    track.write_text("dummy")
    db_path = tmp_path / "catalog.db"

    mocker.patch('src.catalog.FLAC', return_value=FakeAudio(dict(SAMPLE_TAGS), md5_signature=1))
    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))
    mocker.patch('src.catalog.FLAC', return_value=FakeAudio(dict(SAMPLE_TAGS), md5_signature=2))
    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT path, audio_md5 FROM tracks").fetchall()
    conn.close()
    assert rows == [(str(track), f"{2:032x}")]


def test_run_unreadable_file_is_skipped_not_aborted(tmp_path, mocker, caplog):
    good = tmp_path / "01 - Good.flac"
    good.write_text("dummy")
    bad = tmp_path / "02 - Bad.flac"
    bad.write_text("dummy")
    db_path = tmp_path / "catalog.db"

    good_audio = FakeAudio(dict(SAMPLE_TAGS), md5_signature=1)

    def fake_flac(path):
        if path == str(bad):
            raise Exception("corrupt file")
        return good_audio

    mocker.patch('src.catalog.FLAC', side_effect=fake_flac)

    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT audio_md5 FROM tracks").fetchall()
    conn.close()
    assert rows == [(f"{1:032x}",)]
    assert str(bad) in caplog.text


def test_run_mixed_normal_repaired_failed_and_unreadable(tmp_path, mocker):
    normal = tmp_path / "01 - Normal.flac"
    normal.write_text("dummy")
    repaired = tmp_path / "02 - Repaired.flac"
    repaired.write_text("dummy")
    failed = tmp_path / "03 - Failed.flac"
    failed.write_text("dummy")
    unreadable = tmp_path / "04 - Unreadable.flac"
    unreadable.write_text("dummy")
    db_path = tmp_path / "catalog.db"

    audios = {
        str(normal): FakeAudio(dict(SAMPLE_TAGS), md5_signature=1),
        str(repaired): FakeAudio(dict(SAMPLE_TAGS), md5_signature=0),
        str(failed): FakeAudio(dict(SAMPLE_TAGS), md5_signature=0),
    }

    def fake_run(command, capture_output=True):
        source_path = command[1]
        dest_path = command[-1]
        if source_path == str(failed):
            return FakeCompletedProcess(returncode=1, stdout=b'', stderr=b'sox: could not decode')
        with open(dest_path, 'wb') as f:
            f.write(f"REENCODED:{source_path}".encode())
        return FakeCompletedProcess(returncode=0)

    mocker.patch('utils.subprocess.run', side_effect=fake_run)

    def fake_flac(path):
        if path in audios:
            return audios[path]
        if path == str(unreadable):
            raise Exception("corrupt file")
        with open(path, 'rb') as f:
            marker = f.read().decode()
        assert marker.startswith("REENCODED:")
        return FakeAudio(dict(SAMPLE_TAGS), md5_signature=555)

    mocker.patch('src.catalog.FLAC', side_effect=fake_flac)  # build_track_row's own reads
    mocker.patch('utils.FLAC', side_effect=fake_flac)        # repair_missing_checksum's reads

    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT audio_md5 FROM tracks").fetchall()
    conn.close()
    assert len(rows) == 3
    md5s = {row[0] for row in rows}
    assert f"{1:032x}" in md5s
    assert f"{555:032x}" in md5s
    assert '0' * 32 in md5s

    with open(tmp_path / "catalog_missing_checksums.csv", newline='', encoding='utf-8-sig') as f:
        reader = csv.reader(f)
        report_rows = list(reader)
    assert len(report_rows) == 3  # header + repaired + failed
    statuses = {row[0]: row[1] for row in report_rows[1:]}
    assert statuses[str(repaired)] == 'repaired'
    assert statuses[str(failed)] == 'failed'


def test_run_no_missing_checksums_does_not_write_report(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    mocker.patch('src.catalog.FLAC', return_value=FakeAudio(dict(SAMPLE_TAGS), md5_signature=1))
    db_path = tmp_path / "catalog.db"

    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))

    assert not (tmp_path / "catalog_missing_checksums.csv").exists()


def test_run_reports_go_to_the_library_root_not_next_to_db(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    audios = {str(track): FakeAudio(dict(SAMPLE_TAGS), md5_signature=0)}
    mock_sox_success(mocker)
    fake_flac = make_flac_side_effect(audios, reencoded_md5_by_path={str(track): 555})
    mocker.patch('src.catalog.FLAC', side_effect=fake_flac)
    mocker.patch('utils.FLAC', side_effect=fake_flac)

    output_dir = tmp_path / "output"
    output_dir.mkdir()
    db_path = output_dir / "catalog.db"

    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))

    assert (tmp_path / "catalog_missing_checksums.csv").exists()
    assert not (output_dir / "catalog_missing_checksums.csv").exists()
    assert (output_dir / "catalog.xlsx").exists()


def test_run_removes_stale_missing_checksum_report_when_none_remain(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    db_path = tmp_path / "catalog.db"
    report_path = tmp_path / "catalog_missing_checksums.csv"
    report_path.write_text("stale report from a previous run")

    mocker.patch('src.catalog.FLAC', return_value=FakeAudio(dict(SAMPLE_TAGS), md5_signature=1))

    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))

    assert not report_path.exists()


################################################################################
### --library-type popular
################################################################################

def test_run_popular_writes_tracks_and_unique_tabs(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    mocker.patch('src.catalog.FLAC', return_value=FakeAudio(dict(POPULAR_SAMPLE_TAGS), md5_signature=1))
    db_path = tmp_path / "popular.db"

    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False, library_type='popular', library_format='lossless'))

    conn = sqlite3.connect(str(db_path))
    columns = [row[1] for row in conn.execute("PRAGMA table_info(tracks)")]
    row = conn.execute("SELECT artist, album_artist, album, date, genre, track_number FROM tracks").fetchone()
    meta = conn.execute("SELECT value FROM meta WHERE key = 'library_type'").fetchone()
    conn.close()

    assert columns == [
        'audio_md5', 'path', 'last_seen', 'artist', 'album_artist', 'album',
        'title', 'date', 'genre', 'track_number', 'disc_number',
    ]
    assert row == ('Cropper, Steve', 'Cropper, Steve and Felix Cavaliere',
                   'Nudge It Up a Notch', '2008', 'Soul', '1')
    assert meta == ('popular',)

    # popular now matches classical: a full per-track Tracks tab plus summary tabs
    xlsx_path = tmp_path / "popular.xlsx"
    assert pd.ExcelFile(xlsx_path).sheet_names == [
        'Tracks', 'Unique Genres', 'Unique Artists', 'Unique Dates',
        'Unique Albums', 'Unique Titles',
    ]
    tracks_df = pd.read_excel(xlsx_path, sheet_name='Tracks', dtype=str)
    assert list(tracks_df.columns) == [
        'Audio MD5', 'Path', 'Last Seen', 'Artist', 'Album Artist', 'Album',
        'Title', 'Date', 'Genre', 'Track Number', 'Disc Number',
    ]
    assert tracks_df.iloc[0]['Album'] == 'Nudge It Up a Notch'

    genres_df = pd.read_excel(xlsx_path, sheet_name='Unique Genres', dtype=str)
    assert list(genres_df.columns) == ['Genre']
    assert list(genres_df['Genre']) == ['Soul']
    assert list(pd.read_excel(xlsx_path, sheet_name='Unique Dates', dtype=str)['Date']) == ['2008']
    assert list(pd.read_excel(xlsx_path, sheet_name='Unique Albums', dtype=str)['Album']) == ['Nudge It Up a Notch']
    assert list(pd.read_excel(xlsx_path, sheet_name='Unique Titles', dtype=str)['Title']) == ['One of Those Days']


def test_run_popular_unique_artists_pools_artist_and_album_artist(tmp_path, mocker):
    duo_tags = {
        **POPULAR_SAMPLE_TAGS,
        'ARTIST': ['Cropper, Steve', 'Cavaliere, Felix'],
        'ALBUMARTIST': ['Cropper, Steve and Felix Cavaliere'],
        'GENRE': ['Soul'],
    }
    solo_tags = {
        **POPULAR_SAMPLE_TAGS,
        'ARTIST': ['Cropper, Steve'],
        'ALBUMARTIST': ['Cropper, Steve'],
        'GENRE': ['Blues'],
    }
    (tmp_path / '01 - Duo.flac').write_text("dummy")
    (tmp_path / '02 - Solo.flac').write_text("dummy")
    audios = {
        str(tmp_path / '01 - Duo.flac'): FakeAudio(duo_tags, md5_signature=1),
        str(tmp_path / '02 - Solo.flac'): FakeAudio(solo_tags, md5_signature=2),
    }
    mocker.patch('src.catalog.FLAC', side_effect=lambda p: audios[p])
    db_path = tmp_path / "popular.db"

    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False, library_type='popular', library_format='lossless'))

    # DB keeps the whole '; '-joined artist list on the duo track
    conn = sqlite3.connect(str(db_path))
    stored = sorted(r[0] for r in conn.execute("SELECT artist FROM tracks"))
    conn.close()
    assert stored == ['Cropper, Steve', 'Cropper, Steve; Cavaliere, Felix']

    # Unique Artists is one column: every distinct name from ARTIST (split on
    # ';') or ALBUMARTIST, deduped and sorted case-insensitively.
    artists_df = pd.read_excel(tmp_path / "popular.xlsx", sheet_name='Unique Artists', dtype=str)
    assert list(artists_df.columns) == ['Artist']
    assert list(artists_df['Artist']) == [
        'Cavaliere, Felix', 'Cropper, Steve', 'Cropper, Steve and Felix Cavaliere',
    ]

    genres_df = pd.read_excel(tmp_path / "popular.xlsx", sheet_name='Unique Genres', dtype=str)
    assert list(genres_df['Genre']) == ['Blues', 'Soul']


def test_run_popular_unique_tabs_render_missing_tag_as_none(tmp_path, mocker):
    tagged = {**POPULAR_SAMPLE_TAGS, 'GENRE': ['Soul']}
    untagged = {key: [''] for key in POPULAR_SAMPLE_TAGS}   # a file with no tags at all
    (tmp_path / '01 - Tagged.flac').write_text("dummy")
    (tmp_path / '02 - Untagged.flac').write_text("dummy")
    audios = {
        str(tmp_path / '01 - Tagged.flac'): FakeAudio(tagged, md5_signature=1),
        str(tmp_path / '02 - Untagged.flac'): FakeAudio(untagged, md5_signature=2),
    }
    mocker.patch('src.catalog.FLAC', side_effect=lambda p: audios[p])
    db_path = tmp_path / "popular.db"

    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False, library_type='popular', library_format='lossless'))

    xlsx_path = tmp_path / "popular.xlsx"
    # single-field list: the untagged file shows as '(none)', sorted first
    genres_df = pd.read_excel(xlsx_path, sheet_name='Unique Genres', dtype=str)
    assert list(genres_df['Genre']) == ['(none)', 'Soul']
    # combine tab: a track with neither ARTIST nor ALBUMARTIST also shows '(none)'
    artists_df = pd.read_excel(xlsx_path, sheet_name='Unique Artists', dtype=str)
    assert artists_df['Artist'].iloc[0] == '(none)'


def test_run_popular_writes_missing_value_report(tmp_path, mocker):
    untitled = {**POPULAR_SAMPLE_TAGS, 'TITLE': [''], 'DATE': ['']}
    (tmp_path / '01 - Tagged.flac').write_text("dummy")
    (tmp_path / '02 - Untitled.flac').write_text("dummy")
    audios = {
        str(tmp_path / '01 - Tagged.flac'): FakeAudio(dict(POPULAR_SAMPLE_TAGS), md5_signature=1),
        str(tmp_path / '02 - Untitled.flac'): FakeAudio(untitled, md5_signature=2),
    }
    mocker.patch('src.catalog.FLAC', side_effect=lambda p: audios[p])
    db_path = tmp_path / "popular.db"

    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False, library_type='popular', library_format='lossless'))

    with open(tmp_path / "catalog_missing_values.csv", newline='', encoding='utf-8-sig') as f:
        rows = list(csv.reader(f))
    assert rows[0] == MISSING_VALUE_REPORT_HEADER
    assert {(r[0], r[1]) for r in rows[1:]} == {
        (str(tmp_path / '02 - Untitled.flac'), 'Date'),
        (str(tmp_path / '02 - Untitled.flac'), 'Title'),
    }


def test_run_popular_removes_stale_missing_value_report_when_none_remain(tmp_path, mocker):
    (tmp_path / '01 - Tagged.flac').write_text("dummy")
    mocker.patch('src.catalog.FLAC', return_value=FakeAudio(dict(POPULAR_SAMPLE_TAGS), md5_signature=1))
    stale = tmp_path / "catalog_missing_values.csv"
    stale.write_text("old")

    run(Namespace(dir=str(tmp_path), db=str(tmp_path / "popular.db"), prune=False, library_type='popular', library_format='lossless'))

    assert not stale.exists()


def test_write_catalog_workbook_round_trips_every_tab(tmp_path):
    # Includes a blank, a text that looks like a formula, and one that looks
    # like a web address: all must come back as written.
    tracks_df = pd.DataFrame({
        'Audio MD5': ['a', 'b', 'c', 'd'],
        'Title': ['One', None, '=SUM(1,2)', 'https://example.com/x'],
    })
    genres_df = pd.DataFrame({'Genre': ['Jazz', 'Rock']})
    titles_df = pd.DataFrame({'Title': ['One', 'Three', 'Two']})
    xlsx_path = tmp_path / "catalog.xlsx"

    write_catalog_workbook(tracks_df, [('Unique Genres', genres_df), ('Unique Titles', titles_df)], str(xlsx_path))

    sheets = pd.read_excel(xlsx_path, sheet_name=None, dtype=str)
    assert list(sheets) == ['Tracks', 'Unique Genres', 'Unique Titles']
    # pandas reads a blank cell as NaN; the input holds None there.
    tracks_back = sheets['Tracks'].astype(object).where(sheets['Tracks'].notna(), None)
    pd.testing.assert_frame_equal(tracks_back, tracks_df)
    pd.testing.assert_frame_equal(sheets['Unique Genres'], genres_df)
    pd.testing.assert_frame_equal(sheets['Unique Titles'], titles_df)


def test_run_writes_both_reports_even_if_the_xlsx_step_fails(tmp_path, mocker):
    # A track with a missing tag and a track whose checksum cannot be repaired.
    tagged = {**POPULAR_SAMPLE_TAGS}
    untitled = {**POPULAR_SAMPLE_TAGS, 'TITLE': ['']}
    names = ['01 - A.flac', '02 - B.flac', '03 - Untitled.flac', '04 - NoChecksum.flac']
    for name in names:
        (tmp_path / name).write_text("dummy")
    audios = {
        str(tmp_path / names[0]): FakeAudio(dict(tagged), md5_signature=7),
        str(tmp_path / names[1]): FakeAudio(dict(tagged), md5_signature=7),
        str(tmp_path / names[2]): FakeAudio(untitled, md5_signature=8),
        str(tmp_path / names[3]): FakeAudio(dict(tagged), md5_signature=0),
    }
    mocker.patch('src.catalog.FLAC', side_effect=lambda p: audios[p])
    mock_sox_failure(mocker)
    mocker.patch('src.catalog.write_catalog_workbook', side_effect=RuntimeError("out of memory"))

    with pytest.raises(RuntimeError, match="out of memory"):
        run(Namespace(
            dir=str(tmp_path), db=str(tmp_path / "popular.db"), prune=False,
            library_type='popular', library_format='lossless',
        ))

    def read_report(filename):
        with open(tmp_path / filename, newline='', encoding='utf-8-sig') as f:
            return list(csv.reader(f))

    assert read_report("catalog_missing_checksums.csv")[0] == MISSING_CHECKSUM_REPORT_HEADER
    assert {r[0] for r in read_report("catalog_missing_checksums.csv")[1:]} == {str(tmp_path / names[3])}
    assert {(r[0], r[1]) for r in read_report("catalog_missing_values.csv")[1:]} == {
        (str(tmp_path / names[2]), 'Title'),
    }


def popular_catalog_with_two_tracks(tmp_path):
    from src.schema import get_schema
    schema = get_schema('popular')
    connection = sqlite3.connect(tmp_path / "catalog.db")
    create_tracks_table(connection, schema)
    for number, (artist, title) in enumerate([('Yes', 'Roundabout'), ('Monk', 'Round Midnight')], start=1):
        row = {column: '' for column in schema.track_columns}
        row.update(audio_md5=str(number), path=f'/music/{number}.mp3', last_seen='t', artist=artist, title=title,
                   album='A', date='1971', genre='Rock', track_number=str(number), disc_number='1')
        connection.execute(
            f"INSERT INTO tracks VALUES ({', '.join('?' * len(schema.track_columns))})",
            [row[column] for column in schema.track_columns],
        )
    connection.commit()
    return connection, schema


def test_export_workbook_builds_every_tab_from_the_database(tmp_path):
    connection, schema = popular_catalog_with_two_tracks(tmp_path)
    xlsx_path = tmp_path / "catalog.xlsx"
    export_workbook(connection, schema, str(xlsx_path))
    sheets = pd.read_excel(xlsx_path, sheet_name=None, dtype=str)
    assert list(sheets) == ['Tracks', *schema.unique_tabs]
    assert list(sheets['Unique Artists']['Artist']) == ['Monk', 'Yes']
    assert not (tmp_path / "catalog.xlsx.tmp").exists()

    connection.execute("DELETE FROM tracks WHERE artist = 'Monk'")
    connection.commit()
    export_workbook(connection, schema, str(xlsx_path))
    sheets = pd.read_excel(xlsx_path, sheet_name=None, dtype=str)
    assert list(sheets['Unique Artists']['Artist']) == ['Yes']
    assert list(sheets['Tracks']['Title']) == ['Roundabout']


def test_export_workbook_keeps_the_old_workbook_when_the_write_fails(tmp_path, mocker):
    connection, schema = popular_catalog_with_two_tracks(tmp_path)
    xlsx_path = tmp_path / "catalog.xlsx"
    xlsx_path.write_text("old")
    def half_write(tracks_df, unique_dfs, path):
        open(path, 'w').write("half")
        raise OSError("disk full")
    mocker.patch('src.catalog.write_catalog_workbook', side_effect=half_write)
    with pytest.raises(OSError, match="disk full"):
        export_workbook(connection, schema, str(xlsx_path))
    assert xlsx_path.read_text() == "old"
    assert not (tmp_path / "catalog.xlsx.tmp").exists()


def test_run_final_log_reports_scanned_and_catalogued_counts(tmp_path, mocker, caplog):
    for name in ('01 - A.flac', '02 - B.flac'):
        (tmp_path / name).write_text("dummy")
    audios = {
        str(tmp_path / '01 - A.flac'): FakeAudio(dict(SAMPLE_TAGS), md5_signature=1),
        str(tmp_path / '02 - B.flac'): FakeAudio(dict(SAMPLE_TAGS), md5_signature=1),
    }
    mocker.patch('src.catalog.FLAC', side_effect=lambda p: audios[p])

    with caplog.at_level(logging.INFO):
        run(Namespace(dir=str(tmp_path), db=str(tmp_path / "catalog.db"), prune=False))

    assert "Scanned 2 FLAC file(s); catalogued 2." in caplog.text
    assert "Catalog now contains 2 track(s)." in caplog.text


def test_run_rejects_mismatched_library_type_for_existing_db(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    db_path = tmp_path / "catalog.db"

    mocker.patch('src.catalog.FLAC', return_value=FakeAudio(dict(SAMPLE_TAGS), md5_signature=1))
    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False, library_type='classical'))

    mocker.patch('src.catalog.FLAC', return_value=FakeAudio(dict(POPULAR_SAMPLE_TAGS), md5_signature=1))
    with pytest.raises(ValueError, match="different --library-type|built for --library-type classical"):
        run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False, library_type='popular', library_format='lossless'))

################################################################################
### classical vs popular tab sets
################################################################################

def test_run_classical_writes_tracks_and_unique_works(tmp_path, mocker):
    (tmp_path / "01 - Track.flac").write_text("dummy")
    mocker.patch('src.catalog.FLAC', return_value=FakeAudio(dict(SAMPLE_TAGS), md5_signature=1))
    db_path = tmp_path / "classical.db"

    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False, library_type='classical'))

    assert pd.ExcelFile(tmp_path / "classical.xlsx").sheet_names == ['Tracks', 'Unique Works']

################################################################################
### --library-format lossy (MP3)
################################################################################

import mutagen.id3

from src.audio_backend import MP3Audio, mp3_audio_md5
from src.catalog import (
    FileIdentity,
    IdentityCacheWriter,
    create_identity_cache_table,
    ensure_library_format,
    ensure_library_type,
    load_identity_cache,
)
from src.schema import get_library_format, get_schema

POPULAR = get_schema('popular')


def _lossy_album(root):
    """A Lossy library root holding one two-track album under a Super-Genre."""
    album = root / "Electronic" / "Electronic" / "Orb, The" / "[1991] Ultraworld"
    first = make_mp3(album / "01 - Little Fluffy Clouds.mp3", dict(POPULAR_FRAMES, TIT2='Little Fluffy Clouds'),
                     audio=b'\xff\xfb\x90\x64' + b'\x01' * 400)
    second = make_mp3(album / "02 - Earth.mp3", dict(POPULAR_FRAMES, TIT2='Earth', TRCK='02'),
                      audio=b'\xff\xfb\x90\x64' + b'\x02' * 400)
    return first, second


def _lossy_args(dir_path, db_path, **extra):
    return Namespace(dir=str(dir_path), db=str(db_path), prune=extra.pop('prune', False),
                     library_type='popular', library_format='lossy', **extra)


def _count_hashes(mocker):
    """Wrap catalog's mp3_audio_md5 so a test can count the files it hashed."""
    return mocker.patch('src.catalog.mp3_audio_md5', side_effect=mp3_audio_md5)


def test_build_track_row_reads_an_mp3(tmp_path):
    path = make_mp3(tmp_path / "01 - Little Faces.mp3", POPULAR_FRAMES)
    row = build_track_row(path, POPULAR)
    assert row['audio_md5'] == mp3_audio_md5(path)
    assert row['artist'] == 'Oysterhead'
    assert row['title'] == 'Little Faces'
    assert row['track_number'] == '01'


def test_build_track_row_uses_a_known_mp3_checksum(tmp_path, mocker):
    path = make_mp3(tmp_path / "01 - Little Faces.mp3", POPULAR_FRAMES)
    hashes = _count_hashes(mocker)
    assert build_track_row(path, POPULAR, audio_md5='f' * 32)['audio_md5'] == 'f' * 32
    assert hashes.call_count == 0


def test_run_lossy_catalogs_mp3s_and_records_the_format(tmp_path):
    first, second = _lossy_album(tmp_path)
    db_path = tmp_path / "catalog-lossy.db"

    run(_lossy_args(tmp_path, db_path))

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT audio_md5, path, title, last_seen FROM tracks ORDER BY path").fetchall()
    meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
    cache = conn.execute("SELECT path, audio_md5 FROM identity_cache ORDER BY path").fetchall()
    conn.close()
    assert [(md5, path, title) for md5, path, title, _ in rows] == [
        (mp3_audio_md5(first), first, 'Little Fluffy Clouds'),
        (mp3_audio_md5(second), second, 'Earth'),
    ]
    assert all(last_seen.endswith('+00:00') for *_, last_seen in rows)
    assert meta == {'library_type': 'popular', 'library_format': 'lossy'}
    assert cache == [(first, mp3_audio_md5(first)), (second, mp3_audio_md5(second))]
    assert (tmp_path / "catalog-lossy.xlsx").exists()


def test_run_lossy_skips_flac_files(tmp_path):
    _lossy_album(tmp_path)
    (tmp_path / "Electronic" / "stray.flac").write_text("x")
    db_path = tmp_path / "catalog-lossy.db"

    run(_lossy_args(tmp_path, db_path))

    conn = sqlite3.connect(str(db_path))
    paths = [row[0] for row in conn.execute("SELECT path FROM tracks")]
    conn.close()
    assert len(paths) == 2 and all(path.endswith('.mp3') for path in paths)


def test_run_lossy_reuses_stored_checksums_for_unchanged_files(tmp_path, mocker):
    first, second = _lossy_album(tmp_path)
    db_path = tmp_path / "catalog-lossy.db"
    run(_lossy_args(tmp_path, db_path))

    hashes = _count_hashes(mocker)
    run(_lossy_args(tmp_path, db_path))
    assert hashes.call_count == 0

    # A retag changes the file's size and time, so it is hashed again; its
    # audio, and so its checksum, is unchanged, and the new tag is catalogued.
    audio = MP3Audio(second)
    audio['TITLE'] = 'Earth (retitled)'
    audio.save()
    os.utime(second, ns=(1, 1))
    run(_lossy_args(tmp_path, db_path))
    assert [call.args[0] for call in hashes.call_args_list] == [second]

    conn = sqlite3.connect(str(db_path))
    row = conn.execute("SELECT audio_md5, title FROM tracks WHERE path = ?", (second,)).fetchone()
    conn.close()
    assert row == (mp3_audio_md5(second), 'Earth (retitled)')


def test_run_lossy_rehash_hashes_every_file(tmp_path, mocker):
    _lossy_album(tmp_path)
    db_path = tmp_path / "catalog-lossy.db"
    run(_lossy_args(tmp_path, db_path))

    hashes = _count_hashes(mocker)
    run(_lossy_args(tmp_path, db_path, rehash=True))
    assert hashes.call_count == 2


def test_run_lossy_does_not_trust_a_stored_checksum_after_the_file_changes(tmp_path):
    first, _second = _lossy_album(tmp_path)
    db_path = tmp_path / "catalog-lossy.db"
    run(_lossy_args(tmp_path, db_path))

    # New audio of a different length under the same name.
    make_mp3(first, dict(POPULAR_FRAMES, TIT2='Little Fluffy Clouds'), audio=b'\xff\xfb\x90\x64' + b'\x03' * 500)
    run(_lossy_args(tmp_path, db_path, prune=True))

    conn = sqlite3.connect(str(db_path))
    md5 = conn.execute("SELECT audio_md5 FROM tracks WHERE path = ?", (first,)).fetchone()[0]
    conn.close()
    assert md5 == mp3_audio_md5(first)


def test_run_lossy_prune_also_drops_stored_checksums_of_missing_files(tmp_path):
    first, second = _lossy_album(tmp_path)
    db_path = tmp_path / "catalog-lossy.db"
    run(_lossy_args(tmp_path, db_path))

    os.remove(second)
    run(_lossy_args(tmp_path, db_path, prune=True))

    conn = sqlite3.connect(str(db_path))
    tracks = [row[0] for row in conn.execute("SELECT path FROM tracks")]
    cache = [row[0] for row in conn.execute("SELECT path FROM identity_cache")]
    conn.close()
    assert tracks == [first]
    assert cache == [first]


def test_run_lossy_identical_audio_keeps_a_row_per_file(tmp_path):
    first, _second = _lossy_album(tmp_path)
    copy = make_mp3(tmp_path / "Popular" / "Popular" / "Orb, The" / "[1991] Copy" / "01 - Clouds.mp3",
                    dict(POPULAR_FRAMES, TIT2='Clouds'), audio=b'\xff\xfb\x90\x64' + b'\x01' * 400)
    db_path = tmp_path / "catalog-lossy.db"

    run(_lossy_args(tmp_path, db_path))

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT path, audio_md5 FROM tracks WHERE path IN (?, ?)", (first, copy)).fetchall()
    conn.close()
    assert sorted(path for path, _md5 in rows) == sorted([first, copy])
    assert len({md5 for _path, md5 in rows}) == 1  # the same audio, each file with its own row
    assert not (tmp_path / "catalog_duplicates.csv").exists()


def test_run_lossy_reports_go_to_the_library_root(tmp_path):
    # --dir is one Super-Genre folder; the reports go to the root above it.
    first, _second = _lossy_album(tmp_path)
    make_mp3(tmp_path / "Electronic" / "Electronic" / "Orb, The" / "[1991] Copy" / "01 - Clouds.mp3",
             dict(POPULAR_FRAMES, TIT2=''))
    db_path = tmp_path / "catalog-lossy.db"

    run(_lossy_args(tmp_path / "Electronic", db_path))

    assert (tmp_path / "catalog_missing_values.csv").exists()
    assert not (tmp_path / "Electronic" / "catalog_missing_values.csv").exists()


def test_run_lossy_writes_reports_to_output_dir(tmp_path):
    first, _second = _lossy_album(tmp_path)
    make_mp3(tmp_path / "Electronic" / "Electronic" / "Orb, The" / "[1991] Copy" / "01 - Clouds.mp3",
             dict(POPULAR_FRAMES, TIT2=''))
    reports = tmp_path / "reports"
    reports.mkdir()

    run(_lossy_args(tmp_path, tmp_path / "catalog-lossy.db", output_dir=str(reports)))

    assert (reports / "catalog_missing_values.csv").exists()
    assert not (tmp_path / "catalog_missing_values.csv").exists()


def test_run_popular_without_library_format_raises(tmp_path):
    _lossy_album(tmp_path)
    with pytest.raises(ValueError, match="--library-format is required"):
        run(Namespace(dir=str(tmp_path), db=str(tmp_path / "c.db"), prune=False, library_type='popular'))


def test_run_lossy_refuses_a_lossless_database(tmp_path, mocker):
    flac_dir = tmp_path / "Lossless"
    flac_dir.mkdir()
    (flac_dir / "01 - Track.flac").write_text("dummy")
    mocker.patch('src.catalog.FLAC', return_value=FakeAudio(dict(POPULAR_SAMPLE_TAGS), md5_signature=1))
    db_path = tmp_path / "catalog-popular.db"
    run(Namespace(dir=str(flac_dir), db=str(db_path), prune=False, library_type='popular', library_format='lossless'))

    lossy_dir = tmp_path / "Lossy"
    _lossy_album(lossy_dir)
    with pytest.raises(ValueError, match="built for --library-format lossless, not lossy"):
        run(_lossy_args(lossy_dir, db_path))

    conn = sqlite3.connect(str(db_path))
    paths = [row[0] for row in conn.execute("SELECT path FROM tracks")]
    conn.close()
    assert paths == [str(flac_dir / "01 - Track.flac")]


def test_ensure_library_format_checks_an_older_database_by_its_tracks(tmp_path):
    # A database made before the format was recorded: FLAC rows, no
    # library_format in meta. A lossy run is refused; a lossless run records it.
    conn = sqlite3.connect(str(tmp_path / "old.db"))
    ensure_library_type(conn, POPULAR)
    create_tracks_table(conn, POPULAR)
    upsert_tracks(conn, [dict(audio_md5='a' * 32, path='/music/Lossless/x.flac', artist='A', album_artist='A',
                              album='B', title='C', date='2000', genre='Rock', track_number='1',
                              disc_number='1')], '2026-01-01T00:00:00', POPULAR)

    with pytest.raises(ValueError, match="not a --library-format lossy database"):
        ensure_library_format(conn, get_library_format('lossy'))
    ensure_library_format(conn, get_library_format('lossless'))
    assert conn.execute("SELECT value FROM meta WHERE key = 'library_format'").fetchone() == ('lossless',)
    conn.close()


def test_identity_cache_writer_saves_in_batches(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "c.db"))
    create_identity_cache_table(conn)
    writer = IdentityCacheWriter(conn, '2026-01-01T00:00:00+00:00', batch_size=2)

    writer.add('/a.mp3', FileIdentity(1, 1, 'a' * 32))
    assert load_identity_cache(conn) == {}
    writer.add('/b.mp3', FileIdentity(2, 2, 'b' * 32))
    assert set(load_identity_cache(conn)) == {'/a.mp3', '/b.mp3'}
    writer.add('/c.mp3', FileIdentity(3, 3, 'c' * 32))
    writer.flush()
    assert load_identity_cache(conn)['/c.mp3'] == FileIdentity(3, 3, 'c' * 32)
    conn.close()


def test_run_lossless_records_its_format(tmp_path, mocker):
    (tmp_path / "01 - Track.flac").write_text("dummy")
    mocker.patch('src.catalog.FLAC', return_value=FakeAudio(dict(SAMPLE_TAGS), md5_signature=1))
    db_path = tmp_path / "catalog.db"

    run(Namespace(dir=str(tmp_path), db=str(db_path), prune=False))

    conn = sqlite3.connect(str(db_path))
    meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    conn.close()
    assert meta == {'library_type': 'classical', 'library_format': 'lossless'}
    assert tables == {'meta', 'tracks'}

