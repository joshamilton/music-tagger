################################################################################
### test_mirror.py
### Copyright (c) 2026, Joshua J Hamilton
### Tests for src/mirror.py. Each library is a small catalog database plus the
### album folders of empty files on disk. The converter's encoder is replaced
### by a function that writes an empty MP3 file, so no audio is encoded.
################################################################################

################################################################################
### Import packages
################################################################################

import csv
import os
import sqlite3
from argparse import Namespace

import pytest

from src import mirror as mirror_module
from src.mirror import (
    DONE_REPORT,
    LOSSY_ONLY_LOSSLESS_ARTIST_REPORT,
    LOSSY_ONLY_UNIQUE_ARTIST_REPORT,
    MIRROR_REPORT,
    REASON_EXTRA_TRACK,
    REASON_MISSING_TRACK,
    REASON_NO_LOSSY_ALBUM,
    REASON_TAG_DIFFERS,
    TAG_COLUMNS,
    LiveOutcome,
    album_of,
    artist_of,
    clean_tag,
    compare_album,
    find_differences,
    find_lossy_only,
    group_by_album,
    in_scope,
    load_catalog,
    run,
    write_lists,
)

# The module that src/mirror.py itself imported (src modules import each other by bare name).
lossy_convert = mirror_module.lossy_convert

################################################################################
### Builders
################################################################################

YES = 'Rock/Progressive Rock/Yes/[1971] The Yes Album'
TRACKS = ['01 - Yours Is No Disgrace', '02 - Clap', '03 - Starship Trooper']


def tags(title: str, number: int = 1, **changes) -> tuple[str, ...]:
    """The eight tag values of a track, in TAG_COLUMNS order, with changes by column name."""
    values = {
        'artist': 'Yes', 'album_artist': 'Yes', 'album': 'The Yes Album', 'title': title,
        'date': '1971', 'genre': 'Progressive Rock', 'track_number': str(number), 'disc_number': '1',
    }
    values.update(changes)
    return tuple(values[column] for column in TAG_COLUMNS)


def album_tags(names=TRACKS, **changes) -> dict[str, tuple[str, ...]]:
    """The tracks of one album as the comparison holds them (path without extension -> tags)."""
    return {f'{YES}/{name}': tags(name[5:], number, **changes) for number, name in enumerate(names, start=1)}


def make_catalog(database, root, albums, extension, cache=False):
    """
    Write a catalog database. albums maps an album path to a list of
    (file name without extension, tag tuple).
    """
    if os.path.exists(database):
        os.remove(database)
    connection = sqlite3.connect(database)
    columns = ', '.join(f'{column} TEXT' for column in TAG_COLUMNS)
    connection.execute(
        f'CREATE TABLE tracks (audio_md5 TEXT NOT NULL, path TEXT PRIMARY KEY NOT NULL, last_seen TEXT NOT NULL, {columns})'
    )
    if cache:
        connection.execute('CREATE TABLE identity_cache (path TEXT PRIMARY KEY, size INTEGER, mtime_ns INTEGER, '
                           'audio_md5 TEXT, last_seen TEXT)')
    for album, rows in albums.items():
        for name, values in rows:
            path = f'{root}/{album}/{name}{extension}'
            connection.execute(
                f"INSERT INTO tracks VALUES ('x', ?, 't', {', '.join('?' * len(TAG_COLUMNS))})", (path, *values)
            )
            if cache:
                connection.execute("INSERT INTO identity_cache VALUES (?, 1, 1, 'x', 't')", (path,))
    connection.commit()
    connection.close()


