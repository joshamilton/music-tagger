################################################################################
### test_utils.py
### Copyright (c) 2026, Joshua J Hamilton
################################################################################

################################################################################
### Import packages
################################################################################

import logging
import os
import unicodedata

import pytest

from src.utils import (
    MAX_TRACK_NAME_BYTES, album_folder_for_file, build_safe_filename, earliest_year, filenames_match,
    shortened_track_file_name,
    get_all_tag_values, get_audio_md5, get_repo_root, get_tag,
    has_untrimmed_whitespace, is_missing_checksum, load_album_list, load_file_list,
    map_albums, normalize_nfc, parse_disc_number, parse_track_number, rename_case_only,
    repair_missing_checksum, run_in_pool, setup_logging, strip_whitespace_defect,
    track_pad_width, walk_with_progress, write_album_list, write_file_list,
)

from tests.conftest import FakeAudio, FakeCompletedProcess, make_flac_side_effect, mock_sox_failure, mock_sox_success

@pytest.fixture(autouse=True)
def reset_root_logger():
    """Restore the root logger's handlers/level after each test, since
    setup_logging (like logging.basicConfig) mutates global state."""
    original_handlers = logging.root.handlers[:]
    original_level = logging.root.level
    yield
    logging.root.handlers = original_handlers
    logging.root.level = original_level

################################################################################
### get_audio_md5 / is_missing_checksum
################################################################################

def test_get_audio_md5_formats_as_32_char_hex():
    audio = FakeAudio({}, md5_signature=305441741)
    assert get_audio_md5(audio) == f"{305441741:032x}"
    assert len(get_audio_md5(audio)) == 32

def test_is_missing_checksum():
    assert is_missing_checksum('0' * 32) is True
    assert is_missing_checksum('a' * 32) is False

################################################################################
### earliest_year
################################################################################

def test_earliest_year():
    assert earliest_year(["1960-1967", "1970"]) == "1960"
    assert earliest_year(["1978"]) == "1978"
    assert earliest_year([None, ""]) is None

################################################################################
### filenames_match / normalize_nfc
################################################################################

def test_filenames_match_nfc_vs_nfd():
    nfc_name = unicodedata.normalize('NFC', "Böhm")
    nfd_name = unicodedata.normalize('NFD', "Böhm")
    assert nfc_name != nfd_name  # sanity check: genuinely different byte sequences
    assert filenames_match(nfc_name, nfd_name) is True

def test_filenames_match_different_names():
    assert filenames_match("Böhm", "Karajan") is False

def test_normalize_nfc_normalizes_string():
    nfd_name = unicodedata.normalize('NFD', "Böhm")
    assert normalize_nfc(nfd_name) == unicodedata.normalize('NFC', "Böhm")

def test_normalize_nfc_passes_through_non_string():
    assert normalize_nfc(None) is None

################################################################################
### build_safe_filename
################################################################################

def test_build_safe_filename_keeps_a_short_title():
    assert build_safe_filename("01", "So What") == "01 - So What.flac"
    assert build_safe_filename("01", "So What", ".mp3") == "01 - So What.mp3"


def test_build_safe_filename_replaces_forbidden_characters():
    assert build_safe_filename("01", 'A/B: C?') == "01 - A_B_ C_.flac"


def test_build_safe_filename_limit_is_200_bytes_without_the_extension():
    name = build_safe_filename("01", "x" * 500)
    stem = name[:-len(".flac")]
    assert MAX_TRACK_NAME_BYTES == 200
    assert len(stem.encode("utf-8")) == 200
    assert name.endswith(".flac")


def test_build_safe_filename_gives_flac_and_mp3_the_same_name_apart_from_the_extension():
    title = "Medley_ " + "Song (From 'A Show') _ " * 30
    flac = build_safe_filename("04", title, ".flac")
    mp3 = build_safe_filename("04", title, ".mp3")
    assert flac[:-len(".flac")] == mp3[:-len(".mp3")]
    assert len(mp3.encode("utf-8")) <= 205


