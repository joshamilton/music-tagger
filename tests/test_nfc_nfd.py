################################################################################
### test_nfc_nfd.py
### The Synology volume stores accented names in NFC; macOS shows them as NFD
### over SMB. A lookup finds an entry only by the spelling its mount uses, and a
### local macOS drive finds both, so these tests use a fake file system.
################################################################################

import os
import sqlite3
import unicodedata

import pytest
from mutagen.flac import FLAC

from src.audio_backend import NFCFLAC
from src.catalog import create_tracks_table, ensure_library_type, upsert_tracks
from src.disc_track import rename_track_file
from src.schema import get_schema
from src.standardize_popular import apply_genre_move
from src.utils import nfc_values, real_path, rename_within, resolve_entry

POPULAR = get_schema('popular')

ARTIST = "Bechet, Sidney"
ALBUM_OLD = "[1953] Rendez-Vous avec Sidney Bechet et André Réwéliotty"
ALBUM_NEW = "[1953] Rendez-Vous Avec Sidney Bechet Et André Réwéliotty"
ROOT = "/lib"
PARENT = f"{ROOT}/Jazz/Dixieland Jazz/{ARTIST}/Studio"


def nfc(text):
    return unicodedata.normalize('NFC', text)


def nfd(text):
    return unicodedata.normalize('NFD', text)


class FakeShare:
    """
    A file system that finds an entry only by the spelling it is stored in.

    form='NFD' is the macOS view of the share: every name is presented in NFD.
    form='NFC' is the Docker view (Linux, on the volume itself): every name is
    kept in NFC. A name created in either form is stored in the view's form.
    """

    def __init__(self, form):
        self.form = form
        self.dirs = set()
        self.files = set()

    def stored(self, path):
        return unicodedata.normalize(self.form, path)

    def add_dir(self, path):
        path = self.stored(path)
        while path and path != os.sep:
            self.dirs.add(path)
            path = os.path.dirname(path)

    def add_file(self, path):
        path = self.stored(path)
        self.add_dir(os.path.dirname(path))
        self.files.add(path)

    def lexists(self, path):
        return path in self.dirs or path in self.files

    def isdir(self, path):
        return path in self.dirs

    def isfile(self, path):
        return path in self.files

    def listdir(self, path):
        if path not in self.dirs:
            raise FileNotFoundError(path)
        return sorted({
            os.path.basename(entry) for entry in self.dirs | self.files
            if os.path.dirname(entry) == path and entry != path
        })

    def samefile(self, first, second):
        if not (self.lexists(first) and self.lexists(second)):
            raise FileNotFoundError(first)
        return first == second

    def makedirs(self, path, exist_ok=False):
        self.add_dir(path)

    def rename(self, src, dest):
        if not self.lexists(src):
            raise FileNotFoundError(src)
        dest = self.stored(dest)
        for entry in sorted(self.dirs | self.files, key=len):
            if entry == src or entry.startswith(src + os.sep):
                moved = dest + entry[len(src):]
                if entry in self.dirs:
                    self.dirs.discard(entry)
                    self.dirs.add(moved)
                else:
                    self.files.discard(entry)
                    self.files.add(moved)

    def install(self, mocker):
        mocker.patch.object(os.path, 'lexists', self.lexists)
        mocker.patch.object(os.path, 'exists', self.lexists)
        mocker.patch.object(os.path, 'isdir', self.isdir)
        mocker.patch.object(os.path, 'isfile', self.isfile)
        mocker.patch.object(os.path, 'samefile', self.samefile)
        mocker.patch.object(os, 'listdir', self.listdir)
        mocker.patch.object(os, 'makedirs', self.makedirs)
        mocker.patch.object(os, 'rename', self.rename)
        mocker.patch.object(os, 'rmdir', lambda path: None)
        return self


@pytest.fixture(params=['NFD', 'NFC'])
def share(request, mocker):
    """The fake share, once as the macOS view and once as the Docker view."""
    return FakeShare(request.param).install(mocker)


@pytest.fixture
def mac_share(mocker):
    return FakeShare('NFD').install(mocker)


################################################################################
### nfc_values
################################################################################

def test_nfc_values_normalizes_strings_and_passes_other_values_through():
    assert nfc_values([nfd("André"), 7, None]) == [nfc("André"), 7, None]


################################################################################
### resolve_entry and real_path
################################################################################

def test_resolve_entry_finds_the_entry_in_the_form_the_mount_lists(share):
    share.add_dir(f"{PARENT}/{ALBUM_OLD}")
    assert resolve_entry(share.stored(PARENT), nfc(ALBUM_OLD)) == share.stored(ALBUM_OLD)
    assert resolve_entry(share.stored(PARENT), nfd(ALBUM_OLD)) == share.stored(ALBUM_OLD)


def test_resolve_entry_returns_none_for_a_missing_entry(share):
    share.add_dir(PARENT)
    assert resolve_entry(PARENT, "Nothing Here é") is None
    assert resolve_entry(PARENT, "nothing") is None


def test_real_path_resolves_every_accented_component(share):
    # An artist folder and an album folder that are both accented, as in a path
    # read from a catalog built in Docker.
    share.add_file(f"{ROOT}/Jazz/Réwéliotty, André/{ALBUM_OLD}/01 - Café.flac")
    asked = nfc(f"{ROOT}/Jazz/Réwéliotty, André/{ALBUM_OLD}/01 - Café.flac")
    assert real_path(asked) == share.stored(asked)


