################################################################################
### test_standardize.py
### Copyright (c) 2026, Joshua J Hamilton
################################################################################

################################################################################
### Import packages
################################################################################

import csv
import os
import unicodedata
from argparse import Namespace

import pytest

from src.utils import find_cue_log_files
from src.standardize import (
    CSV_FIELDNAMES,
    LiveResult,
    _collect_and_normalize_album,
    _rename_track_file,
    _standardize_albums,
    _stage_disc_number,
    _stage_soloists_normalization,
    _stage_track_number,
    add_track_tags_to_uniques,
    album_folder_for_file,
    analyze_album,
    apply_album_rename,
    apply_disc_renames_for_album,
    apply_file_rename,
    apply_plan_live,
    apply_plan_live_for_albums,
    apply_rename_rows,
    apply_retag_mappings,
    build_disc_mappings,
    build_performance_info,
    build_plan_from_dir,
    collect_track_tags,
    compute_retag_updates,
    cue_log_plan_rows,
    detect_file_list_kind,
    disc_pad_width,
    earliest_year,
    empty_unique_tag_sets,
    flip_to_last_first,
    format_conductor,
    format_soloists,
    load_retag_mappings,
    normalize_soloists_field,
    parse_disc_number,
    planned_renames_from_dir,
    read_rename_list,
    read_scoped_album_paths,
    remap_soloists_field,
    resolve_album_list,
    resolve_album_title,
    run,
    sanitize_component,
    standardize_album,
    write_unique_tag_lists,
)

################################################################################
### Helpers
################################################################################

def make_disc_with_flac(parent, name):
    """Create a disc-like folder containing a dummy .flac file."""
    disc_path = parent / name
    disc_path.mkdir()
    (disc_path / "01 - Track.flac").write_text("dummy")
    return disc_path


def tags(**kwargs):
    base = {
        'year': None,
        'album': None,
        'orchestra': None,
        'conductor': None,
        'soloists': None,
    }
    base.update(kwargs)
    return base


def empty_plan_fields(**overrides):
    """Default empty CSV plan fields for file-list fixtures."""
    row = {key: '' for key in CSV_FIELDNAMES}
    row.update(overrides)
    return row

################################################################################
### parse_disc_number
################################################################################

def test_parse_disc_number_variants():
    assert parse_disc_number("Disc 1") == 1
    assert parse_disc_number("CD 10") == 10
    assert parse_disc_number("Disk 03") == 3
    assert parse_disc_number("Disc 1 - Bonus") == 1
    assert parse_disc_number("CD01") == 1
    assert parse_disc_number("Scans") is None
    assert parse_disc_number("Booklet") is None


def test_album_folder_for_file_direct_and_via_disc():
    assert album_folder_for_file("/lib/Composer/Album/track.flac") == "/lib/Composer/Album"
    assert (
        album_folder_for_file("/lib/Composer/Album/Disc 1/track.flac")
        == "/lib/Composer/Album"
    )

################################################################################
### build_disc_mappings
################################################################################