def test_build_safe_filename_leaves_a_title_that_fits_exactly_unchanged():
    title = "y" * (MAX_TRACK_NAME_BYTES - len("01 - "))
    assert build_safe_filename("01", title) == f"01 - {title}.flac"
    assert build_safe_filename("01", title + "z") == f"01 - {title}.flac"


def test_build_safe_filename_does_not_split_a_multibyte_character():
    name = build_safe_filename("01", "\u00e9" * 300)  # two bytes each
    stem = name[:-len(".flac")]
    assert len(stem.encode("utf-8")) <= 200
    assert set(stem[len("01 - "):]) == {"\u00e9"}


def test_build_safe_filename_removes_white_space_left_at_the_cut():
    title = "a" * (MAX_TRACK_NAME_BYTES - len("01 - ") - 1) + " tail of the title"
    assert build_safe_filename("01", title) == f"01 - {'a' * (MAX_TRACK_NAME_BYTES - len('01 - ') - 1)}.flac"


def test_build_safe_filename_max_bytes_can_be_changed():
    assert build_safe_filename("01", "abcdefghij", max_bytes=10) == "01 - abcde.flac"


################################################################################
### get_tag / get_all_tag_values
################################################################################

def test_get_tag_first_present_key_case_insensitive():
    audio = FakeAudio({'ARTIST': ['Davis, Miles', 'Coltrane, John']})
    assert get_tag(audio, 'artist') == 'Davis, Miles'

def test_get_tag_missing_returns_none():
    assert get_tag(FakeAudio({'ALBUM': ['X']}), 'ARTIST') is None

def test_get_all_tag_values_single_value():
    audio = FakeAudio({'ARTIST': ['Davis, Miles']})
    assert get_all_tag_values(audio, 'ARTIST') == 'Davis, Miles'

def test_get_all_tag_values_joins_multiple_values_and_normalizes():
    nfd = unicodedata.normalize('NFD', "Björk")
    audio = FakeAudio({'ARTIST': ['Davis, Miles', nfd]})
    assert get_all_tag_values(audio, 'ARTIST') == 'Davis, Miles; ' + unicodedata.normalize('NFC', "Björk")

def test_get_all_tag_values_missing_returns_none():
    assert get_all_tag_values(FakeAudio({'ALBUM': ['X']}), 'ARTIST') is None

def test_get_all_tag_values_falls_back_to_later_key():
    audio = FakeAudio({'ALBUM ARTIST': ['Various Artists']})
    assert get_all_tag_values(audio, 'ALBUMARTIST', 'ALBUM ARTIST') == 'Various Artists'

def test_get_tag_preserves_leading_and_trailing_whitespace():
    # A stray space is a data defect the tool should be able to see and
    # flag, not silently clean up on read.
    audio = FakeAudio({'ARTIST': [' Davis, Miles ']})
    assert get_tag(audio, 'ARTIST') == ' Davis, Miles '

def test_get_tag_all_whitespace_value_treated_as_absent():
    audio = FakeAudio({'ARTIST': ['   '], 'ALBUM': ['X']})
    assert get_tag(audio, 'ARTIST') is None
    assert get_tag(audio, 'ARTIST', 'ALBUM') == 'X'

def test_get_all_tag_values_preserves_whitespace_and_drops_blank_values():
    audio = FakeAudio({'ARTIST': [' Davis, Miles', 'Coltrane, John ', '   ']})
    assert get_all_tag_values(audio, 'ARTIST') == ' Davis, Miles; Coltrane, John '

def test_has_untrimmed_whitespace():
    assert has_untrimmed_whitespace(' Davis, Miles') is True
    assert has_untrimmed_whitespace('Davis, Miles ') is True
    assert has_untrimmed_whitespace('  Davis, Miles') is True
    assert has_untrimmed_whitespace('Davis, Miles  ') is True
    assert has_untrimmed_whitespace('Davis, Miles') is False
    assert has_untrimmed_whitespace('') is False
    assert has_untrimmed_whitespace(None) is False