def touch(path):
    """Make an empty file, with its folders."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, 'wb').close()


def rows_of(names=TRACKS, **changes):
    return [(name, tags(name[5:], number, **changes)) for number, name in enumerate(names, start=1)]


@pytest.fixture
def libs(tmp_path):
    """Lossless and Lossy roots, each with one album on disk and in its catalog (a mirror)."""
    lossless = str(tmp_path / 'Lossless')
    lossy = str(tmp_path / 'Lossy')
    for name in TRACKS:
        touch(f'{lossless}/{YES}/{name}.flac')
        touch(f'{lossy}/{YES}/{name}.mp3')
    make_catalog(f'{lossless}/catalog.db', lossless, {YES: rows_of()}, '.flac')
    make_catalog(f'{lossy}/catalog.db', lossy, {YES: rows_of()}, '.mp3', cache=True)
    return {'tmp': tmp_path, 'lossless': lossless, 'lossy': lossy}


@pytest.fixture
def fake_encoder(monkeypatch):
    """Replace the encoder: a 'converted' MP3 is an empty file, and every length matches."""
    def fake_convert_track(task):
        task.destination.parent.mkdir(parents=True, exist_ok=True)
        if task.destination.exists():
            return task, 'skipped', ''
        task.destination.write_bytes(b'')
        return task, 'converted', ''
    monkeypatch.setattr(lossy_convert, 'convert_track', fake_convert_track)
    monkeypatch.setattr(lossy_convert, 'check_encoder', lambda: None)


def arguments(libs, mode='dry-run', **extra):
    values = {
        'mode': mode, 'dir': libs['lossy'], 'lossless_root': libs['lossless'],
        'lossless_catalog': None, 'lossy_catalog': None, 'output_dir': str(libs['tmp']),
        'file_list_out': None, 'album_list_out': None, 'jobs': 1,
    }
    values.update(extra)
    return Namespace(**values)


def read_report(libs, name):
    with open(os.path.join(libs['tmp'], name), encoding='utf-8-sig', newline='') as handle:
        return list(csv.DictReader(handle))

################################################################################
### Small functions
################################################################################

def test_clean_tag_treats_none_as_empty_and_normalizes():
    assert clean_tag(None) == ''
    assert clean_tag('é') == 'é'
    assert clean_tag(' Yes ') == ' Yes '

def test_album_of_removes_the_disc_folder():
    assert album_of(f'{YES}/Disc 2/01 - A') == YES
    assert album_of(f'{YES}/01 - A') == YES
    assert album_of(f'{YES}/Disc 02/01 - A') == YES

def test_artist_of_is_the_third_folder():
    assert artist_of(YES) == 'Yes'
    assert artist_of('Rock') == ''

def test_in_scope():
    assert in_scope(YES, '')
    assert in_scope(YES, 'Rock')
    assert in_scope(YES, 'Rock/Progressive Rock')
    assert not in_scope(YES, 'Rock/Pro')
    assert not in_scope(YES, 'Jazz')

def test_group_by_album_groups_discs_together():
    grouped = group_by_album({f'{YES}/Disc 1/01 - A': (), f'{YES}/Disc 2/01 - B': (), 'Rock/Rock/X/[2000] Y/01 - C': ()})
    assert sorted(grouped) == [YES, 'Rock/Rock/X/[2000] Y']
    assert len(grouped[YES]) == 2

################################################################################
### Reading a catalog
################################################################################

def test_load_catalog_keys_are_relative_paths_without_the_extension(libs):
    loaded = load_catalog(f"{libs['lossless']}/catalog.db", libs['lossless'], '.flac')
    assert sorted(loaded) == [f'{YES}/{name}' for name in TRACKS]
    assert loaded[f'{YES}/02 - Clap'] == tags('Clap', 2)

def test_load_catalog_ignores_other_extensions(libs):
    loaded = load_catalog(f"{libs['lossless']}/catalog.db", libs['lossless'], '.mp3')
    assert loaded == {}

def test_load_catalog_rejects_a_catalog_built_from_another_folder(libs):
    with pytest.raises(ValueError, match='below'):
        load_catalog(f"{libs['lossless']}/catalog.db", '/somewhere/else', '.flac')

################################################################################
### Comparing an album
################################################################################

def test_identical_albums_are_a_mirror():
    assert compare_album(YES, album_tags(), album_tags()) is None

def test_no_lossy_album():
    difference = compare_album(YES, album_tags(), None)
    assert difference.reasons == [REASON_NO_LOSSY_ALBUM]
    assert difference.lossless_tracks == 3 and difference.lossy_tracks == 0

def test_missing_track():
    difference = compare_album(YES, album_tags(), album_tags(TRACKS[:2]))
    assert difference.reasons == [REASON_MISSING_TRACK]
    assert difference.missing == [f'{YES}/03 - Starship Trooper']

def test_extra_track():
    difference = compare_album(YES, album_tags(TRACKS[:2]), album_tags())
    assert difference.reasons == [REASON_EXTRA_TRACK]
    assert difference.extra == [f'{YES}/03 - Starship Trooper']

def test_a_renamed_track_is_missing_and_extra():
    lossy = album_tags()
    lossy[f'{YES}/02 - Clap!'] = lossy.pop(f'{YES}/02 - Clap')
    difference = compare_album(YES, album_tags(), lossy)
    assert difference.reasons == [REASON_MISSING_TRACK, REASON_EXTRA_TRACK]

def test_a_different_disc_folder_is_missing_and_extra():
    lossy = {track.replace(YES + '/', YES + '/Disc 1/'): value for track, value in album_tags().items()}
    assert compare_album(YES, album_tags(), lossy).reasons == [REASON_MISSING_TRACK, REASON_EXTRA_TRACK]

def test_tag_difference_names_the_track_and_the_tag():
    lossy = album_tags()
    track = f'{YES}/02 - Clap'
    lossy[track] = tags('Clap', 2, date='1972', genre='Rock')
    difference = compare_album(YES, album_tags(), lossy)
    assert difference.reasons == [REASON_TAG_DIFFERS]
    assert difference.tag_differences == ['02 - Clap: date, genre']

def test_tag_values_must_be_identical_not_just_similar():
    assert compare_album(YES, album_tags(), album_tags(album='the yes album')).reasons == [REASON_TAG_DIFFERS]
    assert compare_album(YES, album_tags(), album_tags(album='The Yes Album ')).reasons == [REASON_TAG_DIFFERS]

def test_find_differences_respects_the_scope():
    lossless = {YES: album_tags(), 'Jazz/Jazz/Miles/[1959] Kind of Blue': {'Jazz/Jazz/Miles/[1959] Kind of Blue/01 - A': tags('A')}}
    assert [d.album for d in find_differences(lossless, {}, '')] == sorted(lossless)
    assert [d.album for d in find_differences(lossless, {}, 'Jazz')] == ['Jazz/Jazz/Miles/[1959] Kind of Blue']

def test_find_lossy_only_splits_by_artist():
    lossless = {YES: album_tags()}
    lossy = {
        YES: album_tags(),
        'Rock/Rock/Yes/[1972] Fragile': {'a': (), 'b': ()},
        'Jazz/Jazz/Monk/[1957] Brilliant Corners': {'c': ()},
    }
    known, unique = find_lossy_only(lossless, lossy, '')
    assert known == [{'lossy_path': 'Rock/Rock/Yes/[1972] Fragile', 'artist': 'Yes', 'track_count': 2}]
    assert unique == [{'lossy_path': 'Jazz/Jazz/Monk/[1957] Brilliant Corners', 'artist': 'Monk', 'track_count': 1}]

################################################################################
### The lists
################################################################################

def test_write_lists_leaves_out_a_path_with_a_line_break(tmp_path):
    outcome = LiveOutcome(new_files=['/a/01 - A.mp3', '/a/02 - B\n.mp3'], new_albums=['/a'])
    args = Namespace(file_list_out=str(tmp_path / 'files.txt'), album_list_out=str(tmp_path / 'albums.txt'))
    write_lists(args, outcome)
    assert (tmp_path / 'files.txt').read_text() == '/a/01 - A.mp3\n'
    assert (tmp_path / 'albums.txt').read_text() == '/a\n'

################################################################################
### Dry run
################################################################################

def test_dry_run_of_a_mirror_writes_empty_reports(libs):
    run(arguments(libs))
    assert read_report(libs, MIRROR_REPORT) == []
    assert read_report(libs, LOSSY_ONLY_LOSSLESS_ARTIST_REPORT) == []
    assert read_report(libs, LOSSY_ONLY_UNIQUE_ARTIST_REPORT) == []
    assert not os.path.exists(os.path.join(libs['tmp'], DONE_REPORT))

def test_dry_run_lists_the_albums_and_changes_nothing(libs):
    other = 'Rock/Rock/Yes/[1972] Fragile'
    touch(f"{libs['lossless']}/{other}/01 - Roundabout.flac")
    make_catalog(f"{libs['lossless']}/catalog.db", libs['lossless'],
                 {YES: rows_of(), other: [('01 - Roundabout', tags('Roundabout'))]}, '.flac')
    make_catalog(f"{libs['lossy']}/catalog.db", libs['lossy'],
                 {YES: rows_of(TRACKS[:2], date='1972'), 'Jazz/Jazz/Monk/[1957] Brilliant Corners': [('01 - A', tags('A'))]},
                 '.mp3', cache=True)
    run(arguments(libs))
    rows = {row['album']: row for row in read_report(libs, MIRROR_REPORT)}
    assert rows[YES]['reason'] == f'{REASON_MISSING_TRACK} | {REASON_TAG_DIFFERS}'
    assert rows[YES]['missing_tracks'] == '03 - Starship Trooper'
    assert rows[other]['reason'] == REASON_NO_LOSSY_ALBUM
    assert rows[other]['lossless_path'] == f"{libs['lossless']}/{other}"
    assert [row['lossy_path'] for row in read_report(libs, LOSSY_ONLY_UNIQUE_ARTIST_REPORT)] == [
        'Jazz/Jazz/Monk/[1957] Brilliant Corners'
    ]
    assert os.path.exists(f"{libs['lossy']}/{YES}/03 - Starship Trooper.mp3")
    assert not os.path.exists(f"{libs['lossy']}/{other}")

def test_scope_limits_the_comparison_to_one_super_genre(libs):
    jazz = 'Jazz/Jazz/Miles/[1959] Kind of Blue'
    touch(f"{libs['lossless']}/{jazz}/01 - A.flac")
    make_catalog(f"{libs['lossless']}/catalog.db", libs['lossless'],
                 {YES: rows_of(), jazz: [('01 - A', tags('A'))]}, '.flac')
    os.makedirs(f"{libs['lossy']}/Jazz")
    run(arguments(libs, dir=f"{libs['lossy']}/Jazz"))
    assert [row['album'] for row in read_report(libs, MIRROR_REPORT)] == [jazz]

################################################################################
### Live run
################################################################################

def test_live_replaces_an_album_that_is_not_a_mirror(libs, fake_encoder):
    # Lossy lacks track 3, has an extra file, and a wrong tag.
    os.remove(f"{libs['lossy']}/{YES}/03 - Starship Trooper.mp3")
    touch(f"{libs['lossy']}/{YES}/04 - Extra.mp3")
    make_catalog(f"{libs['lossy']}/catalog.db", libs['lossy'],
                 {YES: rows_of(TRACKS[:2], date='1972') + [('04 - Extra', tags('Extra', 4))]}, '.mp3', cache=True)
    files, albums = str(libs['tmp'] / 'files.txt'), str(libs['tmp'] / 'albums.txt')
    run(arguments(libs, mode='live', file_list_out=files, album_list_out=albums))

    assert sorted(os.listdir(f"{libs['lossy']}/{YES}")) == [f'{name}.mp3' for name in TRACKS]
    assert read_report(libs, MIRROR_REPORT) == []
    assert [row['album'] for row in read_report(libs, DONE_REPORT)] == [YES]
    assert open(files).read().splitlines() == sorted(f"{libs['lossy']}/{YES}/{name}.mp3" for name in TRACKS)
    assert open(albums).read().splitlines() == [f"{libs['lossy']}/{YES}"]
    connection = sqlite3.connect(f"{libs['lossy']}/catalog.db")
    assert connection.execute('SELECT COUNT(*) FROM tracks').fetchone()[0] == 0
    assert connection.execute('SELECT COUNT(*) FROM identity_cache').fetchone()[0] == 0

def test_live_converts_a_lossless_album_with_no_lossy_album(libs, fake_encoder):
    other = 'Rock/Rock/Yes/[1972] Fragile'
    touch(f"{libs['lossless']}/{other}/01 - Roundabout.flac")
    touch(f"{libs['lossless']}/{other}/Setlist Info.txt")
    make_catalog(f"{libs['lossless']}/catalog.db", libs['lossless'],
                 {YES: rows_of(), other: [('01 - Roundabout', tags('Roundabout'))]}, '.flac')
    run(arguments(libs, mode='live'))
    assert sorted(os.listdir(f"{libs['lossy']}/{other}")) == ['01 - Roundabout.mp3', 'Setlist Info.txt']
    assert os.path.exists(f"{libs['lossy']}/{YES}/02 - Clap.mp3")

def test_live_leaves_the_lists_empty_when_nothing_is_converted(libs, fake_encoder):
    files = str(libs['tmp'] / 'files.txt')
    run(arguments(libs, mode='live', file_list_out=files, album_list_out=str(libs['tmp'] / 'albums.txt')))
    assert open(files).read() == ''

def test_live_refuses_an_album_when_the_lossy_catalog_is_out_of_date(libs, fake_encoder):
    touch(f"{libs['lossy']}/{YES}/04 - Added Since.mp3")
    make_catalog(f"{libs['lossy']}/catalog.db", libs['lossy'],
                 {YES: rows_of(TRACKS[:2])}, '.mp3', cache=True)
    with pytest.raises(RuntimeError, match='not finished'):
        run(arguments(libs, mode='live'))
    assert os.path.exists(f"{libs['lossy']}/{YES}/04 - Added Since.mp3")
    rows = read_report(libs, MIRROR_REPORT)
    assert 'out of date' in rows[0]['notes']

def test_live_refuses_an_album_with_no_flac_file(libs, fake_encoder):
    for name in TRACKS:
        os.remove(f"{libs['lossless']}/{YES}/{name}.flac")
    make_catalog(f"{libs['lossy']}/catalog.db", libs['lossy'], {YES: rows_of(TRACKS[:2])}, '.mp3', cache=True)
    os.remove(f"{libs['lossy']}/{YES}/03 - Starship Trooper.mp3")
    with pytest.raises(RuntimeError):
        run(arguments(libs, mode='live'))
    assert os.path.exists(f"{libs['lossy']}/{YES}/01 - Yours Is No Disgrace.mp3")
    assert 'no FLAC' in read_report(libs, MIRROR_REPORT)[0]['notes']

def test_live_finishes_an_album_that_an_earlier_run_left_unfinished(libs, fake_encoder):
    # The earlier run deleted the album's catalog rows and converted one track, then stopped.
    for name in TRACKS[1:]:
        os.remove(f"{libs['lossy']}/{YES}/{name}.mp3")
    make_catalog(f"{libs['lossy']}/catalog.db", libs['lossy'], {}, '.mp3', cache=True)
    run(arguments(libs, mode='live'))
    assert sorted(os.listdir(f"{libs['lossy']}/{YES}")) == [f'{name}.mp3' for name in TRACKS]

def test_live_reports_an_unexpected_mp3_in_the_converted_album(libs, fake_encoder):
    touch(f"{libs['lossy']}/{YES}/99 - Stray.mp3")
    make_catalog(f"{libs['lossy']}/catalog.db", libs['lossy'], {}, '.mp3', cache=True)
    with pytest.raises(RuntimeError):
        run(arguments(libs, mode='live'))
    assert 'unexpected MP3' in read_report(libs, MIRROR_REPORT)[0]['notes']

def test_live_stops_when_the_encoder_is_missing(libs, monkeypatch):
    monkeypatch.setattr(lossy_convert, 'check_encoder', lambda: 'ffmpeg was not found.')
    touch(f"{libs['lossless']}/Rock/Rock/A/[2000] B/01 - C.flac")
    make_catalog(f"{libs['lossless']}/catalog.db", libs['lossless'], {YES: rows_of(), 'Rock/Rock/A/[2000] B': [('01 - C', tags('C'))]}, '.flac')
    with pytest.raises(RuntimeError, match='ffmpeg'):
        run(arguments(libs, mode='live'))

@pytest.fixture
def console_logging():
    """Attach the tool's real console handler (INFO) for one test, then restore the root logger."""
    import logging
    from src import utils
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    utils.setup_logging('INFO', None)
    yield
    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)