def test_real_path_ascii_path_costs_no_listing(share, mocker):
    share.add_file(f"{ROOT}/a/01 - Song.flac")
    spy = mocker.spy(share, 'listdir')
    assert real_path(f"{ROOT}/a/01 - Song.flac") == f"{ROOT}/a/01 - Song.flac"
    assert real_path(f"{ROOT}/a/missing.flac") is None
    assert spy.call_count == 0


def test_the_fake_share_reproduces_the_bug_a_local_drive_hides(mac_share):
    # On the macOS view a lookup by the NFC spelling misses an NFD entry.
    mac_share.add_dir(f"{PARENT}/{ALBUM_OLD}")
    assert not os.path.isdir(nfc(f"{PARENT}/{ALBUM_OLD}"))
    assert os.path.isdir(nfd(f"{PARENT}/{ALBUM_OLD}"))
    assert real_path(nfc(f"{PARENT}/{ALBUM_OLD}")) == nfd(f"{PARENT}/{ALBUM_OLD}")


################################################################################
### Folder renames: apply_genre_move
################################################################################

def test_apply_genre_move_renames_an_accented_folder_from_nfc_paths(share):
    share.add_file(f"{PARENT}/{ALBUM_OLD}/01 - Song.flac")
    row = {'path': nfc(f"{PARENT}/{ALBUM_OLD}"), 'new_path': nfc(f"{PARENT}/{ALBUM_NEW}")}
    assert apply_genre_move(row, ROOT) == []
    assert share.isdir(share.stored(f"{PARENT}/{ALBUM_NEW}"))
    assert not share.isdir(share.stored(f"{PARENT}/{ALBUM_OLD}"))
    assert share.isfile(share.stored(f"{PARENT}/{ALBUM_NEW}/01 - Song.flac"))


def test_apply_genre_move_sees_a_destination_stored_in_the_other_form(share):
    share.add_dir(f"{PARENT}/{ALBUM_OLD}")
    share.add_dir(f"{PARENT}/{ALBUM_NEW}")
    row = {'path': nfc(f"{PARENT}/{ALBUM_OLD}"), 'new_path': nfc(f"{PARENT}/{ALBUM_NEW}")}
    errors = apply_genre_move(row, ROOT)
    assert len(errors) == 1 and errors[0].startswith("destination already exists")
    assert share.isdir(share.stored(f"{PARENT}/{ALBUM_OLD}"))


def test_apply_genre_move_reports_a_source_that_is_really_missing(share):
    share.add_dir(PARENT)
    row = {'path': nfc(f"{PARENT}/{ALBUM_OLD}"), 'new_path': nfc(f"{PARENT}/{ALBUM_NEW}")}
    assert apply_genre_move(row, ROOT)[0].startswith("missing source")


################################################################################
### File and folder renames inside a folder
################################################################################

def test_rename_within_finds_an_nfd_entry_from_an_nfc_old_name(share):
    share.add_file(f"{PARENT}/01 - Café Au Lait.flac")
    errors = rename_within(share.stored(PARENT), nfc("01 - Café Au Lait.flac"), nfc("02 - Café Au Lait.flac"), True)
    assert errors == []
    assert share.isfile(share.stored(f"{PARENT}/02 - Café Au Lait.flac"))


def test_rename_within_refuses_to_replace_a_file_stored_in_the_other_form(share):
    share.add_file(f"{PARENT}/01 - Café.flac")
    share.add_file(f"{PARENT}/02 - Café.flac")
    errors = rename_within(share.stored(PARENT), "01 - Café.flac", "02 - Café.flac", True)
    assert len(errors) == 1 and errors[0].startswith("destination already exists")
    assert share.isfile(share.stored(f"{PARENT}/01 - Café.flac"))


def test_rename_track_file_reports_a_target_stored_in_the_other_form(share):
    share.add_file(f"{PARENT}/007 - Café.flac")
    share.add_file(f"{PARENT}/07 - Café.flac")
    error = rename_track_file(share.stored(f"{PARENT}/07 - Café.flac"), "007")
    assert error is not None and error.startswith("cannot rename track file, target already exists")


################################################################################
### Tag writes are NFC
################################################################################

def test_nfcflac_stores_an_nfd_value_as_nfc(mocker):
    stored = mocker.patch.object(FLAC, '__setitem__')
    audio = NFCFLAC.__new__(NFCFLAC)
    audio['ALBUM'] = nfd("Réwéliotty")
    audio['ARTIST'] = [nfd("André"), "Plain"]
    assert stored.call_args_list[0].args == ('ALBUM', [nfc("Réwéliotty")])
    assert stored.call_args_list[1].args == ('ARTIST', [nfc("André"), "Plain"])


################################################################################
### The catalog stores NFC paths
################################################################################

def test_upsert_tracks_stores_an_nfc_path_and_keeps_the_row_path(tmp_path):
    conn = sqlite3.connect(':memory:')
    ensure_library_type(conn, POPULAR)
    create_tracks_table(conn, POPULAR)
    walked = nfd("/music/Lossless/Jazz/Bechet, Sidney/Studio/[1953] André/01 - Song.flac")
    row = dict(audio_md5='a' * 32, path=walked, artist='A', album_artist='A', album='B', title='C',
               date='2000', genre='Rock', track_number='1', disc_number='1')
    upsert_tracks(conn, [row], '2026-01-01T00:00:00', POPULAR)
    stored = conn.execute("SELECT path FROM tracks").fetchone()[0]
    assert stored == nfc(walked)
    assert row['path'] == walked
    conn.close()