def test_has_untrimmed_whitespace_allows_one_trailing_space_after_an_ellipsis():
    # the library convention puts a space on each side of an ellipsis, so a
    # name that ends in '...' keeps one trailing space
    assert has_untrimmed_whitespace('For My Pain ... ') is False
    assert has_untrimmed_whitespace('Bringing Down the Light ... ') is False
    # a leading space is still a defect, and so is more than one trailing space
    assert has_untrimmed_whitespace(' ...And You Will Know Us by the Trail of Dead') is True
    assert has_untrimmed_whitespace('For My Pain ...  ') is True
    # an ellipsis with no trailing space is fine, and a space after other text is a defect
    assert has_untrimmed_whitespace('...And You Will Know Us') is False
    assert has_untrimmed_whitespace('Bringing Down the Light...') is False
    assert has_untrimmed_whitespace('Davis, Miles ') is True

def test_strip_whitespace_defect_trims_leading_and_trailing_whitespace():
    assert strip_whitespace_defect('  Sound...Star  ') == 'Sound...Star'
    assert strip_whitespace_defect(' ...And You Will Know Us') == '...And You Will Know Us'
    assert strip_whitespace_defect('Bringing Down the Light... ') == 'Bringing Down the Light... '  # one space after an ellipsis is kept
    assert strip_whitespace_defect('For My Pain ...   ') == 'For My Pain ... '
    assert strip_whitespace_defect('For My Pain ...') == 'For My Pain ...'  # never adds a space
    assert strip_whitespace_defect('AC/DC') == 'AC/DC'  # internal characters untouched
    assert strip_whitespace_defect('  Davis, Miles  ') == 'Davis, Miles'
    assert strip_whitespace_defect('Davis, Miles') == 'Davis, Miles'  # already clean: unchanged
    assert strip_whitespace_defect('') == ''
    assert strip_whitespace_defect(None) is None

################################################################################
### rename_case_only
################################################################################

def test_rename_case_only_aborts_on_real_collision(tmp_path):
    # rename_case_only is only entered once the caller believes dest
    # resolves to src. If that was wrong and dest is a separate file, the
    # move-aside re-check must catch it and put src back.
    src = tmp_path / "a.cue"
    src.write_text("a")
    dest = tmp_path / "b.cue"
    dest.write_text("b")

    errors = rename_case_only(str(src), str(dest))

    assert errors == ["destination already exists: " + str(dest)]
    assert src.read_text() == "a"
    assert dest.read_text() == "b"

################################################################################
### parse_disc_number / album_folder_for_file
################################################################################

def test_parse_disc_number_variants():
    assert parse_disc_number("Disc 1") == 1
    assert parse_disc_number("CD 10") == 10
    assert parse_disc_number("Disk 03") == 3
    assert parse_disc_number("Disc 1 - Bonus") == 1
    assert parse_disc_number("CD01") == 1
    assert parse_disc_number("Scans") is None

def test_album_folder_for_file_direct_and_via_disc():
    assert album_folder_for_file("/lib/Composer/Album/track.flac") == "/lib/Composer/Album"
    assert album_folder_for_file("/lib/Composer/Album/Disc 1/track.flac") == "/lib/Composer/Album"

################################################################################
### parse_track_number / track_pad_width
################################################################################

def test_parse_track_number_variants():
    assert parse_track_number("7") == 7
    assert parse_track_number("07") == 7
    assert parse_track_number("  7 ") == 7
    assert parse_track_number("7/12") == 7
    assert parse_track_number(7) == 7
    assert parse_track_number(7.0) == 7
    assert parse_track_number("7.0") == 7
    assert parse_track_number("") is None
    assert parse_track_number(None) is None
    assert parse_track_number("A1") is None
    assert parse_track_number(float("nan")) is None

def test_track_pad_width():
    assert track_pad_width([1, 2, 9]) == 1
    assert track_pad_width([1, 10]) == 2
    assert track_pad_width([1, 2, 100]) == 3
    assert track_pad_width([3, None, 5]) == 1
    assert track_pad_width([]) == 1
    assert track_pad_width([None, None]) == 1

################################################################################
### repair_missing_checksum
################################################################################