def test_live_shows_a_progress_bar_and_not_the_album_names(libs, fake_encoder, console_logging, capsys):
    os.remove(f"{libs['lossy']}/{YES}/03 - Starship Trooper.mp3")
    make_catalog(f"{libs['lossy']}/catalog.db", libs['lossy'], {YES: rows_of(TRACKS[:2])}, '.mp3', cache=True)
    capsys.readouterr()
    run(arguments(libs, mode='live'))
    console = capsys.readouterr().err
    assert 'Mirroring albums' in console
    assert '1/1' in console
    assert YES not in console

def test_live_logs_each_album_at_debug_level(libs, fake_encoder, caplog):
    os.remove(f"{libs['lossy']}/{YES}/03 - Starship Trooper.mp3")
    make_catalog(f"{libs['lossy']}/catalog.db", libs['lossy'], {YES: rows_of(TRACKS[:2])}, '.mp3', cache=True)
    with caplog.at_level('DEBUG'):
        run(arguments(libs, mode='live'))
    assert any(record.levelname == 'DEBUG' and YES in record.getMessage() and 'missing-track' in record.getMessage()
               for record in caplog.records)

def test_live_still_reports_a_refused_album_on_the_console(libs, fake_encoder, console_logging, capsys):
    for name in TRACKS:
        os.remove(f"{libs['lossless']}/{YES}/{name}.flac")
    make_catalog(f"{libs['lossy']}/catalog.db", libs['lossy'], {YES: rows_of(TRACKS[:2])}, '.mp3', cache=True)
    os.remove(f"{libs['lossy']}/{YES}/03 - Starship Trooper.mp3")
    capsys.readouterr()
    with pytest.raises(RuntimeError):
        run(arguments(libs, mode='live'))
    console = capsys.readouterr().err
    assert 'Refused' in console
    assert YES in console