def test_build_mappings_padding_and_stripping(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    make_disc_with_flac(album, "CD 1")
    make_disc_with_flac(album, "Disc 10 - Bonus")

    mappings = build_disc_mappings(str(album))
    by_original = {m['original_name']: m for m in mappings}

    assert by_original["CD 1"]["path"] == str(album)
    assert by_original["CD 1"]["new_name"] == "Disc 01"
    assert by_original["CD 1"]["needs_rename"] is True
    assert by_original["CD 1"]["type"] == "disc"
    assert by_original["Disc 10 - Bonus"]["new_name"] == "Disc 10"
    assert by_original["Disc 10 - Bonus"]["needs_rename"] is True


def test_build_mappings_skip_if_already_correct(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    make_disc_with_flac(album, "Disc 1")
    make_disc_with_flac(album, "Disc 2")

    mappings = build_disc_mappings(str(album))
    assert all(m["needs_rename"] is False for m in mappings)
    assert {m["new_name"] for m in mappings} == {"Disc 1", "Disc 2"}


def test_build_mappings_cd_and_disk_to_disc(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    make_disc_with_flac(album, "CD 1")
    make_disc_with_flac(album, "Disk 2")

    mappings = build_disc_mappings(str(album))
    names = {m["new_name"] for m in mappings}
    assert names == {"Disc 1", "Disc 2"}


def test_build_mappings_ignores_non_disc_and_empty_disc(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    make_disc_with_flac(album, "Disc 1")
    (album / "Scans.pdf").write_text("pdf")
    empty_disc = album / "Disc 2"
    empty_disc.mkdir()

    mappings = build_disc_mappings(str(album))
    assert len(mappings) == 1
    assert mappings[0]["original_name"] == "Disc 1"

################################################################################
### Soloists / year / performance templates
################################################################################

def test_format_soloists_flip_sort_join():
    raw = "Ax, Emmanual; Stern, Isaac; Laredo, Jamie; Ma, Yo-Yo"
    result = format_soloists(raw)
    assert result == "Emmanual Ax, Jamie Laredo, Yo-Yo Ma, and Isaac Stern"


def test_format_soloists_one_and_two():
    assert format_soloists("Leonhardt, Gustav") == "Gustav Leonhardt"
    assert format_soloists("Ax, Emmanual; Stern, Isaac") == "Emmanual Ax and Isaac Stern"


def test_flip_to_last_first():
    assert flip_to_last_first("Isaac Stern") == "Stern, Isaac"
    assert flip_to_last_first("Yo-Yo Ma") == "Ma, Yo-Yo"
    assert flip_to_last_first("Jean Pierre Rampal") == "Rampal, Jean Pierre"
    assert flip_to_last_first("Stern, Isaac") == "Stern, Isaac"
    assert flip_to_last_first("Cher") == "Cher"


def test_normalize_soloists_field_flip_sort_join():
    raw = "Isaac Stern; Ax, Emmanual; Yo-Yo Ma"
    assert normalize_soloists_field(raw) == "Ax, Emmanual; Ma, Yo-Yo; Stern, Isaac"


def test_normalize_soloists_field_dedupes_after_flip():
    raw = "Isaac Stern; Stern, Isaac; Stern, Isaac"
    assert normalize_soloists_field(raw) == "Stern, Isaac"


def test_normalize_soloists_field_no_op_when_already_sorted():
    raw = "Ax, Emmanual; Stern, Isaac"
    assert normalize_soloists_field(raw) == raw


def test_normalize_soloists_field_empty_input():
    assert normalize_soloists_field(None) is None
    assert normalize_soloists_field('') == ''


def test_format_conductor_flip():
    assert format_conductor("Ansermet, Ernest") == "Ernest Ansermet"
    assert format_conductor("Trevor Pinnock") == "Trevor Pinnock"
    assert format_conductor(None) is None


def test_sanitize_component_colon_slash():
    assert sanitize_component("Schubert: 'Trout'") == "Schubert - 'Trout'"
    assert sanitize_component("A/B\\C") == "A-B-C"


def test_earliest_year():
    assert earliest_year(["1960-1967", "1970"]) == "1960"
    assert earliest_year(["1978"]) == "1978"
    assert earliest_year([None, ""]) is None


def test_build_performance_info_templates():
    assert build_performance_info("O", None, None) == ("O", None)
    assert build_performance_info("O", "C", None) == ("O with C", None)
    assert build_performance_info("O", None, "S") == ("O with S", None)
    assert build_performance_info(None, None, "S") == ("S", None)
    assert build_performance_info("O", "C", "S") == ("O with C and S", None)
    assert build_performance_info(None, "C", "S") == ("C with S", None)


def test_build_performance_info_flag_cases():
    assert build_performance_info(None, None, None)[1]
    assert build_performance_info(None, "C", None)[1]


def test_analyze_album_planned(tmp_path):
    album = tmp_path / "Old Name"
    album.mkdir()
    track_tags = [
        tags(year="1960", album="Organ Works", soloists="Alain, Marie-Claire"),
        tags(year="1965", album="Organ Works", soloists="Alain, Marie-Claire"),
    ]
    row = analyze_album(str(album), track_tags=track_tags)
    assert row["status"] == "planned"
    assert row["year_chosen"] == "1960"
    assert row["album_chosen"] == "Organ Works"
    assert row["soloist_chosen"] == "Marie-Claire Alain"
    assert row["performance_info"] == "Marie-Claire Alain"
    assert row["path"] == str(tmp_path)
    assert row["original_name"] == "Old Name"
    assert row["new_name"] == "[1960] Organ Works (Marie-Claire Alain)"


def test_analyze_album_orchestra_with_conductor(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    row = analyze_album(
        str(album),
        track_tags=[tags(
            year="1982",
            album="Brandenburg Concertos",
            orchestra="English Concert",
            conductor="Pinnock, Trevor",
        )],
    )
    assert row["status"] == "planned"
    assert row["orchestra_chosen"] == "English Concert"
    assert row["conductor_chosen"] == "Trevor Pinnock"
    assert row["soloist_chosen"] == ""
    assert row["performance_info"] == "English Concert with Trevor Pinnock"


def test_analyze_album_skipped_when_names_differ_only_by_normalization(tmp_path):
    # The on-disk folder name is stored decomposed (NFD); the tag-built name
    # comes back precomposed (NFC), the way write.py normalizes tags. Same
    # text, different encoding -- must not be treated as a needed rename.
    canonical_name = "[1959] 46 Symphonies (Berlin Philharmonic with Karl Böhm)"
    on_disk_name = unicodedata.normalize('NFD', canonical_name)
    album = tmp_path / on_disk_name
    album.mkdir()
    row = analyze_album(
        str(album),
        track_tags=[tags(
            year="1959",
            album="46 Symphonies",
            orchestra="Berlin Philharmonic",
            conductor=unicodedata.normalize('NFC', "Karl Böhm"),
        )],
    )
    assert row["status"] == "skipped"


def test_analyze_album_flags_no_perf(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    row = analyze_album(
        str(album),
        track_tags=[tags(year="2000", album="Echoes")],
    )
    assert row["status"] == "flagged"
    assert "no Orchestra/Conductor/Soloists" in row["flag_reason"]


def test_analyze_album_conductor_with_soloist(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    row = analyze_album(
        str(album),
        track_tags=[tags(
            year="2000",
            album="X",
            conductor="Barbirolli, John",
            soloists="Cortot, Alfred",
        )],
    )
    assert row["status"] == "planned"
    assert row["conductor_chosen"] == "John Barbirolli"
    assert row["soloist_chosen"] == "Alfred Cortot"
    assert row["performance_info"] == "John Barbirolli with Alfred Cortot"
    assert row["new_name"] == "[2000] X (John Barbirolli with Alfred Cortot)"


def test_analyze_album_flags_tie(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    row = analyze_album(
        str(album),
        track_tags=[
            tags(year="2000", album="A", orchestra="O1"),
            tags(year="2000", album="A", orchestra="O2"),
        ],
    )
    assert row["status"] == "flagged"
    assert "tie for most common Orchestra" in row["flag_reason"]


def test_analyze_album_flags_conflicting_albums(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    row = analyze_album(
        str(album),
        track_tags=[
            tags(year="2000", album="A", soloists="X, Y"),
            tags(year="2000", album="B", soloists="X, Y"),
        ],
    )
    assert row["status"] == "flagged"
    assert "conflicting Album" in row["flag_reason"]


def test_analyze_album_flags_padded_album(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    row = analyze_album(
        str(album),
        track_tags=[tags(year="2000", album="Echoes ", orchestra="O")],
    )
    assert row["status"] == "flagged"
    assert "Album has leading/trailing whitespace on 1 of 1 track(s)" in row["flag_reason"]
    assert row["new_name"] == ""


def test_analyze_album_flags_padded_orchestra_conductor_soloists(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    row = analyze_album(
        str(album),
        track_tags=[tags(
            year="2000", album="X",
            orchestra=" O1", conductor="C1 ", soloists=" S1 ",
        )],
    )
    assert row["status"] == "flagged"
    for field in ("Orchestra", "Conductor", "Soloists"):
        assert f"{field} has leading/trailing whitespace on 1 of 1 track(s)" in row["flag_reason"]
    assert row["new_name"] == ""


def test_analyze_album_padded_tag_on_only_some_tracks_is_counted(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    row = analyze_album(
        str(album),
        track_tags=[
            tags(year="2000", album="A ", orchestra="O"),
            tags(year="2000", album="A", orchestra="O"),
        ],
    )
    assert row["status"] == "flagged"
    assert "Album has leading/trailing whitespace on 1 of 2 track(s)" in row["flag_reason"]


def test_analyze_album_clean_tags_unaffected(tmp_path):
    # regression guard: no whitespace reason appears for a clean run
    album = tmp_path / "Album"
    album.mkdir()
    row = analyze_album(
        str(album),
        track_tags=[tags(year="2000", album="X", orchestra="O", conductor="C")],
    )
    assert row["status"] == "planned"
    assert "whitespace" not in row["flag_reason"]

################################################################################
### disc apply
################################################################################

def test_planned_renames_only_needs_rename(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    make_disc_with_flac(album, "CD 1")
    make_disc_with_flac(album, "Disc 2")

    planned = planned_renames_from_dir(str(tmp_path))
    assert len(planned) == 1
    assert planned[0]["type"] == "disc"
    assert planned[0]["path"] == str(album)
    assert planned[0]["original_name"] == "CD 1"
    assert planned[0]["new_name"] == "Disc 1"


def test_apply_disc_renames_already_correct_reports_not_renamed(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    make_disc_with_flac(album, "Disc 1")
    make_disc_with_flac(album, "Disc 2")

    errors, renamed = apply_disc_renames_for_album(str(album))

    assert errors == []
    assert renamed is False
    assert (album / "Disc 1").is_dir()
    assert (album / "Disc 2").is_dir()


def test_apply_duplicate_disc_numbers_error(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    make_disc_with_flac(album, "Disk 03")
    make_disc_with_flac(album, "Disc 3")

    errors, renamed = apply_disc_renames_for_album(str(album))
    assert errors
    assert renamed
    assert (album / "Disk 03").is_dir()
    assert (album / "Disc 3").is_dir()


def test_apply_padding_collision_with_existing(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    make_disc_with_flac(album, "Disc 1")
    make_disc_with_flac(album, "Disc 10")

    errors, renamed = apply_disc_renames_for_album(str(album))
    assert errors == []
    assert renamed
    assert (album / "Disc 01").is_dir()
    assert (album / "Disc 10").is_dir()
    assert not (album / "Disc 1").exists()


def test_apply_two_phase_when_targets_overlap_sources(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    make_disc_with_flac(album, "Disc 1")
    make_disc_with_flac(album, "Disc 2")
    make_disc_with_flac(album, "Disc 10")

    errors, renamed = apply_disc_renames_for_album(str(album))
    assert errors == []
    assert renamed
    assert (album / "Disc 01").is_dir()
    assert (album / "Disc 02").is_dir()
    assert (album / "Disc 10").is_dir()
    assert not (album / "Disc 1").exists()
    assert not (album / "Disc 2").exists()

################################################################################
### album apply
################################################################################

def test_apply_album_rename_noop_when_names_differ_only_by_normalization(tmp_path):
    # Same scenario as the analyze_album regression above, but at the apply
    # layer: on APFS, os.path.exists() finds the source folder itself under
    # its NFC spelling, which used to be misreported as "destination already
    # exists." The rename must be treated as already satisfied instead.
    canonical_name = "[1985] Bruggen Conducts Mozart (Frans Brüggen)"
    on_disk_name = unicodedata.normalize('NFD', canonical_name)
    nfc_name = unicodedata.normalize('NFC', canonical_name)
    album = tmp_path / on_disk_name
    album.mkdir()

    row = {'path': str(tmp_path), 'original_name': on_disk_name, 'new_name': nfc_name}
    errors = apply_album_rename(row)

    assert errors == []
    assert (tmp_path / on_disk_name).is_dir()


def test_apply_album_rename_real_collision_still_errors(tmp_path):
    album = tmp_path / "Old Name"
    album.mkdir()
    (tmp_path / "New Name").mkdir()

    row = {'path': str(tmp_path), 'original_name': "Old Name", 'new_name': "New Name"}
    errors = apply_album_rename(row)

    assert errors == ["destination already exists: " + str(tmp_path / "New Name")]


def test_apply_album_rename_case_only_change(tmp_path):
    # On a case-insensitive share the target name resolves back to the
    # source folder itself, so os.path.exists(dest) is true. That used to
    # be misreported as "destination already exists"; a case-only fix must
    # go through instead.
    on_disk = tmp_path / "in a time lapse"
    on_disk.mkdir()

    row = {'path': str(tmp_path), 'original_name': "in a time lapse",
           'new_name': "In a Time Lapse"}
    errors = apply_album_rename(row)

    assert errors == []
    assert [p.name for p in tmp_path.iterdir()] == ["In a Time Lapse"]


def test_apply_file_rename_case_only_change(tmp_path):
    album = tmp_path / "[2004] Una Mattina (Ludovico Einaudi)"
    album.mkdir()
    (album / "Una mattina.cue").write_text("x")

    row = {'path': str(album), 'original_name': "Una mattina.cue",
           'new_name': "Una Mattina.cue"}
    errors = apply_file_rename(row)

    assert errors == []
    assert os.listdir(album) == ["Una Mattina.cue"]


################################################################################
### Scoped live rename (retag-touched albums)
################################################################################

def test_apply_plan_live_for_albums_scopes_to_given_albums(tmp_path, mocker):
    root = tmp_path / "lib"
    touched = root / "Composer" / "Old Name"
    touched.mkdir(parents=True)
    touched_track = touched / "01 - Track.flac"
    touched_track.write_text("dummy")

    untouched = root / "Composer" / "Untouched Old Name"
    untouched.mkdir(parents=True)
    untouched_track = untouched / "01 - Track.flac"
    untouched_track.write_text("dummy")

    audios = {
        str(touched_track): FakeAudio({
            'Year Recorded': ['1960'],
            'Album': ['Organ Works'],
            'Soloists': ['Marie-Claire Alain'],  # not yet 'Last, First'
            'TrackNumber': ['1'],
        }),
        str(untouched_track): FakeAudio({
            'Year Recorded': ['1960'],
            'Album': ['Should Not Rename'],
            'Soloists': ['Marie-Claire Alain'],
            'TrackNumber': ['1'],
        }),
    }
    mocker.patch('src.standardize.FLAC', side_effect=lambda path: audios[path])

    result = apply_plan_live_for_albums({str(touched)})

    assert result.errors == []
    assert not touched.exists()
    assert (touched.parent / "[1960] Organ Works (Marie-Claire Alain)").is_dir()
    assert untouched.is_dir()
    # the scoped rescan normalizes Soloists order on the touched album...
    assert audios[str(touched_track)].tags['Soloists'] == ['Alain, Marie-Claire']
    # ...but never opens the untouched album
    assert audios[str(untouched_track)].tags['Soloists'] == ['Marie-Claire Alain']

################################################################################
### Unique tag lists
################################################################################

def test_add_track_tags_splits_soloists():
    uniques = empty_unique_tag_sets()
    add_track_tags_to_uniques(
        [
            tags(
                album="A",
                orchestra="O1",
                conductor="C1",
                soloists="Ax, Emmanual; Stern, Isaac",
            ),
            tags(
                album="A",
                orchestra="O2",
                conductor="C1",
                soloists="Stern, Isaac",
            ),
        ],
        uniques,
    )
    assert uniques['albums'] == {"A"}
    assert uniques['orchestras'] == {"O1", "O2"}
    assert uniques['conductors'] == {"C1"}
    assert uniques['soloists'] == {"Ax, Emmanual", "Stern, Isaac"}


def test_write_unique_tag_lists(tmp_path):
    uniques = empty_unique_tag_sets()
    uniques['albums'].add("Brandenburg")
    uniques['soloists'].update(["Stern, Isaac", "Ax, Emmanual"])
    out = tmp_path / "plan.csv"
    write_unique_tag_lists(uniques, str(out))

    with open(tmp_path / "plan_albums.csv", newline='', encoding='utf-8-sig') as f:
        albums = list(csv.DictReader(f))
    with open(tmp_path / "plan_soloists.csv", newline='', encoding='utf-8-sig') as f:
        soloists = list(csv.DictReader(f))
    assert list(albums[0].keys()) == ['original_album', 'new_album']
    assert [r['original_album'] for r in albums] == ["Brandenburg"]
    assert albums[0]['new_album'] == ''
    assert [r['original_soloist'] for r in soloists] == ["Ax, Emmanual", "Stern, Isaac"]
    assert all(r['new_soloist'] == '' for r in soloists)
    with open(tmp_path / "plan_orchestras.csv", newline='', encoding='utf-8-sig') as f:
        assert list(csv.DictReader(f)) == []
    with open(tmp_path / "plan_conductors.csv", newline='', encoding='utf-8-sig') as f:
        assert list(csv.DictReader(f)) == []


################################################################################
### Retag mappings
################################################################################

class FakeAudio:
    """Minimal stand-in for mutagen FLAC for get_tag / compute_retag_updates."""

    def __init__(self, tags):
        self.tags = tags

    def __setitem__(self, key, value):
        self.tags[key] = [value]

    def save(self):
        pass


################################################################################
### Tag reads (get_tag / collect_track_tags)
################################################################################

def test_collect_track_tags_normalizes_to_nfc(tmp_path, mocker):
    album = tmp_path / "Album"
    album.mkdir()
    track = album / "01 - Track.flac"
    track.write_text("dummy")

    nfd_conductor = unicodedata.normalize('NFD', "Karl Böhm")
    audio = FakeAudio({'Conductor': [nfd_conductor]})
    mocker.patch('src.standardize.FLAC', side_effect=lambda path: audio)

    track_tags = collect_track_tags(str(album))

    assert track_tags[0]['conductor'] == unicodedata.normalize('NFC', "Karl Böhm")


def test_detect_file_list_kind_rename_and_retag(tmp_path):
    rename_csv = tmp_path / "rename.csv"
    with open(rename_csv, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDNAMES)
        writer.writeheader()
    assert detect_file_list_kind(str(rename_csv)) == 'rename'

    retag_csv = tmp_path / "conductors.csv"
    with open(retag_csv, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['original_conductor', 'new_conductor'])
        writer.writerow(['A', 'B'])
    assert detect_file_list_kind(str(retag_csv)) == 'retag'

    bad = tmp_path / "bad.csv"
    with open(bad, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['foo', 'bar'])
    with pytest.raises(ValueError, match='Unrecognized'):
        detect_file_list_kind(str(bad))


def test_load_retag_mappings_skips_blank_and_identical(tmp_path):
    path = tmp_path / "map.csv"
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['original_conductor', 'new_conductor'])
        writer.writerow(['Keep Me', ''])
        writer.writerow(['Same', 'Same'])
        writer.writerow(['Old', 'New'])
        writer.writerow(['Böhm, Karl', 'Böhm, Karl'])
    mappings = load_retag_mappings(str(path))
    assert mappings == {
        'conductor': {
            'Old': 'New',
            'Böhm, Karl': 'Böhm, Karl',
        }
    }


def test_remap_soloists_field():
    soloist_map = {'Stern, Isaac': 'Stern, I.', 'Ax, Emmanual': 'Ax, E.'}
    assert remap_soloists_field(
        'Ax, Emmanual; Stern, Isaac', soloist_map
    ) == 'Ax, E.; Stern, I.'
    assert remap_soloists_field('Unmapped, Person', soloist_map) == 'Unmapped, Person'


def test_compute_retag_updates_conductor_and_soloists():
    audio = FakeAudio({
        'Conductor': ['Jochum, Eugene'],
        'Soloists': ['Ax, Emmanual; Stern, Isaac'],
    })
    mappings = {
        'conductor': {'Jochum, Eugene': 'Jochum, Eugen'},
        'soloist': {'Stern, Isaac': 'Stern, I.'},
    }
    updates = compute_retag_updates(audio, mappings)
    assert updates == {
        'Conductor': 'Jochum, Eugen',
        'Soloists': 'Ax, Emmanual; Stern, I.',
    }


def test_compute_retag_updates_soloist_remap_reorders_and_dedupes():
    audio = FakeAudio({
        'Soloists': ['Isaac Stern; Ax, Emmanual; Ax, Emmanual'],
    })
    mappings = {
        'soloist': {'Isaac Stern': 'Zimmer, Isaac'},
    }
    updates = compute_retag_updates(audio, mappings)
    assert updates == {
        'Soloists': 'Ax, Emmanual; Zimmer, Isaac',
    }


def test_compute_retag_updates_no_soloist_mapping_leaves_soloists_untouched():
    audio = FakeAudio({
        'Album': ['Old Album'],
        'Soloists': ['Isaac Stern; Ax, Emmanual'],
    })
    mappings = {
        'album': {'Old Album': 'New Album'},
    }
    updates = compute_retag_updates(audio, mappings)
    assert updates == {'Album': 'New Album'}


def test_apply_retag_mappings_reports_touched_albums(tmp_path, mocker):
    root = tmp_path / "lib"
    touched_album = root / "Composer" / "Old Album"
    touched_album.mkdir(parents=True)
    touched_track = touched_album / "01 - Track.flac"
    touched_track.write_text("dummy")

    untouched_album = root / "Composer" / "Other Album"
    untouched_album.mkdir(parents=True)
    untouched_track = untouched_album / "01 - Track.flac"
    untouched_track.write_text("dummy")

    audios = {
        str(touched_track): FakeAudio({'Album': ['Old Album']}),
        str(untouched_track): FakeAudio({'Album': ['Other Album']}),
    }
    mocker.patch('src.standardize.FLAC', side_effect=lambda path: audios[path])

    errors, touched_albums = apply_retag_mappings(
        str(root), {'album': {'Old Album': 'New Album'}}
    )

    assert errors == []
    assert touched_albums == {str(touched_album)}
    assert audios[str(touched_track)].tags['Album'] == ['New Album']
    assert audios[str(untouched_track)].tags['Album'] == ['Other Album']


def test_run_retag_requires_dir(tmp_path):
    map_csv = tmp_path / "conductors.csv"
    with open(map_csv, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['original_conductor', 'new_conductor'])
        writer.writerow(['Old', 'New'])

    with pytest.raises(ValueError, match='requires --dir'):
        run(Namespace(
            dir=None,
            dry_run=False,
            output_file=None,
            file_list=str(map_csv),
        ))


def test_run_retag_no_mappings_is_noop(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    map_csv = tmp_path / "conductors.csv"
    with open(map_csv, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['original_conductor', 'new_conductor'])
        writer.writerow(['Keep', ''])

    run(Namespace(
        dir=str(root),
        dry_run=False,
        output_file=str(tmp_path / "review.csv"),
        file_list=str(map_csv),
    ))


def test_run_retag_renames_touched_album_only(tmp_path, mocker):
    root = tmp_path / "lib"
    touched = root / "Composer" / "Old Album"
    touched.mkdir(parents=True)
    touched_track = touched / "01 - Track.flac"
    touched_track.write_text("dummy")

    untouched = root / "Composer" / "Untouched Album"
    untouched.mkdir(parents=True)
    untouched_track = untouched / "01 - Track.flac"
    untouched_track.write_text("dummy")

    audios = {
        str(touched_track): FakeAudio({
            'Year Recorded': ['1960'],
            'Album': ['Old Album'],
            'Soloists': ['Alain, Marie-Claire'],
            'TrackNumber': ['1'],
        }),
        str(untouched_track): FakeAudio({
            'Year Recorded': ['1960'],
            'Album': ['Some Other Album'],
            'Soloists': ['Alain, Marie-Claire'],
            'TrackNumber': ['1'],
        }),
    }
    mocker.patch('src.standardize.FLAC', side_effect=lambda path: audios[path])

    map_csv = tmp_path / "albums.csv"
    with open(map_csv, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['original_album', 'new_album'])
        writer.writerow(['Old Album', 'New Album'])

    run(Namespace(dir=str(root), dry_run=False, output_file=str(tmp_path / "review.csv"), file_list=str(map_csv)))

    assert not touched.exists()
    assert (touched.parent / "[1960] New Album (Marie-Claire Alain)").is_dir()
    assert untouched.is_dir()


################################################################################
### run / CSV
################################################################################

def test_run_live_requires_output_file(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    with pytest.raises(ValueError, match="--output-file is required for a live run"):
        run(Namespace(dir=str(root), dry_run=False, output_file=None, file_list=None))


def test_run_retag_requires_output_file(tmp_path):
    root = tmp_path / "lib"
    root.mkdir()
    map_csv = tmp_path / "conductors.csv"
    with open(map_csv, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['original_conductor', 'new_conductor'])
        writer.writerow(['Old', 'New'])

    with pytest.raises(ValueError, match="--output-file is required when applying a retag map"):
        run(Namespace(dir=str(root), dry_run=False, output_file=None, file_list=str(map_csv)))


def test_run_dry_run_writes_schema(tmp_path):
    root = tmp_path / "lib"
    album = root / "Composer" / "Album"
    album.mkdir(parents=True)
    make_disc_with_flac(album, "CD 1")
    make_disc_with_flac(album, "Disc 2")

    out = tmp_path / "report.csv"
    run(Namespace(dir=str(root), dry_run=True, output_file=str(out), file_list=None))

    with open(out, newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert list(rows[0].keys()) == CSV_FIELDNAMES
    disc_rows = [r for r in rows if r["type"] == "disc"]
    album_rows = [r for r in rows if r["type"] == "album"]
    assert len(disc_rows) == 1
    assert disc_rows[0]["status"] == "planned"
    assert disc_rows[0]["path"] == str(album)
    assert disc_rows[0]["original_name"] == "CD 1"
    assert disc_rows[0]["new_name"] == "Disc 1"
    assert len(album_rows) == 1
    assert album_rows[0]["status"] == "flagged"  # dummy flacs have no tags
    assert (tmp_path / "report_albums.csv").is_file()
    assert (tmp_path / "report_soloists.csv").is_file()


def test_run_applies_file_list_disc_then_album(tmp_path):
    root = tmp_path / "lib"
    parent = root / "Composer"
    parent.mkdir(parents=True)
    album = parent / "Old Album"
    album.mkdir()
    make_disc_with_flac(album, "CD 1")
    make_disc_with_flac(album, "Disc 10")

    plan = tmp_path / "plan.csv"
    new_album_name = "[1960] Organ Works (Marie-Claire Alain)"
    with open(plan, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDNAMES)
        writer.writeheader()
        writer.writerow(empty_plan_fields(
            path=str(album),
            original_name="CD 1",
            new_name="Disc 01",
            type='disc',
            status='planned',
        ))
        writer.writerow(empty_plan_fields(
            path=str(parent),
            original_name="Old Album",
            new_name=new_album_name,
            type='album',
            status='planned',
            year_chosen='1960',
            album_chosen='Organ Works',
            soloist_chosen='Marie-Claire Alain',
            performance_info='Marie-Claire Alain',
        ))
        writer.writerow(empty_plan_fields(
            path=str(parent),
            original_name="Skip Me",
            new_name="Nope",
            type='album',
            status='flagged',
            flag_reason='test',
        ))

    run(Namespace(dir=None, dry_run=False, output_file=None, file_list=str(plan)))

    new_album = parent / new_album_name
    assert new_album.is_dir()
    assert (new_album / "Disc 01").is_dir()
    assert (new_album / "Disc 10").is_dir()
    assert not album.exists()
    assert not (parent / "Nope").exists()


def test_read_rename_list_skips_flagged_and_empty_status(tmp_path):
    csv_path = tmp_path / "plan.csv"
    with open(csv_path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDNAMES)
        writer.writeheader()
        writer.writerow(empty_plan_fields(
            path='/a',
            original_name='CD 1',
            new_name='Disc 1',
            type='disc',
            status='planned',
        ))
        writer.writerow(empty_plan_fields(
            path='/parent',
            original_name='Album',
            new_name='New',
            type='album',
            status='flagged',
            flag_reason='x',
        ))
        writer.writerow(empty_plan_fields(
            path='/parent',
            original_name='Other',
            new_name='Fixed',
            type='album',
            status='',
        ))

    rows = read_rename_list(str(csv_path))
    assert len(rows) == 1
    assert rows[0]['type'] == 'disc'
    assert rows[0]['path'] == '/a'
    assert rows[0]['original_name'] == 'CD 1'
    assert rows[0]['new_name'] == 'Disc 1'


def test_apply_rename_rows_disc_before_album(tmp_path):
    parent = tmp_path / "Composer"
    parent.mkdir()
    album = parent / "Old"
    album.mkdir()
    make_disc_with_flac(album, "CD 1")
    new_album = parent / "New"

    errors = apply_rename_rows([
        {
            'path': str(album),
            'original_name': 'CD 1',
            'new_name': 'Disc 1',
            'type': 'disc',
        },
        {
            'path': str(parent),
            'original_name': 'Old',
            'new_name': 'New',
            'type': 'album',
        },
    ])
    assert errors == []
    assert new_album.is_dir()
    assert (new_album / "Disc 1").is_dir()


def test_apply_rename_rows_disc_case_only_change(tmp_path):
    # On a case-insensitive share the target name resolves back to the
    # source folder itself, so os.path.exists(dest) is true. That used to
    # be misreported as "target already exists and is not moving"; a
    # case-only fix must go through instead.
    album = tmp_path / "Composer" / "Album"
    album.mkdir(parents=True)
    make_disc_with_flac(album, "DIsc 1")

    errors = apply_rename_rows([{
        'path': str(album), 'original_name': 'DIsc 1', 'new_name': 'Disc 1', 'type': 'disc',
    }])

    assert errors == []
    assert [p.name for p in album.iterdir()] == ["Disc 1"]

################################################################################
### resolve_album_title
################################################################################

def test_resolve_album_title():
    assert resolve_album_title([tags(album="A"), tags(album="A")]) == ("A", None)

    title, reason = resolve_album_title([tags(album="A"), tags(album="B")])
    assert title is None
    assert "conflicting" in reason

    title, reason = resolve_album_title([tags(), tags()])
    assert title is None
    assert reason == "missing Album"

################################################################################
### disc_pad_width / find_cue_log_files
################################################################################

def test_disc_pad_width(tmp_path):
    single = tmp_path / "Single"
    single.mkdir()
    assert disc_pad_width(str(single)) == 1

    small = tmp_path / "Small"
    small.mkdir()
    make_disc_with_flac(small, "Disc 1")
    make_disc_with_flac(small, "Disc 2")
    assert disc_pad_width(str(small)) == 1

    big = tmp_path / "Big"
    big.mkdir()
    for n in range(1, 13):
        make_disc_with_flac(big, f"Disc {n}")
    assert disc_pad_width(str(big)) == 2


def test_find_cue_log_files(tmp_path):
    (tmp_path / "a.CUE").write_text("x")
    (tmp_path / "b.cue").write_text("x")
    (tmp_path / "note.log").write_text("x")
    (tmp_path / "cover.jpg").write_text("x")
    (tmp_path / "sub").mkdir()

    cues, logs = find_cue_log_files(str(tmp_path))
    assert cues == ["a.CUE", "b.cue"]
    assert logs == ["note.log"]

################################################################################
### cue_log_plan_rows
################################################################################

def test_cue_log_plan_rows_single_disc(tmp_path):
    album = tmp_path / "[1996] French String Quartets (Auryn Quartet)"
    album.mkdir()
    (album / "01 - Track.flac").write_text("dummy")
    (album / "CDImage.cue").write_text("x")
    (album / "Logfile.log").write_text("x")

    rows = cue_log_plan_rows(str(album), track_tags=[tags(album="French String Quartets")])
    by_orig = {r["original_name"]: r for r in rows}

    assert by_orig["CDImage.cue"]["new_name"] == "French String Quartets.cue"
    assert by_orig["CDImage.cue"]["status"] == "planned"
    assert by_orig["CDImage.cue"]["type"] == "file"
    assert by_orig["CDImage.cue"]["path"] == str(album)
    assert by_orig["Logfile.log"]["new_name"] == "French String Quartets.log"


def test_cue_log_plan_rows_skips_already_correct(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    (album / "French String Quartets.cue").write_text("x")

    rows = cue_log_plan_rows(str(album), track_tags=[tags(album="French String Quartets")])
    assert len(rows) == 1
    assert rows[0]["status"] == "skipped"


def test_cue_log_plan_rows_multi_disc_padding(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    d1 = make_disc_with_flac(album, "Disc 1")
    d2 = make_disc_with_flac(album, "Disc 2")
    (d1 / "CDImage.cue").write_text("x")
    (d2 / "CDImage.cue").write_text("x")

    rows = cue_log_plan_rows(str(album), track_tags=[tags(album="Symphonies")])
    by_path = {r["path"]: r for r in rows}
    assert by_path[str(d1)]["new_name"] == "Symphonies - Disc 1.cue"
    assert by_path[str(d2)]["new_name"] == "Symphonies - Disc 2.cue"


def test_cue_log_plan_rows_multi_disc_wide_padding(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    for n in range(1, 13):
        disc = make_disc_with_flac(album, f"Disc {n}")
        (disc / "CDImage.cue").write_text("x")

    rows = cue_log_plan_rows(str(album), track_tags=[tags(album="Box")])
    names = {r["new_name"] for r in rows}
    assert "Box - Disc 01.cue" in names
    assert "Box - Disc 12.cue" in names


def test_cue_log_plan_rows_flags_multiple_cue(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    (album / "FLAC - Image.cue").write_text("x")
    (album / "WAV - Image.cue").write_text("x")
    (album / "ripper.log").write_text("x")

    rows = cue_log_plan_rows(str(album), track_tags=[tags(album="A")])
    cue_rows = [r for r in rows if r["original_name"].endswith(".cue")]
    log_rows = [r for r in rows if r["original_name"].endswith(".log")]

    assert len(cue_rows) == 2
    assert all(r["status"] == "flagged" for r in cue_rows)
    assert all("multiple .cue" in r["flag_reason"] for r in cue_rows)
    # the lone .log is unaffected by the multi-.cue flag
    assert log_rows[0]["status"] == "planned"
    assert log_rows[0]["new_name"] == "A.log"


def test_cue_log_plan_rows_flags_unresolved_album(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    (album / "CDImage.cue").write_text("x")
    (album / "Logfile.log").write_text("x")

    rows = cue_log_plan_rows(str(album), track_tags=[tags(album="A"), tags(album="B")])
    assert len(rows) == 2
    assert all(r["status"] == "flagged" for r in rows)
    assert all("conflicting" in r["flag_reason"] for r in rows)

################################################################################
### apply_file_rename
################################################################################

def test_apply_file_rename_renames(tmp_path):
    (tmp_path / "old.cue").write_text("x")
    row = {'path': str(tmp_path), 'original_name': 'old.cue', 'new_name': 'new.cue'}

    assert apply_file_rename(row) == []
    assert (tmp_path / "new.cue").is_file()
    assert not (tmp_path / "old.cue").exists()


def test_apply_file_rename_noop_on_nfc_only_difference(tmp_path):
    canonical = "Fauré.cue"
    on_disk = unicodedata.normalize('NFD', canonical)
    (tmp_path / on_disk).write_text("x")

    row = {
        'path': str(tmp_path),
        'original_name': on_disk,
        'new_name': unicodedata.normalize('NFC', canonical),
    }
    assert apply_file_rename(row) == []
    assert (tmp_path / on_disk).is_file()


def test_apply_file_rename_errors_on_real_collision(tmp_path):
    (tmp_path / "old.cue").write_text("x")
    (tmp_path / "new.cue").write_text("y")
    row = {'path': str(tmp_path), 'original_name': 'old.cue', 'new_name': 'new.cue'}

    errors = apply_file_rename(row)
    assert errors == ["destination already exists: " + str(tmp_path / "new.cue")]


def test_apply_rename_rows_file_before_disc(tmp_path):
    album = tmp_path / "Album"
    album.mkdir()
    disc = make_disc_with_flac(album, "CD 1")
    (disc / "CDImage.cue").write_text("x")

    errors = apply_rename_rows([
        {
            'path': str(disc),
            'original_name': 'CDImage.cue',
            'new_name': 'Symphonies - Disc 1.cue',
            'type': 'file',
        },
        {
            'path': str(album),
            'original_name': 'CD 1',
            'new_name': 'Disc 1',
            'type': 'disc',
        },
    ])
    assert errors == []
    assert (album / "Disc 1" / "Symphonies - Disc 1.cue").is_file()
    assert not (album / "CD 1").exists()

################################################################################
### _stage_disc_number / _stage_soloists_normalization
################################################################################

def test_stage_disc_number_pads():
    audio = FakeAudio({'DiscNumber': ['3']})
    assert _stage_disc_number(audio, '03') is True
    assert audio.tags['DiscNumber'] == ['03']


def test_stage_disc_number_drops_slash_total():
    audio = FakeAudio({'DiscNumber': ['1/2']})
    assert _stage_disc_number(audio, '1') is True
    assert audio.tags['DiscNumber'] == ['1']


def test_stage_disc_number_strips_when_target_none():
    audio = FakeAudio({'Album': ['X'], 'DiscNumber': ['1']})
    assert _stage_disc_number(audio, None) is True
    assert 'DiscNumber' not in audio.tags


def test_stage_disc_number_noop_when_already_correct():
    audio = FakeAudio({'DiscNumber': ['03']})
    assert _stage_disc_number(audio, '03') is False
    assert audio.tags['DiscNumber'] == ['03']


def test_stage_disc_number_noop_strip_when_absent():
    audio = FakeAudio({'Album': ['X']})
    assert _stage_disc_number(audio, None) is False


def test_stage_soloists_normalization_reorders():
    audio = FakeAudio({'Soloists': ['Isaac Stern; Ax, Emmanual']})
    assert _stage_soloists_normalization(audio) is True
    assert audio.tags['Soloists'] == ['Ax, Emmanual; Stern, Isaac']


def test_stage_soloists_normalization_noop_when_sorted():
    audio = FakeAudio({'Soloists': ['Ax, Emmanual; Stern, Isaac']})
    assert _stage_soloists_normalization(audio) is False


def test_stage_soloists_normalization_noop_when_absent():
    assert _stage_soloists_normalization(FakeAudio({'Album': ['X']})) is False

################################################################################
### _stage_track_number / _rename_track_file
################################################################################

def test_stage_track_number_pads():
    audio = FakeAudio({'TrackNumber': ['7']})
    assert _stage_track_number(audio, '07') is True
    assert audio.tags['TrackNumber'] == ['07']


def test_stage_track_number_noop_when_already_correct():
    audio = FakeAudio({'TrackNumber': ['07']})
    assert _stage_track_number(audio, '07') is False


def test_stage_track_number_noop_when_target_none():
    audio = FakeAudio({'TrackNumber': ['7']})
    assert _stage_track_number(audio, None) is False
    assert audio.tags['TrackNumber'] == ['7']


def test_rename_track_file_pads_prefix(tmp_path):
    track = tmp_path / "7 - Song.flac"
    track.write_text("dummy")
    assert _rename_track_file(str(track), '007') is None
    assert (tmp_path / "007 - Song.flac").is_file()
    assert not track.exists()


def test_rename_track_file_noop_when_already_padded(tmp_path):
    track = tmp_path / "007 - Song.flac"
    track.write_text("dummy")
    assert _rename_track_file(str(track), '007') is None
    assert track.is_file()


def test_rename_track_file_left_alone_when_no_number_prefix(tmp_path):
    track = tmp_path / "Song.flac"
    track.write_text("dummy")
    assert _rename_track_file(str(track), '007') is None
    assert track.is_file()


def test_rename_track_file_reports_when_target_exists(tmp_path):
    (tmp_path / "07 - Song.flac").write_text("dummy")
    clash = tmp_path / "7 - Song.flac"
    clash.write_text("dummy")
    error = _rename_track_file(str(clash), '07')
    assert error is not None
    assert "already exists" in error

################################################################################
### _collect_and_normalize_album
################################################################################

def _numbered_disc(parent, name, disc_tag, track_numbers):
    """
    A disc folder holding one FLAC per track number. Returns
    {flac_path: FakeAudio}. disc_tag=None omits DiscNumber.
    """
    disc = parent / name
    disc.mkdir()
    audios = {}
    for n in track_numbers:
        path = disc / f"{n} - T{n}.flac"
        path.write_text("dummy")
        tags = {'Album': ['X'], 'TrackNumber': [str(n)]}
        if disc_tag is not None:
            tags['DiscNumber'] = [disc_tag]
        audios[str(path)] = FakeAudio(tags)
    return disc, audios


def test_collect_and_normalize_album_returns_disc_result_and_pads(tmp_path, mocker):
    album = tmp_path / "Album"
    album.mkdir()
    audios = {}
    for n in range(1, 13):  # tracks 1..12 -> album width 2
        path = album / f"{n} - T{n}.flac"
        path.write_text("dummy")
        audios[str(path)] = FakeAudio({'Album': ['X'], 'TrackNumber': [str(n)]})
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audios[p])

    track_tags, errors, disc_result = _collect_and_normalize_album(str(album))

    assert errors == []
    assert disc_result.plan.blocked is False
    assert len(track_tags) == 12
    assert audios[str(album / "1 - T1.flac")].tags['TrackNumber'] == ['01']
    assert (album / "01 - T1.flac").is_file()
    assert (album / "12 - T12.flac").is_file()


def test_collect_and_normalize_album_strips_single_disc_discnumber_and_reorders(tmp_path, mocker):
    album = tmp_path / "Album"
    album.mkdir()
    (album / "1 - T.flac").write_text("dummy")
    audio = FakeAudio({
        'Album': ['X'], 'TrackNumber': ['1'], 'DiscNumber': ['1'],
        'Soloists': ['Isaac Stern; Ax, Emmanual'],
    })
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audio)

    _track_tags, errors, disc_result = _collect_and_normalize_album(str(album))

    assert errors == []
    assert disc_result.plan.blocked is False
    assert 'DiscNumber' not in audio.tags
    assert audio.tags['Soloists'] == ['Ax, Emmanual; Stern, Isaac']


def test_collect_and_normalize_album_multi_disc_pads_discnumber(tmp_path, mocker):
    album = tmp_path / "Album"
    album.mkdir()
    audios = {}
    for n in range(1, 11):  # 10 discs -> DiscNumber width 2
        _disc, disc_audios = _numbered_disc(album, f"Disc {n}", str(n), [1, 2])
        audios.update(disc_audios)
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audios[p])

    _track_tags, errors, disc_result = _collect_and_normalize_album(str(album))

    assert errors == []
    assert disc_result.plan.blocked is False
    assert audios[str(album / "Disc 1" / "1 - T1.flac")].tags['DiscNumber'] == ['01']
    assert audios[str(album / "Disc 10" / "2 - T2.flac")].tags['DiscNumber'] == ['10']


def test_collect_and_normalize_album_drops_discnumber_slash_total(tmp_path, mocker):
    album = tmp_path / "Album"
    album.mkdir()
    _d1, a1 = _numbered_disc(album, "Disc 1", "1/2", [1, 2, 3])
    _d2, a2 = _numbered_disc(album, "Disc 2", "2/2", [1, 2])
    audios = {**a1, **a2}
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audios[p])

    _track_tags, errors, disc_result = _collect_and_normalize_album(str(album))

    assert errors == []
    assert disc_result.plan.blocked is False
    assert audios[str(album / "Disc 1" / "1 - T1.flac")].tags['DiscNumber'] == ['1']
    assert audios[str(album / "Disc 2" / "1 - T1.flac")].tags['DiscNumber'] == ['2']


def test_collect_and_normalize_album_blocked_gap_pads_only(tmp_path, mocker):
    album = tmp_path / "Album"
    album.mkdir()
    audios = {}
    for n in (1, 2, 4, 5, 6, 7, 8, 9, 10, 11):  # track 3 missing
        path = album / f"{n} - T{n}.flac"
        path.write_text("dummy")
        audios[str(path)] = FakeAudio({'Album': ['X'], 'TrackNumber': [str(n)], 'DiscNumber': ['1']})
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audios[p])

    _track_tags, errors, disc_result = _collect_and_normalize_album(str(album))

    assert errors == []
    assert disc_result.plan.blocked is True
    # Tier 1 padding still applied
    assert audios[str(album / "1 - T1.flac")].tags['TrackNumber'] == ['01']
    assert (album / "01 - T1.flac").is_file()
    # DISCNUMBER left alone on a blocked album
    assert audios[str(album / "1 - T1.flac")].tags['DiscNumber'] == ['1']


def test_collect_and_normalize_album_leaves_unparseable_track_number(tmp_path, mocker):
    album = tmp_path / "Album"
    album.mkdir()
    (album / "A1 - Intro.flac").write_text("dummy")
    audio = FakeAudio({'Album': ['X'], 'TrackNumber': ['A1']})
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audio)

    _track_tags, errors, disc_result = _collect_and_normalize_album(str(album))

    assert errors == []
    assert disc_result.plan.blocked is True
    assert audio.tags['TrackNumber'] == ['A1']
    assert (album / "A1 - Intro.flac").is_file()


def test_collect_and_normalize_album_records_open_error(tmp_path, mocker):
    album = tmp_path / "Album"
    album.mkdir()
    (album / "01 - Track.flac").write_text("dummy")
    mocker.patch('src.standardize.FLAC', side_effect=OSError("boom"))

    track_tags, errors, _disc_result = _collect_and_normalize_album(str(album))

    assert track_tags == []
    assert len(errors) == 1
    assert "failed to open" in errors[0]

################################################################################
### standardize_album
################################################################################

def test_standardize_album_opens_each_flac_once(tmp_path, mocker):
    album = tmp_path / "[1996] Quartets (Marie-Claire Alain)"
    album.mkdir()
    d1 = make_disc_with_flac(album, "Disc 1")
    d2 = make_disc_with_flac(album, "Disc 2")
    (d1 / "CDImage.cue").write_text("x")

    def make_audio(disc_no):
        return FakeAudio({
            'Album': ['Quartets'], 'Year Recorded': ['1996'],
            'Soloists': ['Alain, Marie-Claire'], 'DiscNumber': [disc_no],
        })
    audios = {
        str(d1 / "01 - Track.flac"): make_audio('1'),
        str(d2 / "01 - Track.flac"): make_audio('2'),
    }
    flac_mock = mocker.patch('src.standardize.FLAC', side_effect=lambda p: audios[p])

    errors, _review_rows, _track_tags = standardize_album(str(album))

    assert errors == []
    # two FLAC files, one FLAC(path) call each -- nothing else re-opens them
    assert flac_mock.call_count == 2
    assert (d1 / "Quartets - Disc 1.cue").is_file()


def test_standardize_album_renames_cue_and_strips_disc(tmp_path, mocker):
    album = tmp_path / "[1996] Quartets (Auryn Quartet)"
    album.mkdir()
    (album / "01 - Track.flac").write_text("dummy")
    (album / "CDImage.cue").write_text("x")
    (album / "Logfile.LOG").write_text("x")
    audio = FakeAudio({
        'Album': ['Quartets'],
        'Year Recorded': ['1996'],
        'DiscNumber': ['1'],
        'TrackNumber': ['1'],
    })
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audio)

    errors, _review_rows, _track_tags = standardize_album(str(album))

    assert errors == []
    assert (album / "Quartets.cue").is_file()
    assert (album / "Quartets.log").is_file()
    assert not (album / "CDImage.cue").exists()
    assert 'DiscNumber' not in audio.tags


def test_standardize_album_pads_track_number_and_renames_file(tmp_path, mocker):
    album = tmp_path / "Composer" / "[2001] Piano Sonatas (Brendel)"
    album.mkdir(parents=True)
    (album / "3 - Sonata.flac").write_text("dummy")
    (album / "10 - Sonata.flac").write_text("dummy")
    audios = {
        str(album / "3 - Sonata.flac"): FakeAudio({
            'Album': ['Piano Sonatas'], 'Year Recorded': ['2001'], 'TrackNumber': ['3'],
        }),
        str(album / "10 - Sonata.flac"): FakeAudio({
            'Album': ['Piano Sonatas'], 'Year Recorded': ['2001'], 'TrackNumber': ['10'],
        }),
    }
    flac_mock = mocker.patch('src.standardize.FLAC', side_effect=lambda p: audios[p])

    errors, _review_rows, _track_tags = standardize_album(str(album))

    assert errors == []
    assert flac_mock.call_count == 2  # still one open per FLAC
    assert audios[str(album / "3 - Sonata.flac")].tags['TrackNumber'] == ['03']
    assert (album / "03 - Sonata.flac").is_file()
    assert (album / "10 - Sonata.flac").is_file()
    assert not (album / "3 - Sonata.flac").exists()


def test_standardize_album_renames_album_folder(tmp_path, mocker):
    album = tmp_path / "Composer" / "Old Name"
    album.mkdir(parents=True)
    (album / "01 - Track.flac").write_text("dummy")
    audio = FakeAudio({
        'Year Recorded': ['1960'],
        'Album': ['Organ Works'],
        'Soloists': ['Alain, Marie-Claire'],
        'TrackNumber': ['1'],
    })
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audio)

    errors, _review_rows, _track_tags = standardize_album(str(album))

    assert errors == []
    assert not album.exists()
    assert (album.parent / "[1960] Organ Works (Marie-Claire Alain)").is_dir()

################################################################################
### live-run manual-review report
################################################################################

def test_standardize_album_no_review_rows_for_a_clean_album(tmp_path, mocker):
    album = tmp_path / "Composer" / "[1960] Organ Works (Marie-Claire Alain)"
    album.mkdir(parents=True)
    (album / "01 - Track.flac").write_text("dummy")
    audio = FakeAudio({
        'Year Recorded': ['1960'], 'Album': ['Organ Works'],
        'Soloists': ['Alain, Marie-Claire'], 'TrackNumber': ['01'],
    })
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audio)

    errors, review_rows, track_tags = standardize_album(str(album))

    assert errors == []
    assert review_rows == []
    assert track_tags[0]['album'] == 'Organ Works'


def test_standardize_album_review_row_names_a_track_gap(tmp_path, mocker):
    album = tmp_path / "Composer" / "[1990] Recital (Brendel)"
    album.mkdir(parents=True)
    audios = {}
    for n in (1, 2, 4):  # gap at 3
        path = album / f"{n} - T{n}.flac"
        path.write_text("dummy")
        audios[str(path)] = FakeAudio({
            'Year Recorded': ['1990'], 'Album': ['Recital'], 'TrackNumber': [str(n)],
        })
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audios[p])

    errors, review_rows, _tags = standardize_album(str(album))

    assert errors == []
    assert len(review_rows) == 1
    row = review_rows[0]
    assert row['type'] == 'album'
    assert row['status'] == 'flagged'
    assert 'TRACKNUMBER sequence is not' in row['flag_reason']


def test_standardize_album_review_rows_for_multiple_cue_files(tmp_path, mocker):
    album = tmp_path / "Composer" / "[1996] Quartets (Auryn Quartet)"
    album.mkdir(parents=True)
    (album / "01 - Track.flac").write_text("dummy")
    (album / "one.cue").write_text("x")
    (album / "two.cue").write_text("x")
    audio = FakeAudio({
        'Year Recorded': ['1996'], 'Album': ['Quartets'], 'TrackNumber': ['01'],
    })
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audio)

    errors, review_rows, _tags = standardize_album(str(album))

    assert errors == []
    file_rows = [r for r in review_rows if r['type'] == 'file']
    assert len(file_rows) == 2
    assert (album / "one.cue").is_file()
    assert (album / "two.cue").is_file()


def test_standardize_albums_returns_liveresult_with_uniques(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Composer" / "[1960] Organ Works (Marie-Claire Alain)"
    album.mkdir(parents=True)
    (album / "01 - Track.flac").write_text("dummy")
    audio = FakeAudio({
        'Year Recorded': ['1960'], 'Album': ['Organ Works'],
        'Orchestra': ['Berlin Phil'], 'Conductor': ['Karajan, Herbert von'],
        'Soloists': ['Alain, Marie-Claire'], 'TrackNumber': ['01'],
    })
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audio)

    result = _standardize_albums([str(album)])

    assert isinstance(result, LiveResult)
    assert result.errors == []
    assert result.uniques['albums'] == {'Organ Works'}
    assert result.uniques['orchestras'] == {'Berlin Phil'}
    assert result.uniques['soloists'] == {'Alain, Marie-Claire'}


def test_run_live_writes_review_csv_and_companions(tmp_path, mocker):
    root = tmp_path / "lib"
    clean = root / "Composer" / "[1960] Organ Works (Marie-Claire Alain)"
    clean.mkdir(parents=True)
    (clean / "01 - Track.flac").write_text("dummy")
    gappy = root / "Composer" / "[1990] Recital (Brendel)"
    gappy.mkdir(parents=True)

    audios = {
        str(clean / "01 - Track.flac"): FakeAudio({
            'Year Recorded': ['1960'], 'Album': ['Organ Works'],
            'Soloists': ['Alain, Marie-Claire'], 'TrackNumber': ['01'],
        }),
    }
    for n in (1, 2, 4):
        path = gappy / f"{n} - T{n}.flac"
        path.write_text("dummy")
        audios[str(path)] = FakeAudio({
            'Year Recorded': ['1990'], 'Album': ['Recital'], 'TrackNumber': [str(n)],
        })
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audios[p])

    out = tmp_path / "review.csv"
    run(Namespace(dir=str(root), dry_run=False, output_file=str(out), file_list=None))

    with open(out, encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    # only the gappy album is flagged; the clean one is not in the file
    assert [r['original_name'] for r in rows] == ["[1990] Recital (Brendel)"]
    assert rows[0]['type'] == 'album'
    assert 'TRACKNUMBER sequence is not' in rows[0]['flag_reason']
    # the four bulk-retag companions are written next to it
    for kind in ('albums', 'orchestras', 'conductors', 'soloists'):
        assert (tmp_path / f"review_{kind}.csv").is_file()


def test_run_live_writes_header_only_csv_when_nothing_to_review(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Composer" / "[1960] Organ Works (Marie-Claire Alain)"
    album.mkdir(parents=True)
    (album / "01 - Track.flac").write_text("dummy")
    audio = FakeAudio({
        'Year Recorded': ['1960'], 'Album': ['Organ Works'],
        'Soloists': ['Alain, Marie-Claire'], 'TrackNumber': ['01'],
    })
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audio)

    out = tmp_path / "review.csv"
    run(Namespace(dir=str(root), dry_run=False, output_file=str(out), file_list=None))

    with open(out, encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert rows == []


def test_run_live_review_rows_match_across_jobs(tmp_path, mocker):
    root = tmp_path / "lib"
    audios = {}
    for c in ("A", "B", "C"):
        album = root / "Composer" / f"[1990] {c}"
        album.mkdir(parents=True)
        for n in (1, 2, 4):  # every album has a gap -> every album flagged
            path = album / f"{n} - T{n}.flac"
            path.write_text("dummy")
            audios[str(path)] = FakeAudio({
                'Year Recorded': ['1990'], 'Album': [c], 'TrackNumber': [str(n)],
            })
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audios[p])

    def review_names(jobs):
        out = tmp_path / f"review_{jobs}.csv"
        run(Namespace(dir=str(root), dry_run=False, output_file=str(out),
                      file_list=None, jobs=jobs))
        with open(out, encoding='utf-8-sig') as f:
            return [(r['path'], r['original_name']) for r in csv.DictReader(f)]

    assert review_names(1) == review_names(4)

################################################################################
### run integration
################################################################################

def test_run_dry_run_includes_file_rows(tmp_path):
    root = tmp_path / "lib"
    album = root / "Composer" / "Album"
    album.mkdir(parents=True)
    (album / "01 - Track.flac").write_text("dummy")
    (album / "CDImage.cue").write_text("x")

    out = tmp_path / "report.csv"
    run(Namespace(dir=str(root), dry_run=True, output_file=str(out), file_list=None))

    with open(out, newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    file_rows = [r for r in rows if r["type"] == "file"]
    assert len(file_rows) == 1
    assert file_rows[0]["original_name"] == "CDImage.cue"
    # dummy flac has no readable Album tag -> flagged, not renamed
    assert file_rows[0]["status"] == "flagged"


def test_run_live_renames_cue_and_normalizes_disc(tmp_path, mocker):
    root = tmp_path / "lib"
    album_name = "[1996] French String Quartets (Marie-Claire Alain)"
    album = root / "Composer" / album_name
    album.mkdir(parents=True)
    (album / "01 - Track.flac").write_text("dummy")
    (album / "CDImage.cue").write_text("x")
    (album / "Logfile.log").write_text("x")

    audio = FakeAudio({
        'Year Recorded': ['1996'],
        'Album': ['French String Quartets'],
        'Soloists': ['Marie-Claire Alain'],  # not yet 'Last, First'
        'DiscNumber': ['1'],
        'TrackNumber': ['1'],
    })
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audio)

    run(Namespace(dir=str(root), dry_run=False, output_file=str(tmp_path / "review.csv"), file_list=None))

    assert (album / "French String Quartets.cue").is_file()
    assert (album / "French String Quartets.log").is_file()
    assert not (album / "CDImage.cue").exists()
    assert 'DiscNumber' not in audio.tags
    assert audio.tags['Soloists'] == ['Alain, Marie-Claire']  # reordered in the same pass
    assert album.is_dir()  # folder already canonical, not renamed


def test_run_dry_run_jobs_gt_1_produces_the_same_rows(tmp_path, mocker):
    root = tmp_path / "lib"
    audios = {}
    for c in ("A", "B", "C"):
        album = root / "Composer" / f"[1990] {c}"
        album.mkdir(parents=True)
        for n in (1, 2):
            path = album / f"{n} - T{n}.flac"
            path.write_text("dummy")
            audios[str(path)] = FakeAudio({
                'Year Recorded': ['1990'], 'Album': [c], 'TrackNumber': [str(n)],
            })
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audios[p])

    def report(jobs):
        out = tmp_path / f"report{jobs}.csv"
        run(Namespace(dir=str(root), dry_run=True, output_file=str(out), file_list=None, jobs=jobs))
        with open(out, newline='', encoding='utf-8-sig') as f:
            return sorted((r['path'], r['type'], r['status']) for r in csv.DictReader(f))

    assert report(1) == report(4)


def test_run_album_list_skips_discovery(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Composer" / "[1990] X"
    album.mkdir(parents=True)
    (album / "1 - T.flac").write_text("dummy")
    audio = FakeAudio({'Year Recorded': ['1990'], 'Album': ['X'], 'TrackNumber': ['1']})
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audio)
    walk_spy = mocker.patch('src.utils.walk_with_progress')

    listfile = tmp_path / "albums.txt"
    listfile.write_text(str(album) + "\n")
    out = tmp_path / "report.csv"
    run(Namespace(dir=str(root), dry_run=True, output_file=str(out), file_list=None,
                  jobs=1, album_list=str(listfile)))

    walk_spy.assert_not_called()
    with open(out, newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    assert any(r['type'] == 'album' and r['original_name'] == "[1990] X" for r in rows)

################################################################################
### read_scoped_album_paths / resolve_album_list (--scope-file)
################################################################################

def _write_scope_csv(path, rows):
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDNAMES)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def test_read_scoped_album_paths_album_row_joins_path_and_original_name(tmp_path):
    parent = str(tmp_path / "Composer")
    row = empty_plan_fields(path=parent, original_name="[1990] Sonatas", type='album', status='skipped')
    csv_path = tmp_path / "report.csv"
    _write_scope_csv(csv_path, [row])

    assert read_scoped_album_paths(str(csv_path)) == [os.path.join(parent, "[1990] Sonatas")]


def test_read_scoped_album_paths_disc_row_path_is_already_the_album(tmp_path):
    album_path = str(tmp_path / "Composer" / "[1990] Sonatas")
    row = empty_plan_fields(path=album_path, original_name="Disc 1", new_name="Disc 01", type='disc', status='planned')
    csv_path = tmp_path / "report.csv"
    _write_scope_csv(csv_path, [row])

    assert read_scoped_album_paths(str(csv_path)) == [album_path]


def test_read_scoped_album_paths_file_row_at_album_root_stays_as_is(tmp_path):
    album_path = str(tmp_path / "Composer" / "[1990] Sonatas")
    row = empty_plan_fields(path=album_path, original_name="old.cue", new_name="Sonatas.cue", type='file', status='planned')
    csv_path = tmp_path / "report.csv"
    _write_scope_csv(csv_path, [row])

    assert read_scoped_album_paths(str(csv_path)) == [album_path]


def test_read_scoped_album_paths_file_row_in_disc_subfolder_resolves_to_parent(tmp_path):
    album_path = str(tmp_path / "Composer" / "[1990] Sonatas")
    disc_dir = os.path.join(album_path, "Disc 1")
    row = empty_plan_fields(path=disc_dir, original_name="old.cue", new_name="Sonatas - Disc 1.cue", type='file', status='planned')
    csv_path = tmp_path / "report.csv"
    _write_scope_csv(csv_path, [row])

    assert read_scoped_album_paths(str(csv_path)) == [album_path]


def test_read_scoped_album_paths_dedupes_in_first_seen_order(tmp_path):
    album_path = str(tmp_path / "Composer" / "[1990] Sonatas")
    other_album = str(tmp_path / "Composer" / "[1991] Other")
    disc_row = empty_plan_fields(path=album_path, original_name="Disc 1", new_name="Disc 01", type='disc', status='planned')
    file_row = empty_plan_fields(path=album_path, original_name="old.cue", new_name="Sonatas.cue", type='file', status='planned')
    other_row = empty_plan_fields(path=str(tmp_path / "Composer"), original_name="[1991] Other", type='album', status='skipped')
    csv_path = tmp_path / "report.csv"
    _write_scope_csv(csv_path, [disc_row, file_row, other_row])

    assert read_scoped_album_paths(str(csv_path)) == [album_path, other_album]


def test_resolve_album_list_scope_file_takes_priority_over_album_list(tmp_path):
    root = tmp_path / "lib"
    album_a = root / "Composer" / "[1990] A"
    album_b = root / "Composer" / "[1991] B"
    album_a.mkdir(parents=True)
    album_b.mkdir(parents=True)
    (album_a / "01.flac").write_text("dummy")
    (album_b / "01.flac").write_text("dummy")

    scope_row = empty_plan_fields(path=str(root / "Composer"), original_name="[1990] A", type='album', status='skipped')
    scope_csv = tmp_path / "scope.csv"
    _write_scope_csv(scope_csv, [scope_row])

    album_list_file = tmp_path / "albums.txt"
    album_list_file.write_text(str(album_b) + "\n")

    albums = resolve_album_list(Namespace(
        dir=str(root), scope_file=str(scope_csv), album_list=str(album_list_file), album_list_out=None,
    ))

    assert albums == [str(album_a)]


def test_resolve_album_list_falls_back_to_album_list_without_scope_file(tmp_path):
    root = tmp_path / "lib"
    album_b = root / "Composer" / "[1991] B"
    album_b.mkdir(parents=True)
    (album_b / "01.flac").write_text("dummy")

    album_list_file = tmp_path / "albums.txt"
    album_list_file.write_text(str(album_b) + "\n")

    albums = resolve_album_list(Namespace(
        dir=str(root), scope_file=None, album_list=str(album_list_file), album_list_out=None,
    ))

    assert albums == [str(album_b)]


def test_run_dry_run_flags_a_track_number_gap_on_the_album_row(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Composer" / "[1990] Sonatas"
    album.mkdir(parents=True)
    audios = {}
    for n in (1, 2, 4):  # track 3 missing
        path = album / f"{n} - S{n}.flac"
        path.write_text("dummy")
        audios[str(path)] = FakeAudio({
            'Year Recorded': ['1990'], 'Album': ['Sonatas'], 'TrackNumber': [str(n)],
        })
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audios[p])

    out = tmp_path / "report.csv"
    run(Namespace(dir=str(root), dry_run=True, output_file=str(out), file_list=None))

    with open(out, newline='', encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    album_row = next(r for r in rows if r["type"] == "album")
    assert album_row["status"] == "flagged"
    assert "sequence is not 1..3" in album_row["flag_reason"]


def test_run_live_blocked_album_pads_but_keeps_bad_disc_folders(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Composer" / "[1990] Box"
    d1 = album / "Disc 01"
    d2 = album / "Disc 02"
    audios = {}
    # Disc 1 has a gap (track 2 missing) and a 2-digit top track -> the
    # whole album is blocked, but TRACKNUMBER still pads to width 2.
    for disc, disc_no, nums in (
        (d1, "1", (1, 3, 4, 5, 6, 7, 8, 9, 10, 11)),
        (d2, "2", (1, 2)),
    ):
        disc.mkdir(parents=True)
        for n in nums:
            path = disc / f"{n} - T{n}.flac"
            path.write_text("dummy")
            audios[str(path)] = FakeAudio({
                'Year Recorded': ['1990'], 'Album': ['Box'],
                'DiscNumber': [disc_no], 'TrackNumber': [str(n)],
            })
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audios[p])

    run(Namespace(dir=str(root), dry_run=False, output_file=str(tmp_path / "review.csv"), file_list=None))

    # Tier 1 padding applied
    assert (album / "Disc 1" / "01 - T1.flac").is_file()
    # disc folders ARE renamed even though the album stays blocked -- a
    # plain padding fix never depends on resolving the track-number gap
    assert (album / "Disc 1").is_dir()
    assert (album / "Disc 2").is_dir()
    assert not d1.exists()


def test_run_live_blocked_album_leaves_a_genuinely_ambiguous_disc_folder(tmp_path, mocker):
    root = tmp_path / "lib"
    album = root / "Composer" / "[1990] Box"
    d1 = album / "Disc 1 - 2"  # could be a combined disc -- not safe to touch
    d2 = album / "Disc 3"
    audios = {}
    for disc, disc_no, nums in (
        (d1, "1", (1, 3, 4, 5)),  # gap at 2 -> blocked
        (d2, "3", (1, 2)),
    ):
        disc.mkdir(parents=True)
        for n in nums:
            path = disc / f"{n} - T{n}.flac"
            path.write_text("dummy")
            audios[str(path)] = FakeAudio({
                'Year Recorded': ['1990'], 'Album': ['Box'],
                'DiscNumber': [disc_no], 'TrackNumber': [str(n)],
            })
    mocker.patch('src.standardize.FLAC', side_effect=lambda p: audios[p])

    run(Namespace(dir=str(root), dry_run=False, output_file=str(tmp_path / "review.csv"), file_list=None))

    assert d1.is_dir()  # left alone: ambiguous, not just a padding/subtitle fix
    assert d2.is_dir()