def test_repair_missing_checksum_success(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    mock_sox_success(mocker)
    original_audio = FakeAudio({}, md5_signature=0)
    mocker.patch('src.utils.FLAC', side_effect=make_flac_side_effect(
        {str(track): original_audio}, reencoded_md5_by_path={str(track): 555}))

    new_md5, error = repair_missing_checksum(str(track))

    assert new_md5 == f"{555:032x}"
    assert error is None
    assert original_audio.info.md5_signature == 555
    assert original_audio.saved is True

def test_repair_missing_checksum_sox_nonzero_exit(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    mock_sox_failure(mocker, stderr=b'sox FAIL formats: no handler for file extension')
    flac_mock = mocker.patch('src.utils.FLAC')

    new_md5, error = repair_missing_checksum(str(track))

    assert new_md5 is None
    assert 'no handler' in error
    flac_mock.assert_not_called()

def test_repair_missing_checksum_sox_empty_output(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    mocker.patch(
        'src.utils.subprocess.run',
        return_value=FakeCompletedProcess(returncode=0, stdout=b'', stderr=b''),
    )
    flac_mock = mocker.patch('src.utils.FLAC')

    new_md5, error = repair_missing_checksum(str(track))

    assert new_md5 is None
    assert error == "sox produced no output file"
    flac_mock.assert_not_called()

def test_repair_missing_checksum_sox_missing_binary(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    mocker.patch('src.utils.subprocess.run', side_effect=FileNotFoundError("no sox"))

    new_md5, error = repair_missing_checksum(str(track))

    assert new_md5 is None
    assert "could not run sox" in error

def test_repair_missing_checksum_reencoded_stream_still_missing(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    mock_sox_success(mocker)
    mocker.patch('src.utils.FLAC', side_effect=make_flac_side_effect(
        {}, reencoded_md5_by_path={str(track): 0}))

    new_md5, error = repair_missing_checksum(str(track))

    assert new_md5 is None
    assert "missing" in error

def test_repair_missing_checksum_write_back_fails(tmp_path, mocker):
    track = tmp_path / "01 - Track.flac"
    track.write_text("dummy")
    mock_sox_success(mocker)

    def fake_flac(path):
        if path == str(track):
            raise Exception("cannot open original file")
        return FakeAudio({}, md5_signature=555)

    mocker.patch('src.utils.FLAC', side_effect=fake_flac)

    new_md5, error = repair_missing_checksum(str(track))

    assert new_md5 is None
    assert "could not write it back" in error

################################################################################
### get_repo_root
################################################################################

def test_get_repo_root_points_at_the_repository_root():
    root = get_repo_root()
    assert os.path.isfile(os.path.join(root, 'src', 'utils.py'))

################################################################################
### setup_logging
################################################################################

def test_setup_logging_console_only_when_no_log_file():
    setup_logging('INFO', None)

    assert len(logging.root.handlers) == 1
    assert isinstance(logging.root.handlers[0], logging.StreamHandler)
    assert logging.root.handlers[0].level == logging.INFO

def test_setup_logging_adds_file_handler_always_at_debug(tmp_path):
    log_file = tmp_path / "run.log"
    setup_logging('WARNING', str(log_file))

    console_handlers = [h for h in logging.root.handlers if isinstance(h, logging.StreamHandler)
                         and not isinstance(h, logging.FileHandler)]
    file_handlers = [h for h in logging.root.handlers if isinstance(h, logging.FileHandler)]

    assert len(console_handlers) == 1
    assert console_handlers[0].level == logging.WARNING
    assert len(file_handlers) == 1
    assert file_handlers[0].level == logging.DEBUG

def test_setup_logging_file_captures_debug_regardless_of_console_level(tmp_path, capsys):
    log_file = tmp_path / "run.log"
    setup_logging('INFO', str(log_file))
    logger = logging.getLogger('test_setup_logging_module')

    logger.debug("only for the file")
    logger.info("visible on console too")

    console_output = capsys.readouterr().err
    assert "visible on console too" in console_output
    assert "only for the file" not in console_output

    file_contents = log_file.read_text()
    assert "only for the file" in file_contents
    assert "visible on console too" in file_contents
    assert "test_setup_logging_module" in file_contents  # detailed format includes the logger name

################################################################################
### walk_with_progress
################################################################################

def test_walk_with_progress_yields_same_tuples_as_os_walk(tmp_path):
    (tmp_path / "album_a").mkdir()
    (tmp_path / "album_a" / "track.flac").write_text("dummy")
    (tmp_path / "album_b").mkdir()

    expected = sorted(os.walk(str(tmp_path)))
    actual = sorted(walk_with_progress(str(tmp_path), desc="Testing"))

    assert actual == expected

def test_walk_with_progress_dirnames_pruning_still_works(tmp_path):
    (tmp_path / "keep").mkdir()
    (tmp_path / "skip").mkdir()
    (tmp_path / "skip" / "nested").mkdir()

    visited = []
    for dirpath, dirnames, _ in walk_with_progress(str(tmp_path), desc="Testing"):
        visited.append(dirpath)
        if os.path.basename(dirpath) == "skip":
            dirnames[:] = []  # prune: do not descend into skip/nested

    assert str(tmp_path / "skip" / "nested") not in visited

################################################################################
### find_album_folders / find_album_folders_quiet / is_album_folder
################################################################################

from src.utils import find_album_folders, find_album_folders_quiet, is_album_folder


def test_find_album_folders_deduplicates_repeated_walk_entries(tmp_path, mocker):
    # a directory walk should never yield the same path twice, but a
    # network share can (a bind mount, an alias, a listing glitch), and
    # every downstream consumer (a dry-run report, a live rename) assumes
    # one entry per unique album folder -- a repeated entry would
    # otherwise become a duplicate row and, in a live rename, a second
    # attempt on an already-moved source.
    album = tmp_path / "Artist" / "[1959] Album"
    album.mkdir(parents=True)
    (album / "01.flac").write_text("dummy")

    def fake_walk(*_args, **_kwargs):
        yield str(tmp_path), ["Artist"], []
        yield str(tmp_path / "Artist"), ["[1959] Album"], []
        yield str(album), [], ["01.flac"]
        yield str(album), [], ["01.flac"]  # the same folder, listed twice

    mocker.patch('src.utils.walk_with_progress', side_effect=fake_walk)

    assert find_album_folders(str(tmp_path), '.flac') == [str(album)]


def test_find_album_folders_quiet_finds_the_same_albums_with_no_progress_bar(tmp_path, mocker):
    album = tmp_path / "Artist" / "[1959] Album"
    album.mkdir(parents=True)
    (album / "01.flac").write_text("dummy")
    walk_spy = mocker.patch('src.utils.walk_with_progress')

    assert find_album_folders_quiet(str(tmp_path), '.flac') == [str(album)]
    walk_spy.assert_not_called()


def test_find_album_folders_does_not_descend_into_synology_eadir(tmp_path):
    album = tmp_path / "Artist" / "[1959] Album"
    album.mkdir(parents=True)
    (album / "01.flac").write_text("dummy")
    eadir = tmp_path / "Artist" / "@eaDir"
    eadir.mkdir()
    (eadir / "01.flac@SynoResource").write_text("dummy")

    assert find_album_folders(str(tmp_path), '.flac') == [str(album)]
    assert find_album_folders_quiet(str(tmp_path), '.flac') == [str(album)]


def test_is_album_folder_with_listing_does_no_io_for_a_plain_album(tmp_path, mocker):
    listdir_spy = mocker.spy(os, 'listdir')
    assert is_album_folder(str(tmp_path / "X"), '.flac', ["01.flac", "02.flac"], []) is True
    assert is_album_folder(str(tmp_path / "X"), '.flac', ["cover.jpg"], []) is False
    listdir_spy.assert_not_called()


def test_is_album_folder_with_listing_checks_disc_children_only_when_disc_like(tmp_path):
    album = tmp_path / "Box"
    disc = album / "Disc 1"
    disc.mkdir(parents=True)
    (disc / "01.flac").write_text("dummy")
    assert is_album_folder(str(album), '.flac', [], ["Disc 1"]) is True
    assert is_album_folder(str(album), '.flac', [], ["Artwork"]) is False


def test_find_album_folders_finds_mp3_albums_only_for_lossy(tmp_path):
    flat = tmp_path / "Artist" / "[2001] Flat"
    flat.mkdir(parents=True)
    (flat / "01.mp3").write_text("dummy")
    (flat / "02.MP3").write_text("dummy")
    boxed = tmp_path / "Artist" / "[2002] Box"
    (boxed / "Disc 1").mkdir(parents=True)
    (boxed / "Disc 1" / "01.mp3").write_text("dummy")

    assert find_album_folders(str(tmp_path), '.mp3') == [str(flat), str(boxed)]
    assert find_album_folders_quiet(str(tmp_path), '.mp3') == [str(flat), str(boxed)]
    # The flat MP3 album is not a FLAC album. A disc folder with any kind of
    # audio still marks its parent as an album; the walk then finds no FLAC
    # files there.
    assert find_album_folders(str(tmp_path), '.flac') == [str(boxed)]
    assert is_album_folder(str(flat), '.mp3') is True
    assert is_album_folder(str(flat), '.flac') is False

################################################################################
### map_albums / album-list cache
################################################################################

def test_map_albums_serial_and_threaded_agree(tmp_path):
    albums = [f"/lib/album{n}" for n in range(50)]

    def work(path):
        return path.upper()

    serial = map_albums(albums, work, jobs=1, desc="X")
    threaded = map_albums(albums, work, jobs=8, desc="X")
    assert sorted(serial) == sorted(threaded) == sorted(p.upper() for p in albums)


def test_map_albums_milestone_logging(caplog):
    albums = [str(n) for n in range(25)]
    with caplog.at_level(logging.INFO):
        map_albums(albums, lambda p: p, jobs=1, desc="Work",
                   milestone_every=10, milestone_logger=logging.getLogger("t"))
    milestones = [m for m in caplog.messages if "of 25 done" in m]
    assert milestones == ["Work: 10 of 25 done...", "Work: 20 of 25 done..."]


def test_write_then_load_album_list_round_trips(tmp_path):
    a = tmp_path / "A"
    b = tmp_path / "B"
    a.mkdir()
    b.mkdir()
    gone = tmp_path / "Gone"
    out = tmp_path / "albums.txt"

    write_album_list(str(out), [str(b), str(a), str(gone)])
    loaded = load_album_list(str(out))

    assert loaded == sorted([str(a), str(b)])  # missing path dropped


def test_load_album_list_missing_file_is_empty(tmp_path):
    assert load_album_list(str(tmp_path / "nope.txt")) == []


def test_write_then_load_file_list_round_trips(tmp_path):
    a = tmp_path / "a.flac"
    b = tmp_path / "b.flac"
    a.write_text("x")
    b.write_text("x")
    gone = tmp_path / "gone.flac"
    out = tmp_path / "files.txt"

    write_file_list(str(out), [str(b), str(a), str(gone)])
    loaded = load_file_list(str(out))

    assert loaded == sorted([str(a), str(b)])  # missing path dropped


def test_load_file_list_missing_file_is_empty(tmp_path):
    assert load_file_list(str(tmp_path / "nope.txt")) == []


def test_run_in_pool_serial_and_threaded_agree():
    items = [f"item{n}" for n in range(50)]

    def work(item):
        return item.upper()

    serial = run_in_pool(items, work, jobs=1, desc="X", unit="thing")
    threaded = run_in_pool(items, work, jobs=8, desc="X", unit="thing")
    assert sorted(serial) == sorted(threaded) == sorted(i.upper() for i in items)


def test_run_in_pool_milestone_logging(caplog):
    items = [str(n) for n in range(25)]
    with caplog.at_level(logging.INFO):
        run_in_pool(items, lambda p: p, jobs=1, desc="Work", unit="thing",
                    milestone_every=10, milestone_logger=logging.getLogger("t"))
    milestones = [m for m in caplog.messages if "of 25 done" in m]
    assert milestones == ["Work: 10 of 25 done...", "Work: 20 of 25 done..."]

@pytest.mark.parametrize('jobs', [1, 8])
def test_run_in_pool_on_result_sees_every_result_in_the_calling_thread(jobs):
    import threading
    items = list(range(40))
    seen = []
    threads = set()

    def on_result(result):
        seen.append(result)
        threads.add(threading.get_ident())

    results = run_in_pool(items, lambda n: n * 2, jobs=jobs, on_result=on_result)
    assert sorted(seen) == sorted(results) == [n * 2 for n in items]
    assert threads == {threading.get_ident()}


def test_find_audio_files_matches_one_extension_in_any_case(tmp_path):
    from src.utils import find_audio_files
    (tmp_path / "Album" / "@eaDir").mkdir(parents=True)
    for name in ("01 - A.mp3", "02 - B.MP3", "03 - C.flac", "cover.jpg"):
        (tmp_path / "Album" / name).write_text("x")
    (tmp_path / "Album" / "@eaDir" / "01 - A.mp3").write_text("x")
    assert find_audio_files(str(tmp_path), '.mp3') == [
        str(tmp_path / "Album" / "01 - A.mp3"), str(tmp_path / "Album" / "02 - B.MP3"),
    ]
    assert find_audio_files(str(tmp_path), '.flac') == [str(tmp_path / "Album" / "03 - C.flac")]

################################################################################
### scan_album_tree
################################################################################

from src.schema import get_library_format
from src.utils import album_subfolder_keepmap, scan_album_tree

LOSSLESS = get_library_format('lossless')
LOSSY = get_library_format('lossy')


def test_scan_album_tree_single_disc(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    (album / "01 - A.flac").write_text("x")
    (album / "02 - B.flac").write_text("x")
    (album / "rip.cue").write_text("x")
    (album / "rip.log").write_text("x")
    art = album / "Artwork"
    art.mkdir()
    (art / "front.jpg").write_text("x")

    flac_files, subfolders, cue_log_by_dir = scan_album_tree(str(album), LOSSLESS)

    assert [name for _d, name in flac_files] == ["01 - A.flac", "02 - B.flac"]
    assert subfolders == {"Artwork": False}          # no keep-list file inside
    assert cue_log_by_dir == {str(album): (["rip.cue"], ["rip.log"])}


def test_scan_album_tree_multi_disc_and_keep_subfolder(tmp_path):
    album = tmp_path / "Album"
    d1 = album / "Disc 1"
    d2 = album / "Disc 2"
    d1.mkdir(parents=True)
    d2.mkdir(parents=True)
    (d1 / "01 - A.flac").write_text("x")
    (d1 / "img.cue").write_text("x")
    (d2 / "01 - B.flac").write_text("x")
    bonus = album / "Bonus"
    bonus.mkdir()
    (bonus / "extra.flac").write_text("x")

    flac_files, subfolders, cue_log_by_dir = scan_album_tree(str(album), LOSSLESS)

    assert {name for _d, name in flac_files} == {"01 - A.flac", "01 - B.flac", "extra.flac"}
    assert subfolders == {"Disc 1": True, "Disc 2": True, "Bonus": True}
    assert cue_log_by_dir[str(d1)] == (["img.cue"], [])
    assert cue_log_by_dir[str(d2)] == ([], [])
    assert str(bonus) not in cue_log_by_dir  # not a disc folder


def test_scan_album_tree_ignores_synology_eadir(tmp_path):
    # Synology mirrors every folder it indexes into a hidden @eaDir sibling;
    # it must never show up as a bogus non-disc subfolder of the album.
    album = tmp_path / "Album"
    album.mkdir()
    (album / "01 - A.flac").write_text("x")
    eadir = album / "@eaDir"
    eadir.mkdir()
    (eadir / "01 - A.flac@SynoResource").write_text("x")

    flac_files, subfolders, _cue_log_by_dir = scan_album_tree(str(album), LOSSLESS)

    assert [name for _d, name in flac_files] == ["01 - A.flac"]
    assert "@eaDir" not in subfolders


def test_scan_album_tree_lossy_uses_the_lossy_allow_list(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    (album / "01 - A.mp3").write_text("x")
    (album / "02 - B.mp3").write_text("x")
    (album / "stray.flac").write_text("x")
    (album / "rip.cue").write_text("x")
    (album / "rip.log").write_text("x")
    for name, file_name in (
        ("Bonus", "extra.mp3"), ("Booklet", "scan.pdf"), ("Leftover FLAC", "01.flac"),
        ("Rip", "rip.cue"), ("Notes", "README.txt"),
    ):
        (album / name).mkdir()
        (album / name / file_name).write_text("x")

    audio_files, subfolders, cue_log_by_dir = scan_album_tree(str(album), LOSSY)

    assert [name for _d, name in audio_files if _d == str(album)] == ["01 - A.mp3", "02 - B.mp3"]
    # Only an allowed extension (.mp3, .pdf) keeps a subfolder; a .flac or
    # .cue is not allowed in lossy, and an allowed name such as README.txt
    # does not count.
    assert subfolders == {
        "Bonus": True, "Booklet": True, "Leftover FLAC": False, "Rip": False, "Notes": False,
    }
    # CUE and LOG files are not allowed in lossy, so none are listed.
    assert cue_log_by_dir == {str(album): ([], [])}
    assert album_subfolder_keepmap(str(album), LOSSY) == subfolders


def test_album_subfolder_keepmap_lossless_keeps_flac_cue_log_pdf_only(tmp_path):
    album = tmp_path / "Album"
    for name, file_name in (
        ("Bonus", "extra.flac"), ("Rip", "rip.log"), ("MP3s", "01.mp3"), ("Art", "front.jpg"),
    ):
        (album / name).mkdir(parents=True)
        (album / name / file_name).write_text("x")
    (album / "Disc 1").mkdir()

    # An empty disc folder holds nothing to keep.
    assert album_subfolder_keepmap(str(album), LOSSLESS) == {
        "Art": False, "Bonus": True, "Disc 1": False, "MP3s": False, "Rip": True,
    }


def test_disc_folders_read_true_only_for_audio_or_a_pdf_not_for_cue_and_log(tmp_path):
    album = tmp_path / "Album"
    for name, files in (
        ("Disc 1", ["01 - A.flac", "rip.cue"]),     # audio
        ("Disc 2", ["rip.cue", "rip.log"]),         # only cue and log
        ("Disc 3", []),                             # empty
        ("Disc 4", ["scans.pdf"]),                  # a pdf
    ):
        (album / name).mkdir(parents=True)
        for file_name in files:
            (album / name / file_name).write_text("x")

    expected = {"Disc 1": True, "Disc 2": False, "Disc 3": False, "Disc 4": True}
    assert scan_album_tree(str(album), LOSSLESS)[1] == expected
    assert album_subfolder_keepmap(str(album), LOSSLESS) == expected

def test_setup_logging_starts_the_log_file_fresh(tmp_path):
    log_file = tmp_path / "run.log"
    log_file.write_text("a line from an earlier run\n")

    setup_logging('INFO', str(log_file))
    logging.getLogger('test_setup_logging_module').info("this run")
    for handler in logging.root.handlers:
        handler.flush()

    contents = log_file.read_text()
    assert "a line from an earlier run" not in contents
    assert "this run" in contents


def test_shortened_track_file_name_cuts_the_name_to_the_limit():
    old_name = "01 - " + "x" * 400 + ".mp3"
    new_name = shortened_track_file_name(old_name, "x" * 400)
    assert new_name == build_safe_filename("01", "x" * 400, ".mp3")
    assert len(new_name[:-len(".mp3")].encode()) == 200


def test_shortened_track_file_name_is_none_for_a_title_that_fits_or_a_name_already_cut():
    assert shortened_track_file_name("01 - So What.flac", "So What") is None
    cut_name = build_safe_filename("01", "x" * 400)
    assert shortened_track_file_name(cut_name, "x" * 400) is None


def test_shortened_track_file_name_is_none_without_a_leading_number():
    assert shortened_track_file_name("So What.flac", "x" * 400) is None
